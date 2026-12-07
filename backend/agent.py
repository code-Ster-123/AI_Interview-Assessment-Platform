import os
import json
import asyncio
import logging
from dotenv import load_dotenv

from livekit import rtc
from livekit.agents import (
    Agent,
    AgentSession,
    AutoSubscribe,
    JobContext,
    JobProcess,
    WorkerOptions,
    cli,
    function_tool,
    llm,
)
from livekit.plugins import google, openai, silero

from orchestrator import InterviewOrchestrator
from schemas import GENERAL_ROLE, TranscriptTurn
from prompts import get_interviewer_instructions
from evaluator import generate_evaluation_report
from session_store import SessionStore
from moonshine_stt import from_env as moonshine_from_env
from interview_fsm import (
    CONVERSATION_PHASES,
    DONE_PHASES,
    BufferWriter,
    InterviewFSM,
    Phase,
    ResumeState,
    TurnTracker,
    find_resumable,
)

# Load environment configuration
load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("interviewer")


def _env(name: str, default: str) -> str:
    """Read an env var, tolerating stray quotes/whitespace from .env files."""
    return (os.getenv(name) or default).strip().strip('"').strip("'")


# A failed session is restarted in-process at most this many times per interview.
MAX_RECOVERIES = int(_env("MAX_SESSION_RECOVERIES", "2"))
# A new job resumes an interrupted interview if its trace was written within this window.
RESUME_WINDOW_S = float(_env("RESUME_WINDOW_S", "600"))
CONTROL_TOPIC = "interview_control"
CLOSING_LINE = (
    "That was the last question, so we're all done. Thank you for your time and your thoughtful answers today. "
    "Your evaluation report is being generated now. Have a wonderful day!"
)


def prewarm(proc: JobProcess):
    """Prewarm function executed in idle processes to eliminate cold-start latency."""
    logger.info("Pre-warming interviewer worker process...")
    # Silero VAD gates the self-hosted STT and decides turn boundaries.
    proc.userdata["vad"] = silero.VAD.load(
        min_silence_duration=float(_env("VAD_MIN_SILENCE", "0.55")),
    )
    # Moonshine streaming STT runs in-process; load the model before a candidate joins.
    stt_engine = moonshine_from_env()
    stt_engine.transcriber()
    proc.userdata["stt"] = stt_engine


def _instructions_for(orchestrator: InterviewOrchestrator) -> str:
    q = orchestrator.get_active_question()
    return get_interviewer_instructions(
        role_title=orchestrator.role_title,
        locale=orchestrator.locale,
        active_question=q.question_text if q else "Introduction",
        mandate_criteria=q.mandate_criteria if q else [],
        current_probe=orchestrator.current_probe_count,
        max_probes=q.max_probes if q else 2,
        q_num=orchestrator.current_idx + 1,
        total_q=len(orchestrator.questions),
        simpler_question=getattr(q, "simpler_question", None) if q else None,
    )


class InterviewFunctionContext:
    """Exposes the LLM tools. All state lives in the runtime's orchestrator and FSM."""

    def __init__(self, runtime: "InterviewRuntime"):
        self.runtime = runtime

    @function_tool(
        name="advance_to_next_question",
        description=(
            "Call this function when the candidate answers the question, when the candidate asks to skip or move "
            "to the next question, or after concluding a simpler follow-up. The system itself then asks the next "
            "question (or closes the interview), so do not ask or announce it yourself."
        ),
    )
    async def advance_to_next_question(self) -> None:
        """Advance the interview to the next question or trigger conclusion if on the last question."""
        rt = self.runtime
        rt.tracker.on_tool_start("advance_to_next_question")
        try:
            orchestrator = rt.orchestrator
            next_q = orchestrator.advance_question()
            rt.fsm.set_question(orchestrator.current_idx, "tool:advance_to_next_question",
                                total=len(orchestrator.questions))

            if next_q:
                if rt.agent is not None:
                    try:
                        await rt.agent.update_instructions(_instructions_for(orchestrator))
                    except Exception as e:
                        rt.fsm.error("update_instructions", e)
                # Spoken straight after the model's acknowledgement via TTS only. Returning None
                # means LiveKit makes no second LLM call, so there is no silent gap for the
                # candidate to fill (or for a Gemini 503 to break).
                rt.say(next_q.question_text)
                rt.fsm.event("question_asked", source="tool", question_idx=orchestrator.current_idx)
                return None

            asyncio.create_task(rt.conclude(reason="completed"))
            return None
        finally:
            rt.tracker.on_tool_end("advance_to_next_question")


