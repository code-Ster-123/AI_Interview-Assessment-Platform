"""Realtime interview agent.

LiveKit owns the audio: Silero VAD, the v1-mini end-of-turn model, Moonshine STT, KittenTTS.
This file owns one thing: what to do with the candidate's answer.

Per answer:
  1. Candidate speaks and pauses. VAD + end-of-turn model commit a *provisional* turn
     (min endpointing delay 1 s).
  2. The text is appended to the answer buffer and Gemini evaluates the whole buffer right away.
  3. In parallel a gate runs. It opens when BOTH hold:
       - silence: 2 s since the last detected speech (not from EOT), so the waits overlap;
       - STT settled: Moonshine has transcribed all audio up to the end of speech and delivered
         its final text. The answer text comes from those STT finals, not from LiveKit's commit,
         so a slow STT can never leave the tail of an answer out of the decision.
     A final that arrives while the gate is closed is appended and the evaluation restarts.
  4. If the candidate speaks again before the gate expires, the gate is cancelled and the
     evaluation is thrown away. The new speech is appended and the cycle restarts.
  5. Gate expired + decision ready -> act: ADVANCE / PROBE / REPHRASE / WAIT, or conclude after
     the last question. Spoken text streams from Gemini straight into KittenTTS.
"""
import asyncio
import json
import logging
import os

from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import (
    Agent, AgentSession, AutoSubscribe, JobContext, JobProcess, WorkerOptions, cli, inference, llm,
)
from livekit.agents.llm import StopResponse
from livekit.plugins import google, openai, silero

import decider
from evaluator import generate_evaluation_report
from interview_fsm import (
    CONVERSATION_PHASES, DONE_PHASES, BufferWriter, InterviewFSM, Phase, ResumeState,
    TurnState as T, find_resumable,
)
from moonshine_stt import from_env as moonshine_from_env
from orchestrator import InterviewOrchestrator
from prompts import get_decision_instructions
from schemas import GENERAL_ROLE, TranscriptTurn
from session_store import SessionStore

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("interviewer")


def _env(name: str, default: str) -> str:
    return (os.getenv(name) or default).strip().strip('"').strip("'")


ENDPOINT_MIN_DELAY = float(_env("ENDPOINT_MIN_DELAY", "1.0"))   # provisional EOT after this much silence
ENDPOINT_MAX_DELAY = float(_env("ENDPOINT_MAX_DELAY", "3.0"))   # ...or this much if the EOT model says "not done"
SILENCE_GATE_S = float(_env("SILENCE_GATE_S", "2.0"))           # measured from the last detected speech
STT_SETTLE_TIMEOUT_S = float(_env("STT_SETTLE_TIMEOUT_S", "5.0"))  # max wait for STT to finish the turn's audio
WAIT_MAX_S = float(_env("WAIT_MAX_S", "4.0"))                   # after a WAIT, decide anyway after this silence
DECISION_TIMEOUT_S = float(_env("DECISION_TIMEOUT_S", "10"))
MAX_RECOVERIES = int(_env("MAX_SESSION_RECOVERIES", "2"))
RESUME_WINDOW_S = float(_env("RESUME_WINDOW_S", "600"))
CONTROL_TOPIC = "interview_control"

FALLBACK_LINE = "Sorry, I lost my train of thought for a second. Could you say a little more about that?"
CLOSING_LINE = (
    "That was the last question, so we're all done. Thank you for your time and your thoughtful answers today. "
    "Your evaluation report is being generated now. Have a wonderful day!"
)
EXPLICIT_CLOSING_LINE = (
    "Thank you for your time today. Your evaluation report is being generated now. Have a wonderful day!"
)


def prewarm(proc: JobProcess):
    """Load VAD and STT in idle worker processes so a joining candidate pays no cold start."""
    proc.userdata["vad"] = silero.VAD.load(min_silence_duration=float(_env("VAD_MIN_SILENCE", "0.55")))
    stt = moonshine_from_env()
    stt.transcriber()
    proc.userdata["stt"] = stt