class InterviewRuntime:
    """Owns one interview: explicit state machine, the live AgentSession, recovery and wrap-up."""

    def __init__(self, ctx: JobContext, fsm: InterviewFSM, orchestrator: InterviewOrchestrator,
                 candidate_id: str, role_phrase: str, engines: dict):
        self.ctx = ctx
        self.fsm = fsm
        self.tracker = TurnTracker(fsm)
        self.orchestrator = orchestrator
        self.candidate_id = candidate_id
        self.role_phrase = role_phrase
        self.engines = engines
        self.fnc_ctx = InterviewFunctionContext(self)
        self.tools = [self.fnc_ctx.advance_to_next_question]
        self.session: AgentSession | None = None
        self.agent: Agent | None = None
        self.session_alive = False
        self.recoveries = 0
        self._candidate_buf: list[str] = []
        self.failed_from: Phase | None = None
        self._phase_lock = asyncio.Lock()

    # ------------------------------------------------------------ helpers
    def _guard(self, name, fn):
        """Wrap an event handler so a bug in it is traced instead of silently swallowed."""
        def handler(*args, **kwargs):
            try:
                fn(*args, **kwargs)
            except Exception as e:
                self.fsm.error(f"handler:{name}", e)
        return handler

    def candidate_present(self) -> bool:
        return any(p.identity == self.candidate_id for p in self.ctx.room.remote_participants.values())

    async def publish_control(self, payload: dict) -> None:
        try:
            await self.ctx.room.local_participant.publish_data(
                json.dumps(payload).encode("utf-8"), reliable=True, topic=CONTROL_TOPIC
            )
            self.fsm.event("control_sent", **payload)
        except Exception as e:
            self.fsm.error("publish_control", e, payload=payload)

    def _record(self, speaker: str, text: str) -> None:
        self.fsm.transcript(speaker, text)
        self.orchestrator.append_transcript(speaker, text)
        logger.info(f"[{speaker.upper()}]: {text}")

    def _add_candidate_text(self, text: str) -> None:
        # Streaming STT finalises phrase by phrase; keep one transcript entry per answer.
        self._candidate_buf.append(text)

    def flush_candidate(self) -> None:
        if self._candidate_buf:
            text, self._candidate_buf = " ".join(self._candidate_buf), []
            self._record("candidate", text)

    def say(self, text: str, allow_interruptions: bool = True):
        if self.session is None or not self.session_alive:
            self.fsm.anomaly("say_without_live_session", text=text[:80])
            return None
        return self.session.say(text, allow_interruptions=allow_interruptions)

    # --------------------------------------------------------- session
    def _build_agent(self) -> Agent:
        chat_ctx = None
        if self.orchestrator.transcript:
            chat_ctx = llm.ChatContext()
            for turn in self.orchestrator.transcript:
                chat_ctx.add_message(role="user" if turn.speaker == "candidate" else "assistant", content=turn.text)
        return Agent(instructions=_instructions_for(self.orchestrator), tools=self.tools, chat_ctx=chat_ctx)

    def _build_session(self) -> AgentSession:
        e = self.engines
        session = AgentSession(
            vad=self.ctx.proc.userdata["vad"],
            stt=e["stt"],
            llm=e["llm"],
            tts=e["tts"],
            tools=self.tools,
            # Fully local turn detection: the turn ends after VAD silence plus this delay.
            turn_handling={
                "turn_detection": "vad",
                "endpointing": {
                    "min_delay": float(_env("ENDPOINT_MIN_DELAY", "0.8")),
                    "max_delay": float(_env("ENDPOINT_MAX_DELAY", "3.0")),
                },
            },
        )
        f, tr = self.fsm, self.tracker

        def on_user_state(ev):
            tr.on_user_state(ev.new_state)

        def on_agent_state(ev):
            tr.on_agent_state(ev.new_state)
            if ev.new_state in ("thinking", "speaking"):
                self.flush_candidate()

        def on_user_transcribed(ev):
            text = (getattr(ev, "transcript", "") or "").strip()
            if getattr(ev, "is_final", True) and text:
                tr.on_final_transcript(text)
                self._add_candidate_text(text)

        def on_item_added(ev):
            item = getattr(ev, "item", None)
            role = str(getattr(item, "role", "")).lower()
            text = (getattr(item, "text_content", None) or "").strip() if item else ""
            if text and ("assistant" in role or "agent" in role):
                self.flush_candidate()
                self._record("interviewer", text)

        def on_metrics(ev):
            m = ev.metrics
            name = type(m).__name__
            if name == "VADMetrics":
                return  # periodic, high volume, not useful per turn
            data = {k: v for k, v in m.model_dump().items()
                    if isinstance(v, (int, float, str, bool)) and k not in ("type", "timestamp")}
            f.span(name.replace("Metrics", "").lower(), **data)

        def on_error(ev):
            err = ev.error
            f.error(
                getattr(err, "type", type(err).__name__),
                getattr(err, "error", None) if isinstance(getattr(err, "error", None), BaseException) else None,
                recoverable=getattr(err, "recoverable", None),
                component=type(ev.source).__name__,
                label=getattr(err, "label", None),
                detail=str(err),
            )

        def on_speech_created(ev):
            f.event("speech_created", source=ev.source, user_initiated=ev.user_initiated)

        def on_tools_executed(ev):
            names = [getattr(c, "name", "?") for c in getattr(ev, "function_calls", [])]
            f.event("tools_executed", tools=names)

        def on_close(ev):
            reason = getattr(ev.reason, "value", str(ev.reason))
            self.session_alive = False
            self.flush_candidate()
            if ev.error is not None:
                inner = getattr(ev.error, "error", None)
                f.error(f"session_close:{getattr(ev.error, 'type', 'error')}",
                        inner if isinstance(inner, BaseException) else None,
                        recoverable=False, detail=str(ev.error))
            tr.on_session_closed(reason)
            f.event("session_closed", reason=reason)
            asyncio.create_task(self._after_close(reason))

        handlers = {
            "user_state_changed": on_user_state,
            "agent_state_changed": on_agent_state,
            "user_input_transcribed": on_user_transcribed,
            "conversation_item_added": on_item_added,
            "metrics_collected": on_metrics,
            "error": on_error,
            "speech_created": on_speech_created,
            "function_tools_executed": on_tools_executed,
            "close": on_close,
            "user_transcription_timeout": lambda ev: f.anomaly("user_transcription_timeout"),
            "agent_false_interruption": lambda ev: f.event("agent_false_interruption"),
            "overlapping_speech": lambda ev: f.event("overlapping_speech"),
        }
        for name, fn in handlers.items():
            session.on(name, self._guard(name, fn))
        return session

    async def start(self, opening: str) -> None:
        """Start (or restart) the live conversation. opening: 'greeting' | 'resume'."""
        self.agent = self._build_agent()
        self.session = self._build_session()
        await self.session.start(room=self.ctx.room, agent=self.agent)
        self.session_alive = True
        self.fsm.event("session_started", opening=opening, recoveries=self.recoveries)

        # Allow WebRTC jitter buffer to stabilize before streaming audio
        await asyncio.sleep(0.6)

        failed_while_concluding = self.failed_from in (Phase.CONCLUDING, Phase.CLOSING_SPEECH)
        self.failed_from = None
        if failed_while_concluding or self.orchestrator.is_finished():
            # We failed while wrapping up: go straight back to the goodbye.
            self.fsm.transition_phase(Phase.INTERVIEWING, "resume_into_conclusion")
            await self.conclude(reason="resumed")
            return

        q = self.orchestrator.get_active_question()
        if opening == "resume":
            instructions = (
                "The connection to the candidate dropped briefly and the interview is resuming. "
                "In one short sentence apologise for the interruption, then concisely re-ask the current question"
                + (f": '{q.question_text}'. " if q else ". ")
                + "Do NOT greet the candidate again or reintroduce yourself."
            )
        elif q:
            instructions = (
                f"Give a brief, natural greeting to the candidate for {self.role_phrase}. "
                f"Introduce yourself concisely as their AI interviewer and immediately ask the first question: "
                f"'{q.question_text}'. "
                f"CRITICAL DIRECTIVE: Do NOT state that you have prepared 3 questions, do NOT mention any scripts, phases, or question numbers. "
                f"Simply greet warmly (e.g. 'Hello, welcome to your interview! Let's get started with our first question...') "
                f"and present the question."
            )
        else:
            instructions = f"Warmly welcome the candidate to {self.role_phrase} and ask if they are ready to begin."

        handle = self.session.generate_reply(instructions=instructions)
        try:
            await handle.wait_for_playout()
        except Exception as e:
            self.fsm.error("opening_playout", e)
        if self.fsm.phase in (Phase.GREETING, Phase.RESUMING):
            self.fsm.transition_phase(Phase.INTERVIEWING, "opening_delivered")

    # -------------------------------------------------------- lifecycle
    async def _after_close(self, reason: str) -> None:
        f = self.fsm
        if f.phase in DONE_PHASES:
            return
        if reason == "error" and f.phase in CONVERSATION_PHASES:
            self.failed_from = f.phase
            f.transition_phase(Phase.FAILED, "session_error")
            if self.candidate_present() and self.recoveries < MAX_RECOVERIES:
                await self.recover()
            else:
                f.event("recovery_skipped", candidate_present=self.candidate_present(),
                        recoveries=self.recoveries, max_recoveries=MAX_RECOVERIES)
                await self.evaluate("session_error_unrecovered")
        elif reason == "participant_disconnected":
            await self.evaluate("candidate_left")

    async def recover(self) -> None:
        self.recoveries += 1
        self.fsm.attempt += 1
        self.fsm.transition_phase(Phase.RESUMING, "in_process_recovery", recovery=self.recoveries)
        await asyncio.sleep(1.0)
        try:
            await self.start(opening="resume")
        except Exception as e:
            self.fsm.error("recovery_start", e)
            self.fsm.transition_phase(Phase.FAILED, "recovery_failed")
            await self.evaluate("recovery_failed")

    async def conclude(self, reason: str) -> None:
        f = self.fsm
        async with self._phase_lock:
            if f.phase in (Phase.CONCLUDING, Phase.CLOSING_SPEECH) or f.phase in DONE_PHASES:
                f.event("conclude_ignored", reason=reason, phase=f.phase.value)
                return
            f.transition_phase(Phase.CONCLUDING, reason)

        await self.publish_control({"type": "INTERVIEW_CONCLUDING", "reason": reason})

        if self.session_alive and self.session is not None:
            if reason == "explicit":
                close_prompt = (
                    f"The candidate has concluded the interview. Warmly thank them for their time and thoughtful responses today "
                    f"in {self.role_phrase}. "
                    f"Let them know that their evaluation report is now being finalized and wish them a great day. "
                    f"Keep it concise, friendly, and natural (1 to 2 sentences). Do NOT ask any further questions."
                )
                user_prompt = "The interview has been concluded. Please speak your warm concluding remarks aloud now."
            else:
                close_prompt = user_prompt = None

            f.transition_phase(Phase.CLOSING_SPEECH, "closing_reply_requested")
            if reason == "explicit":
                handle = self.session.generate_reply(
                    instructions=close_prompt, user_input=user_prompt, allow_interruptions=False,
                )
            else:
                # Questions finished: the model has just acknowledged the last answer, so say one
                # fixed closing line instead of asking it for another goodbye.
                handle = self.say(CLOSING_LINE, allow_interruptions=False)
            try:
                # Safety net only for a stuck LLM/TTS call; normal closings finish well inside it.
                if handle is not None:
                    await asyncio.wait_for(handle.wait_for_playout(), timeout=60.0)
                f.event("closing_playout_finished")
            except asyncio.TimeoutError:
                f.anomaly("closing_speech_timeout", timeout_s=60)
            except Exception as e:
                f.error("closing_playout", e)
            if f.phase != Phase.CLOSING_SPEECH:
                # The session died mid-goodbye; recovery owns the interview now.
                f.event("conclude_superseded", phase=f.phase.value)
                return
        else:
            f.anomaly("conclude_without_live_session", reason=reason)

        await self.publish_control({"type": "CONCLUSION_COMPLETED", "reason": reason})
        await asyncio.sleep(0.5)  # let the packet reach the candidate UI
        await self.evaluate(f"concluded:{reason}")
        await self.ctx.room.disconnect()

    async def evaluate(self, cause: str) -> None:
        f = self.fsm
        async with self._phase_lock:
            if f.phase in DONE_PHASES:
                return
            f.transition_phase(Phase.EVALUATING, cause)
        self.flush_candidate()
        try:
            # Fall back to the session history if live transcription captured nothing
            if not self.orchestrator.transcript and self.session is not None:
                for item in getattr(self.session.history, "messages", []):
                    txt = getattr(item, "text_content", None)
                    if txt:
                        self.orchestrator.append_transcript(str(getattr(item, "role", "candidate")), str(txt))
                f.event("transcript_fallback_from_history", turns=len(self.orchestrator.transcript))
            report = await generate_evaluation_report(self.orchestrator)
            f.event("evaluation_saved", overall_score=getattr(report, "overall_score", None),
                    transcript_turns=len(self.orchestrator.transcript))
            f.transition_phase(Phase.ENDED, "evaluation_saved")
        except Exception as e:
            f.error("evaluator", e)
            f.transition_phase(Phase.ENDED, "evaluation_failed")