class InterviewAgent(Agent):
    """Hands each committed turn to the runtime; StopResponse stops LiveKit's own LLM reply."""

    def __init__(self, runtime: "InterviewRuntime"):
        super().__init__(instructions="Turns are handled by InterviewRuntime.")
        self.runtime = runtime

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        try:
            self.runtime.on_turn_committed(new_message.text_content or "")
        except Exception as e:
            self.runtime.fsm.error("on_turn_committed", e)
        raise StopResponse()


class InterviewRuntime:
    def __init__(self, ctx: JobContext, fsm: InterviewFSM, orchestrator: InterviewOrchestrator,
                 candidate_id: str, role_phrase: str, engines: dict):
        self.ctx, self.fsm, self.orchestrator = ctx, fsm, orchestrator
        self.candidate_id, self.role_phrase, self.engines = candidate_id, role_phrase, engines
        self.session: AgentSession | None = None
        self.session_alive = False
        self.recoveries = 0
        self.failed_from: Phase | None = None
        self._phase_lock = asyncio.Lock()
        # Answer state
        self._answer: list[str] = []                # committed fragments of the current answer
        self._dialog: list[tuple[str, str]] = []    # (speaker, text) for the active question
        self._speech_end = 0.0                      # loop time the candidate last stopped speaking
        self._eval_id = 0
        self._pending: asyncio.Task | None = None   # evaluation that speech can still invalidate
        self._acting: asyncio.Task | None = None    # decision being carried out (not cancellable)
        # STT: when Moonshine reports finals and flushes itself, the answer is built from its
        # finals and the gate waits until a flush requested after the last speech has completed.
        self._stt_settled = asyncio.Event()
        self._stt_settled.set()
        self._stt_hooked = False

    # ------------------------------------------------------------------ helpers
    def _guard(self, name, fn):
        def handler(*args, **kwargs):
            try:
                fn(*args, **kwargs)
            except Exception as e:
                self.fsm.error(f"handler:{name}", e)
        return handler

    def _turn(self, to: T, cause: str, **attrs) -> None:
        if self.fsm.turn != to:
            self.fsm.transition_turn(to, cause, **attrs)

    def _record(self, speaker: str, text: str) -> None:
        self.fsm.transcript(speaker, text)
        self.orchestrator.append_transcript(speaker, text)
        logger.info(f"[{speaker.upper()}]: {text}")

    def candidate_present(self) -> bool:
        return any(p.identity == self.candidate_id for p in self.ctx.room.remote_participants.values())

    async def publish_control(self, payload: dict) -> None:
        try:
            await self.ctx.room.local_participant.publish_data(
                json.dumps(payload).encode("utf-8"), reliable=True, topic=CONTROL_TOPIC)
            self.fsm.event("control_sent", **payload)
        except Exception as e:
            self.fsm.error("publish_control", e, payload=payload)

    def say(self, text, allow_interruptions: bool = True):
        """Speak a string, or stream an async iterator of text into TTS. Strings are transcribed here."""
        if self.session is None or not self.session_alive:
            self.fsm.anomaly("say_without_live_session")
            return None
        if isinstance(text, str):
            self._record("interviewer", text)
        return self.session.say(text, allow_interruptions=allow_interruptions, add_to_chat_ctx=False)

    @staticmethod
    async def _wait(handle) -> None:
        if handle is not None:
            try:
                await handle.wait_for_playout()
            except Exception:
                pass

    # ------------------------------------------------------------------ speech signals
    def on_user_speech_start(self, reason: str = "candidate_resumed") -> None:
        """VAD heard the candidate: cancel the silence gate and invalidate the evaluation."""
        if self._pending is not None and not self._pending.done():
            self._pending.cancel()
            self.fsm.event("evaluation_invalidated", eval_id=self._eval_id, reason=reason)
        self._pending = None

    def on_user_speech_end(self) -> None:
        self._speech_end = asyncio.get_running_loop().time()
        if self._stt_hooked:
            self._stt_settled.clear()  # this speech is not transcribed until its flush completes

    def on_stt_final(self, text: str) -> None:
        """A final line from Moonshine. Part of the current answer, wherever the turn logic is."""
        f = self.fsm
        text = text.strip()
        if not text:
            return
        if f.phase != Phase.INTERVIEWING:
            f.event("stt_final_ignored", phase=f.phase.value, words=len(text.split()))
            return
        self._answer.append(text)
        f.event("stt_final", words=len(text.split()), parts=len(self._answer))
        if self._pending is not None and not self._pending.done():
            # The evaluation in flight did not see this text: redo it on the full answer.
            self.on_user_speech_start("stt_final")
            self._eval_id += 1
            self._pending = asyncio.create_task(self._evaluate(self._eval_id))

    def on_stt_flushed(self, requested_at: float) -> None:
        loop_now = asyncio.get_running_loop().time()
        covers_speech = requested_at >= self._speech_end
        self.fsm.event("stt_flushed", lag_s=round(loop_now - requested_at, 3), covers_last_speech=covers_speech)
        if covers_speech:
            self._stt_settled.set()

    def on_turn_committed(self, text: str) -> None:
        """Provisional end of turn: append and evaluate the whole answer so far."""
        f = self.fsm
        text = text.strip()
        if f.phase != Phase.INTERVIEWING:
            f.event("turn_ignored", phase=f.phase.value, words=len(text.split()))
            return
        if not self._stt_hooked and text:
            self._answer.append(text)  # STT without hooks: LiveKit's committed text is the answer
        f.event("turn_committed", words=len(text.split()), buffered_words=len(" ".join(self._answer).split()))
        if not self._answer and not text:
            return
        self.on_user_speech_start("newer_commit")
        self._turn(T.THINKING, "provisional_eot")
        self._eval_id += 1
        self._pending = asyncio.create_task(self._evaluate(self._eval_id))

    # ------------------------------------------------------------------ evaluate
    async def _evaluate(self, eid: int, allow_wait: bool = True, not_before: float = 0.0) -> None:
        f, orch = self.fsm, self.orchestrator
        loop = asyncio.get_running_loop()
        if self._acting is not None and not self._acting.done():
            await asyncio.wait({self._acting})  # let the previous decision finish speaking first
        if not_before:
            await asyncio.sleep(max(0.0, not_before - loop.time()))
        q = orch.get_active_question()
        if q is None or f.phase != Phase.INTERVIEWING:
            return
        if not self._answer:
            # LiveKit committed before any STT final reached us: wait for it (it restarts this).
            await self._wait_for_stt(eid)
            return

        parts = len(self._answer)
        answer = " ".join(self._answer)
        dialog = self._dialog + [("candidate", answer)]
        f.event("evaluation_started", eval_id=eid, question_idx=orch.current_idx,
                parts=len(self._answer), words=len(answer.split()), allow_wait=allow_wait)
        ctx = decider.build_context(self._instructions(allow_wait), dialog)
        call = asyncio.create_task(decider.decide(self.engines["llm"], ctx, timeout=DECISION_TIMEOUT_S))
        try:
            # The gate: silence since the last speech AND STT settled. Gemini runs meanwhile.
            t0 = loop.time()
            gate = self._speech_end + SILENCE_GATE_S - loop.time()
            if gate > 0:
                await asyncio.sleep(gate)
            stt_ok = await self._wait_for_stt(eid)
            f.event("silence_gate_passed", eval_id=eid, waited_s=round(loop.time() - t0, 3),
                    stt_settled=stt_ok, decision_ready=call.done())
            decision = await call
        except asyncio.CancelledError:
            await self._discard(call)
            raise
        except Exception as e:
            self._pending = None
            f.error("decision_failed", e, eval_id=eid)
            self.say(FALLBACK_LINE)
            return

        # Point of no return: from here new speech no longer invalidates this evaluation.
        self._pending = None
        self._acting = asyncio.current_task()
        await self._act(eid, decision, answer, parts, dialog, q, allow_wait)

    async def _wait_for_stt(self, eid: int) -> bool:
        """Wait until STT has delivered the finals for all speech so far. False on timeout."""
        if self._stt_settled.is_set():
            return True
        self.fsm.event("waiting_for_stt", eval_id=eid)
        try:
            await asyncio.wait_for(self._stt_settled.wait(), timeout=STT_SETTLE_TIMEOUT_S)
            return True
        except asyncio.TimeoutError:
            self.fsm.anomaly("stt_settle_timeout", eval_id=eid, timeout_s=STT_SETTLE_TIMEOUT_S)
            self._stt_settled.set()
            return False

    @staticmethod
    async def _discard(call: asyncio.Task) -> None:
        if not call.done():
            call.cancel()
        try:
            decision = await call
            await decision.close()
        except BaseException:
            pass

    def _instructions(self, allow_wait: bool) -> str:
        o = self.orchestrator
        q = o.get_active_question()
        return get_decision_instructions(
            role_title=o.role_title, locale=o.locale, active_question=q.question_text,
            mandate_criteria=q.mandate_criteria, probes_used=o.current_probe_count, max_probes=q.max_probes,
            simpler_question=getattr(q, "simpler_question", None), allow_wait=allow_wait)

    # ------------------------------------------------------------------ act
    async def _act(self, eid, decision, answer, parts, dialog, q, allow_wait) -> None:
        f, orch = self.fsm, self.orchestrator
        action = decision.action
        timing = dict(ttft_s=round(decision.ttft, 3), decided_after_s=round(decision.decided_after, 3))

        if action == "WAIT":
            await decision.close()
            if allow_wait:
                # Answer is unfinished: keep the buffer, listen on; decide anyway after WAIT_MAX_S of silence.
                f.event("decision", eval_id=eid, action="WAIT", question_idx=orch.current_idx, **timing)
                self._turn(T.LISTENING, "waiting_for_more")
                self._eval_id += 1
                self._pending = asyncio.create_task(self._evaluate(
                    self._eval_id, allow_wait=False, not_before=self._speech_end + WAIT_MAX_S))
                return
            f.anomaly("wait_after_timeout", eval_id=eid)
            action = "ADVANCE_NO_REMARK"
        if action == "UNKNOWN":
            f.anomaly("unparseable_decision", eval_id=eid, raw=decision.raw_action)
            action = "PROBE"
        if action == "PROBE" and orch.current_probe_count >= q.max_probes:
            f.event("probe_limit_reached", eval_id=eid, probes=orch.current_probe_count)
            await decision.close()
            action = "ADVANCE_NO_REMARK"

        # The answer is consumed: it becomes one transcript entry and part of this question's dialog.
        del self._answer[:parts]  # only what was judged; a final that just arrived stays
        self._record("candidate", answer)
        self._dialog = dialog
        f.event("decision", eval_id=eid, action=action, question_idx=orch.current_idx, **timing)

        if action == "PROBE":
            orch.record_probe()
            await self._speak_stream(decision)
        elif action == "REPHRASE":
            line = await decision.full_text() or f"Sure, here it is again. {q.question_text}"
            self._dialog.append(("interviewer", line))
            await self._wait(self.say(line))
        else:  # ADVANCE / ADVANCE_NO_REMARK
            if action == "ADVANCE":
                await self._speak_stream(decision)  # the one-line acknowledgement
            next_q = orch.advance_question()
            f.set_question(orch.current_idx, f"decision:{action.lower()}", total=len(orch.questions))
            if next_q is None:
                asyncio.create_task(self.conclude(reason="completed"))
                return
            self._dialog = [("interviewer", next_q.question_text)]
            f.event("question_asked", question_idx=orch.current_idx)
            await self._wait(self.say(next_q.question_text))

    async def _speak_stream(self, decision) -> None:
        await self._wait(self.say(decision.text()))
        if decision.spoken_text:
            self._record("interviewer", decision.spoken_text)
            self._dialog.append(("interviewer", decision.spoken_text))

    # ------------------------------------------------------------------ session
    def _turn_detector(self):
        if _env("TURN_DETECTOR", "v1-mini") == "vad":
            return "vad"
        try:
            return inference.TurnDetector(version="v1-mini")
        except Exception as e:
            self.fsm.error("turn_detector_unavailable", e)
            return "vad"

    def _build_agent(self) -> Agent:
        return InterviewAgent(self)

    def _build_session(self) -> AgentSession:
        e, f = self.engines, self.fsm
        if hasattr(e["stt"], "listener"):
            e["stt"].listener = self
            self._stt_hooked = True
        session = AgentSession(
            vad=self.ctx.proc.userdata["vad"], stt=e["stt"], llm=e["llm"], tts=e["tts"],
            turn_handling={
                "turn_detection": self._turn_detector(),
                "endpointing": {"min_delay": ENDPOINT_MIN_DELAY, "max_delay": ENDPOINT_MAX_DELAY},
                "preemptive_generation": {"enabled": False},
            },
        )

        def on_user_state(ev):
            if ev.new_state == "speaking":
                if f.turn == T.AGENT_SPEAKING:
                    self._turn(T.INTERRUPTED, "barge_in")
                self._turn(T.USER_SPEAKING, "vad_speech_start")
                self.on_user_speech_start()
            elif getattr(ev, "old_state", None) == "speaking":
                self.on_user_speech_end()
                self._turn(T.TRANSCRIBING, "vad_speech_end")

        def on_agent_state(ev):
            if ev.new_state == "speaking" and f.turn != T.USER_SPEAKING:
                self._turn(T.AGENT_SPEAKING, "playout_started")
            elif ev.new_state in ("listening", "idle") and f.turn == T.AGENT_SPEAKING:
                self._turn(T.LISTENING, "playout_finished")

        def on_metrics(ev):
            name = type(ev.metrics).__name__
            if name != "VADMetrics":
                data = {k: v for k, v in ev.metrics.model_dump().items()
                        if isinstance(v, (int, float, str, bool)) and k not in ("type", "timestamp")}
                f.span(name.replace("Metrics", "").lower(), **data)

        def on_error(ev):
            err = ev.error
            inner = getattr(err, "error", None)
            f.error(getattr(err, "type", type(err).__name__), inner if isinstance(inner, BaseException) else None,
                    recoverable=getattr(err, "recoverable", None), component=type(ev.source).__name__,
                    detail=str(err))

        def on_close(ev):
            reason = getattr(ev.reason, "value", str(ev.reason))
            self.session_alive = False
            if ev.error is not None:
                inner = getattr(ev.error, "error", None)
                f.error(f"session_close:{getattr(ev.error, 'type', 'error')}",
                        inner if isinstance(inner, BaseException) else None, recoverable=False, detail=str(ev.error))
            self._turn(T.IDLE, f"session_closed:{reason}")
            f.event("session_closed", reason=reason)
            asyncio.create_task(self._after_close(reason))

        for name, fn in {"user_state_changed": on_user_state, "agent_state_changed": on_agent_state,
                         "metrics_collected": on_metrics,
                         "error": on_error, "close": on_close}.items():
            session.on(name, self._guard(name, fn))
        return session

    async def _warm_llm(self) -> None:
        """Open the Gemini connection before the first answer so it doesn't pay the cold start."""
        try:
            ctx = llm.ChatContext()
            ctx.add_message(role="user", content="Reply with the single word OK.")
            async with self.engines["llm"].chat(chat_ctx=ctx) as stream:
                async for _ in stream:
                    break
            self.fsm.event("llm_warmed")
        except Exception as e:
            self.fsm.error("llm_warmup", e)

    async def start(self, opening: str) -> None:
        """Start (or restart) the live conversation. opening: 'greeting' | 'resume'."""
        self.session = self._build_session()
        await self.session.start(room=self.ctx.room, agent=self._build_agent())
        self.session_alive = True
        self.fsm.event("session_started", opening=opening, recoveries=self.recoveries)
        await asyncio.sleep(float(_env("GREETING_DELAY_S", "0.2")))  # candidate's audio track settles

        failed_while_concluding = self.failed_from in (Phase.CONCLUDING, Phase.CLOSING_SPEECH)
        self.failed_from = None
        if failed_while_concluding or self.orchestrator.is_finished():
            self.fsm.transition_phase(Phase.INTERVIEWING, "resume_into_conclusion")
            await self.conclude(reason="resumed")
            return
        if self.engines.get("llm") is not None:
            asyncio.create_task(self._warm_llm())

        q = self.orchestrator.get_active_question()
        if opening == "resume":
            line = ("Sorry about that, we lost the connection for a moment. Let's pick up where we left off. "
                    + q.question_text)
        else:
            line = (f"Hello, and welcome to {self.role_phrase}. I'm your AI interviewer. "
                    f"Let's get started with the first question. {q.question_text}")
        self._dialog, self._answer = [("interviewer", q.question_text)], []
        self.fsm.event("opening_spoken", opening=opening)
        await self._wait(self.say(line))
        if self.fsm.phase in (Phase.GREETING, Phase.RESUMING):
            self.fsm.transition_phase(Phase.INTERVIEWING, "opening_delivered")

    # ------------------------------------------------------------------ lifecycle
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
                f.event("recovery_skipped", candidate_present=self.candidate_present(), recoveries=self.recoveries)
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
        self.on_user_speech_start("concluding")
        await self.publish_control({"type": "INTERVIEW_CONCLUDING", "reason": reason})

        if self.session_alive and self.session is not None:
            f.transition_phase(Phase.CLOSING_SPEECH, "closing_line")
            handle = self.say(EXPLICIT_CLOSING_LINE if reason == "explicit" else CLOSING_LINE,
                              allow_interruptions=False)
            try:
                if handle is not None:
                    await asyncio.wait_for(handle.wait_for_playout(), timeout=60.0)
                f.event("closing_playout_finished")
            except asyncio.TimeoutError:
                f.anomaly("closing_speech_timeout", timeout_s=60)
            except Exception as e:
                f.error("closing_playout", e)
            if f.phase != Phase.CLOSING_SPEECH:
                f.event("conclude_superseded", phase=f.phase.value)  # session died mid-goodbye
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
        if self._answer:  # an answer that never got a decision still belongs in the transcript
            self._record("candidate", " ".join(self._answer))
            self._answer = []
        try:
            report = await generate_evaluation_report(self.orchestrator)
            f.event("evaluation_saved", overall_score=getattr(report, "overall_score", None),
                    transcript_turns=len(self.orchestrator.transcript))
            f.transition_phase(Phase.ENDED, "evaluation_saved")
        except Exception as e:
            f.error("evaluator", e)
            f.transition_phase(Phase.ENDED, "evaluation_failed")


# ---------------------------------------------------------------------- worker entrypoint
async def entrypoint(ctx: JobContext):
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
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    fsm.transition_phase(Phase.WAITING_FOR_CANDIDATE, "room_connected")

    gemini_key = _env("GEMINI_API_KEY", "") or _env("GOOGLE_API_KEY", "")
    if not gemini_key:
        fsm.bind(f"job_{ctx.job.id}")
        fsm.error("config", None, detail="GEMINI_API_KEY is not set in backend/.env")
        fsm.transition_phase(Phase.FAILED, "missing_gemini_key")
        fsm.transition_phase(Phase.ENDED, "cannot_start")
        return

    participant = await ctx.wait_for_participant()
    candidate_id = participant.identity or "candidate-001"
    session_id, meta_role = None, ""
    if getattr(participant, "metadata", None):
        try:
            meta = json.loads(participant.metadata)
            session_id = meta.get("session_id")
            meta_role = (meta.get("role_title") or "").strip()
        except Exception as e:
            fsm.error("participant_metadata", e)

    session_key = session_id or candidate_id
    resume: ResumeState | None = find_resumable(session_key, RESUME_WINDOW_S)
    trace_path = fsm.bind(session_key, resume=resume)
    fsm.transition_phase(Phase.CONFIGURING, "candidate_joined", identity=candidate_id,
                         session_id=session_id, trace=os.path.basename(trace_path))

    role_title = meta_role or _env("ROLE_TITLE", GENERAL_ROLE)
    custom = SessionStore().load_custom_questions(session_key)
    questions = None
    if custom and custom.get("questions"):
        questions = custom["questions"]
        if custom.get("role_title") and custom["role_title"] != GENERAL_ROLE:
            role_title = custom["role_title"]
    orchestrator = InterviewOrchestrator(candidate_id=candidate_id, role_title=role_title,
                                         locale=_env("INTERVIEW_LOCALE", "en-US"), questions=questions)
    if resume is not None:
        orchestrator.current_idx = min(resume.question_idx, len(orchestrator.questions))
        for t in resume.transcript:
            orchestrator.transcript.append(TranscriptTurn(speaker=t["speaker"], text=t["text"], timestamp=t["ts"]))
    fsm.question_idx = orchestrator.current_idx

    llm_model = _env("LLM_MODEL", "gemini-3.1-flash-lite")
    tts_url, tts_model, tts_voice = (_env("TTS_BASE_URL", "http://localhost:8890/v1"),
                                     _env("TTS_MODEL", "kitten-tts-2-mini"), _env("TTS_VOICE", "default"))
    engines = {
        "stt": ctx.proc.userdata.get("stt") or moonshine_from_env(),
        "llm": google.LLM(model=llm_model, api_key=gemini_key, temperature=float(_env("LLM_TEMPERATURE", "0.6"))),
        "tts": openai.TTS(base_url=tts_url, api_key="local", model=tts_model, voice=tts_voice,
                          response_format="pcm", sample_rate=int(_env("TTS_SAMPLE_RATE", "24000"))),
    }
    fsm.event("configured", role=role_title, questions=len(orchestrator.questions), custom_questions=bool(questions),
              llm=llm_model, stt=engines["stt"].model, tts=f"{tts_model}/{tts_voice}",
              turn_detector=_env("TURN_DETECTOR", "v1-mini"), endpoint_min=ENDPOINT_MIN_DELAY,
              endpoint_max=ENDPOINT_MAX_DELAY, silence_gate=SILENCE_GATE_S, wait_max=WAIT_MAX_S,
              resumed=resume is not None)

    role_phrase = "today's interview" if role_title == GENERAL_ROLE else f"the interview for the {role_title} role"
    rt = InterviewRuntime(ctx, fsm, orchestrator, candidate_id, role_phrase, engines)

    def on_data(packet):
        if json.loads(packet.data.decode("utf-8")).get("type") == "END_INTERVIEW":
            fsm.event("end_requested_by_candidate")
            asyncio.create_task(rt.conclude(reason="explicit"))

    def on_room_disconnected(*args):
        fsm.event("agent_room_disconnected", reason=str(args[0]) if args else None)
        asyncio.create_task(rt.evaluate("agent_room_disconnected"))

    def candidate_event(name):
        return lambda p, *a: fsm.event(name) if getattr(p, "identity", None) == candidate_id else None

    for name, fn in {"data_received": on_data, "disconnected": on_room_disconnected,
                     "participant_disconnected": candidate_event("candidate_left_room"),
                     "track_muted": candidate_event("candidate_mic_muted"),
                     "track_unmuted": candidate_event("candidate_mic_unmuted")}.items():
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
    cli.run_app(WorkerOptions(
        entrypoint_fnc=entrypoint, prewarm_fnc=prewarm,
        num_idle_processes=int(_env("NUM_IDLE_PROCESSES", "1")),
        shutdown_process_timeout=float(_env("SHUTDOWN_PROCESS_TIMEOUT", "60.0")),
    ))