async def entrypoint(ctx: JobContext):
    """Main worker entrypoint for an interview session (any role)."""
    fsm = InterviewFSM(job_id=ctx.job.id, room=ctx.room.name)
    try:
        await _run_interview(ctx, fsm)
    except Exception as e:
        if isinstance(fsm.writer, BufferWriter):
            fsm.bind(f"job_{ctx.job.id}")
        fsm.error("entrypoint", e, recoverable=False)
        fsm.transition_phase(Phase.FAILED, "unhandled_exception")
        raise


async def _run_interview(ctx: JobContext, fsm: InterviewFSM) -> None:
    logger.info(f"Connecting to room: {ctx.room.name}")
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    fsm.transition_phase(Phase.WAITING_FOR_CANDIDATE, "room_connected")

    # Verify Gemini API key is present
    raw_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    gemini_key = raw_key.strip().strip('"').strip("'") if raw_key else None
    if not gemini_key:
        fsm.bind(f"job_{ctx.job.id}")
        fsm.error("config", None, detail="GEMINI_API_KEY is not set in backend/.env")
        fsm.transition_phase(Phase.FAILED, "missing_gemini_key")
        fsm.transition_phase(Phase.ENDED, "cannot_start")
        return

    # Wait for the candidate participant to join the room
    participant = await ctx.wait_for_participant()
    candidate_id = participant.identity or "candidate-001"

    # Inspect participant metadata for session_id and the role chosen in the UI
    session_id = None
    meta_role = ""
    if getattr(participant, "metadata", None):
        try:
            meta = json.loads(participant.metadata)
            session_id = meta.get("session_id")
            meta_role = (meta.get("role_title") or "").strip()
        except Exception as e:
            fsm.error("participant_metadata", e)

    # The trace file is keyed by the interview session; resume it if it stopped mid-conversation.
    session_key = session_id or candidate_id
    resume: ResumeState | None = find_resumable(session_key, RESUME_WINDOW_S)
    trace_path = fsm.bind(session_key, resume=resume)
    fsm.transition_phase(Phase.CONFIGURING, "candidate_joined", identity=candidate_id,
                         session_id=session_id, trace=os.path.basename(trace_path))
    logger.info(f"Candidate {candidate_id} joined; tracing to {trace_path}")

    # Pipeline configuration: self-hosted STT/TTS on the GPU, Gemini for the LLM only
    llm_model = _env("LLM_MODEL", "gemini-3.1-flash-lite")
    stt_engine = ctx.proc.userdata.get("stt") or moonshine_from_env()  # Moonshine streaming, in-process
    tts_base_url = _env("TTS_BASE_URL", "http://localhost:8890/v1")
    tts_model = _env("TTS_MODEL", "kitten-tts-2-mini")
    tts_voice = _env("TTS_VOICE", "default")
    tts_sample_rate = int(_env("TTS_SAMPLE_RATE", "24000"))
    interview_locale = _env("INTERVIEW_LOCALE", "en-US")
    # Role priority: resume session > role entered when joining > ROLE_TITLE env > general interview
    role_title = meta_role or _env("ROLE_TITLE", GENERAL_ROLE)

    # Load personalized resume questions if available
    custom_data = SessionStore().load_custom_questions(session_id or candidate_id)
    custom_questions = None
    if custom_data and custom_data.get("questions"):
        custom_questions = custom_data["questions"]
        if custom_data.get("role_title") and custom_data["role_title"] != GENERAL_ROLE:
            role_title = custom_data["role_title"]

    orchestrator = InterviewOrchestrator(
        candidate_id=candidate_id,
        role_title=role_title,
        locale=interview_locale,
        questions=custom_questions,
    )
    if resume is not None:
        orchestrator.current_idx = min(resume.question_idx, len(orchestrator.questions))
        for t in resume.transcript:
            orchestrator.transcript.append(TranscriptTurn(speaker=t["speaker"], text=t["text"], timestamp=t["ts"]))
    fsm.question_idx = orchestrator.current_idx

    fsm.event(
        "configured",
        role=role_title,
        questions=len(orchestrator.questions),
        custom_questions=bool(custom_questions),
        llm=llm_model, stt=stt_engine.model, tts=f"{tts_model}/{tts_voice} @ {tts_base_url}",
        vad_min_silence=_env("VAD_MIN_SILENCE", "0.55"),
        endpoint_min=_env("ENDPOINT_MIN_DELAY", "0.8"), endpoint_max=_env("ENDPOINT_MAX_DELAY", "3.0"),
        resumed=resume is not None,
        resumed_from=resume.last_phase.value if resume else None,
    )

    # STT -> LLM -> TTS pipeline. STT is Moonshine streaming in this process; the TTS server is
    # OpenAI-compatible, so the stock openai plugin talks to it (the api_key is a placeholder).
    engines = {
        "stt": stt_engine,
        "llm": google.LLM(model=llm_model, api_key=gemini_key, temperature=float(_env("LLM_TEMPERATURE", "0.6"))),
        "tts": openai.TTS(base_url=tts_base_url, api_key="local", model=tts_model, voice=tts_voice,
                          response_format="pcm", sample_rate=tts_sample_rate),
    }

    role_phrase = "today's interview" if role_title == GENERAL_ROLE else f"the interview for the {role_title} role"
    rt = InterviewRuntime(ctx, fsm, orchestrator, candidate_id, role_phrase, engines)

    # ---- room-level signals
    def on_data_received(packet):
        msg = json.loads(getattr(packet, "data", b"").decode("utf-8"))
        if msg.get("type") == "END_INTERVIEW":
            fsm.event("end_requested_by_candidate")
            asyncio.create_task(rt.conclude(reason="explicit"))

    def on_participant_disconnected(p: rtc.RemoteParticipant):
        if p.identity == candidate_id:
            fsm.event("candidate_left_room")

    def on_track_muted(p, publication):
        if getattr(p, "identity", None) == candidate_id:
            fsm.event("candidate_mic_muted")

    def on_track_unmuted(p, publication):
        if getattr(p, "identity", None) == candidate_id:
            fsm.event("candidate_mic_unmuted")

    def on_track_subscribed(track, publication, p):
        fsm.event("track_subscribed", participant=p.identity, kind=str(track.kind))

    def on_room_disconnected(*args):
        fsm.event("agent_room_disconnected", reason=str(args[0]) if args else None)
        asyncio.create_task(rt.evaluate("agent_room_disconnected"))

    for name, fn in {
        "data_received": on_data_received,
        "participant_disconnected": on_participant_disconnected,
        "track_muted": on_track_muted,
        "track_unmuted": on_track_unmuted,
        "track_subscribed": on_track_subscribed,
        "disconnected": on_room_disconnected,
    }.items():
        ctx.room.on(name, rt._guard(f"room:{name}", fn))

    async def on_shutdown(reason: str = ""):
        fsm.event("job_shutdown", reason=reason)
        await rt.evaluate("job_shutdown")

    ctx.add_shutdown_callback(on_shutdown)

    if resume is not None:
        fsm.transition_phase(Phase.RESUMING, "new_job_resumes_interrupted_run",
                             previous_attempt=resume.attempt - 1, last_phase=resume.last_phase.value)
        rt.failed_from = resume.last_phase if resume.last_phase in (Phase.CONCLUDING, Phase.CLOSING_SPEECH) else None
        await rt.start(opening="resume")
    else:
        fsm.transition_phase(Phase.GREETING, "starting_session")
        await rt.start(opening="greeting")


if __name__ == "__main__":
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
            num_idle_processes=int(os.getenv("NUM_IDLE_PROCESSES", "1")),
            shutdown_process_timeout=float(os.getenv("SHUTDOWN_PROCESS_TIMEOUT", "60.0")),
        )
    )
