import os
import asyncio
import logging
from dotenv import load_dotenv

from livekit.agents import (
    Agent,
    AgentSession,
    AutoSubscribe,
    JobContext,
    JobProcess,
    WorkerOptions,
    cli,
    llm,
)
from livekit.plugins import google

from schemas import LocaleEnum
from orchestrator import InterviewOrchestrator
from prompts import get_interviewer_instructions, get_wrap_up_instructions
from evaluator import generate_evaluation_report
from session_store import RedisSessionStore
from tasks import dispatch_evaluation_task

# Load environment configuration
load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("technical-interviewer")

# Compatibility alias for tool decorator
ai_callable = getattr(llm, "ai_callable", getattr(llm, "function_tool", None))
FunctionContext = getattr(llm, "FunctionContext", object)


def prewarm(proc: JobProcess):
    """Prewarm function executed in idle processes to eliminate cold-start latency."""
    logger.info("Pre-warming technical interviewer worker process...")
    proc.userdata["google"] = google
    try:
        import anyio.abc._subprocesses
    except Exception:
        pass


class InterviewFunctionContext(FunctionContext):
    """LiveKit FunctionContext providing LLM tools for state-orchestrated interviews."""

    def __init__(
        self,
        orchestrator: InterviewOrchestrator,
        session_ref: AgentSession = None,
        agent_ref: Agent = None,
        eval_callback=None,
        conclude_callback=None,
    ):
        super().__init__()
        self.orchestrator = orchestrator
        self.session = session_ref
        self.agent = agent_ref
        self.eval_callback = eval_callback
        self.conclude_callback = conclude_callback

    @ai_callable(
        description="Call this function when the candidate has adequately satisfied the required mandate criteria for the current question, OR when maximum probing attempts have been exhausted and it is time to move to the next question."
    )
    async def advance_to_next_question(self) -> str:
        """Advance the interview state machine to the next question or conclude the session."""
        next_q = self.orchestrator.advance_question()
        logger.info(
            f"State Machine Transition: {self.orchestrator.get_progress_summary()}"
        )

        if next_q:
            new_instructions = get_interviewer_instructions(
                role_title=self.orchestrator.role_title,
                locale=self.orchestrator.locale,
                active_question=next_q.question_text,
                mandate_criteria=next_q.mandate_criteria,
                current_probe=self.orchestrator.current_probe_count,
                max_probes=next_q.max_probes,
                q_num=self.orchestrator.current_idx + 1,
                total_q=len(self.orchestrator.questions),
            )

            # Update the agent's active system instructions
            if self.agent:
                self.agent.instructions = new_instructions
            if self.session and hasattr(self.session, "update_agent"):
                self.session.update_agent(self.agent)

            transition_text = (
                f"Got it. Let's move on to the next question: {next_q.question_text}"
            )
            logger.info(f"Speaking transition to next question: {next_q.id}")

            if self.session:
                asyncio.create_task(
                    self.session.generate_reply(
                        instructions=f"Say: '{transition_text}' clearly and naturally, then pause and wait for the candidate's answer."
                    )
                )

            return f"Advanced to Question {self.orchestrator.current_idx + 1}: {next_q.question_text}"
        else:
            # All questions completed (e.g. after concluding the 3rd question)
            logger.info("All interview stages concluded. Initiating graceful wrap-up.")
            if self.conclude_callback:
                asyncio.create_task(self.conclude_callback(reason="completed"))
            elif self.eval_callback:
                asyncio.create_task(self.eval_callback())

            return "All questions in the question bank have concluded. Delivering final closing remarks to the candidate."


async def entrypoint(ctx: JobContext):
    """Main worker entrypoint for Technical Interviewer session."""
    logger.info(f"Connecting to room: {ctx.room.name}")
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)

    # Verify Gemini API key is present
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not gemini_key:
        logger.error("GEMINI_API_KEY is not set. Please set it in backend/.env")
        return

    # Wait for the candidate participant to join the room
    participant = await ctx.wait_for_participant()
    candidate_id = participant.identity or "candidate-001"
    logger.info(f"Candidate participant connected: {candidate_id}")

    # Inspect participant metadata for session_id
    session_id = None
    if getattr(participant, "metadata", None):
        try:
            meta = json.loads(participant.metadata)
            session_id = meta.get("session_id")
            logger.info(f"Received participant session_id from metadata: {session_id}")
        except Exception as e:
            logger.warning(f"Could not parse participant metadata: {e}")

    # Model and Voice configurations
    model_name = os.getenv("GEMINI_MODEL", "gemini-3.8-live")
    voice_name = os.getenv("GEMINI_VOICE", "Aoede")
    interview_locale = os.getenv("INTERVIEW_LOCALE", "en-US")
    role_title = os.getenv("ROLE_TITLE", "Senior Machine Learning Engineer")

    # Initialize Redis session store (WAL, Crash recovery, & Custom Questions)
    session_store = RedisSessionStore()

    # Bridge: Load personalized resume questions if available
    custom_data = session_store.load_custom_questions(session_id or candidate_id)
    custom_questions = None
    if custom_data and custom_data.get("questions"):
        custom_questions = custom_data["questions"]
        if custom_data.get("role_title"):
            role_title = custom_data["role_title"]
        logger.info(
            f"🎯 Successfully loaded {len(custom_questions)} personalized resume questions for {candidate_id}! Role: {role_title}"
        )

    logger.info(
        f"Initializing Interviewer with {model_name} | Voice: {voice_name} | Locale: {interview_locale} | Role: {role_title}"
    )

    # Initialize State Machine Orchestrator with custom questions if available
    orchestrator = InterviewOrchestrator(
        candidate_id=candidate_id,
        role_title=role_title,
        locale=interview_locale,
        questions=custom_questions,
        session_store=session_store,
    )

    # Check if this candidate was interrupted and can be resumed from Redis
    resumed = orchestrator.restore_from_store()

    # Initialize Gemini Realtime model
    realtime_model = google.realtime.RealtimeModel(
        model=model_name,
        voice=voice_name,
        api_key=gemini_key,
    )

    # Active question & instructions
    active_q = orchestrator.get_active_question()
    initial_instructions = get_interviewer_instructions(
        role_title=orchestrator.role_title,
        locale=orchestrator.locale,
        active_question=active_q.question_text if active_q else "Introduction",
        mandate_criteria=active_q.mandate_criteria if active_q else [],
        current_probe=orchestrator.current_probe_count,
        max_probes=active_q.max_probes if active_q else 2,
        q_num=orchestrator.current_idx + 1,
        total_q=len(orchestrator.questions),
    )

    # Evaluation coordinator
    eval_lock = asyncio.Lock()
    eval_completed = False

    async def run_evaluation():
        nonlocal eval_completed
        async with eval_lock:
            if eval_completed:
                return
            eval_completed = True

        logger.info(
            f"Initiating evaluation pipeline for {orchestrator.candidate_id}..."
        )
        try:
            # Sync fallback turns if live transcription was silent
            if not orchestrator.transcript and hasattr(session, "history"):
                for item in getattr(session.history, "messages", []):
                    r = getattr(item, "role", "candidate")
                    txt = getattr(item, "text_content", None) or getattr(
                        item, "content", None
                    )
                    if txt:
                        orchestrator.append_transcript(str(r), str(txt))

            # Strategy 1: Attempt Celery decoupled async task dispatch
            task_id = dispatch_evaluation_task(
                candidate_id=orchestrator.candidate_id,
                role_title=orchestrator.role_title,
                locale=orchestrator.locale,
                transcript_turns=orchestrator.transcript,
                questions_data=orchestrator.questions,
            )

            if task_id:
                logger.info(f"✅ Evaluation delegated to Celery task: {task_id}")
                return

            # Strategy 2: Graceful fallback to direct in-process evaluation if Celery is not active
            logger.info("Celery unavailable; executing in-process evaluation fallback...")
            await generate_evaluation_report(orchestrator)
        except Exception as e:
            logger.error(
                f"Error during post-interview evaluation report generation: {e}",
                exc_info=True,
            )

    # Tool and Function Context
    fnc_ctx = InterviewFunctionContext(
        orchestrator=orchestrator,
        eval_callback=run_evaluation,
    )

    # Configure tool list for Agent
    tools = [fnc_ctx.advance_to_next_question]

    # Initialize Agent and Session
    agent = Agent(instructions=initial_instructions, tools=tools)
    fnc_ctx.agent = agent

    session = AgentSession(llm=realtime_model, tools=tools)
    fnc_ctx.session = session

    # Hook real-time transcript capture (syncs to orchestrator + Redis WAL)
    @session.on("user_input_transcribed")
    def on_user_transcribed(event):
        try:
            is_final = getattr(event, "is_final", True)
            text = getattr(event, "transcript", "")
            if is_final and text.strip():
                logger.info(f"[CANDIDATE]: {text}")
                orchestrator.append_transcript("candidate", text)
        except Exception as e:
            logger.warning(f"Error logging candidate turn: {e}")

    @session.on("conversation_item_added")
    def on_item_added(event):
        try:
            item = getattr(event, "item", None)
            if item:
                role = str(getattr(item, "role", "")).lower()
                content = getattr(item, "text_content", None) or getattr(
                    item, "content", None
                )
                if content and ("assistant" in role or "agent" in role):
                    text = str(content).strip()
                    if text:
                        logger.info(f"[INTERVIEWER]: {text}")
                        orchestrator.append_transcript("interviewer", text)
        except Exception as e:
            logger.warning(f"Error logging interviewer turn: {e}")

    # Hook Explicit & Question-Completion Interview Conclusion
    is_concluding = False
    conclude_lock = asyncio.Lock()

    async def handle_graceful_conclusion(reason="explicit"):
        nonlocal is_concluding
        async with conclude_lock:
            if is_concluding:
                return
            is_concluding = True

        logger.info(f"Conclusion initiated for {candidate_id} (reason: {reason}). Delivering closing remarks...")
        
        # 1. Notify client that conclusion has started so UI immediately enters concluding state
        try:
            start_packet = json.dumps({"type": "INTERVIEW_CONCLUDING", "reason": reason}).encode("utf-8")
            await ctx.room.local_participant.publish_data(
                start_packet,
                reliable=True,
                topic="interview_control",
            )
        except Exception as pe:
            logger.warning(f"Could not publish conclusion start: {pe}")

        try:
            # 2. Ask Gemini to speak the single warm concluding message
            if reason == "completed":
                close_prompt = (
                    f"All interview questions have now been completed! Warmly thank the candidate for their time and "
                    f"thoughtful responses throughout the interview for the {orchestrator.role_title} position. "
                    f"Let them know that the interview is now complete and their comprehensive evaluation report is being generated right now. "
                    f"Wish them a wonderful day. Keep it concise, friendly, professional, and natural (1 to 2 sentences). "
                    f"Do NOT ask any further questions."
                )
                user_prompt = "All interview questions are finished. Please deliver your warm closing remarks aloud now."
            else:
                close_prompt = (
                    f"The candidate has concluded the interview. Warmly thank them for their time and thoughtful responses today "
                    f"for the {orchestrator.role_title} role. "
                    f"Let them know that their evaluation report is now being finalized and wish them a great day. "
                    f"Keep it concise, friendly, and natural (1 to 2 sentences). Do NOT ask any further questions."
                )
                user_prompt = "The interview has been concluded. Please speak your warm concluding remarks aloud now."

            # Generate reply with active turn prompt and interruptions locked off
            handle = session.generate_reply(
                instructions=close_prompt,
                user_input=user_prompt,
                allow_interruptions=False,
            )

            # Wait for audio playback to fully deliver
            try:
                await asyncio.wait_for(handle, timeout=8.0)
            except Exception as he:
                logger.warning(f"Speech handle wait completed with: {he}")
                await asyncio.sleep(2.0)

            # 4. Notify client that conclusion audio is finished -> triggers instant UI redirection
            try:
                ack_packet = json.dumps({"type": "CONCLUSION_COMPLETED", "reason": reason}).encode("utf-8")
                await ctx.room.local_participant.publish_data(
                    ack_packet,
                    reliable=True,
                    topic="interview_control",
                )
            except Exception as pe:
                logger.warning(f"Could not publish conclusion ack: {pe}")

            # 5. Non-blocking evaluation dispatch & Immediate Room Disconnect
            # Evaluation runs in background; candidate is immediately disconnected and routed to report view
            asyncio.create_task(run_evaluation())
            await ctx.room.disconnect()
        except Exception as e:
            logger.error(f"Error during graceful conclusion: {e}")
            asyncio.create_task(run_evaluation())
            await ctx.room.disconnect()

    # Wire conclude callback into function context for question-completion trigger
    fnc_ctx.conclude_callback = handle_graceful_conclusion

    @ctx.room.on("data_received")
    def on_data_received(data_packet):
        try:
            raw_data = getattr(data_packet, "data", b"")
            text = raw_data.decode("utf-8")
            msg = json.loads(text)
            if msg.get("type") == "END_INTERVIEW":
                logger.info(f"Received END_INTERVIEW signal from candidate {candidate_id}")
                asyncio.create_task(handle_graceful_conclusion(reason="explicit"))
        except Exception as e:
            logger.warning(f"Error processing data packet: {e}")

    # Hook Disconnect and Session Close for Evaluation Trigger
    @ctx.room.on("disconnected")
    def on_room_disconnected():
        logger.info(
            f"Participant disconnected from room {ctx.room.name}. Triggering evaluation..."
        )
        asyncio.create_task(run_evaluation())

    @session.on("close")
    def on_session_close(event):
        logger.info(f"AgentSession closed. Triggering evaluation...")
        asyncio.create_task(run_evaluation())

    # Start session binding to room
    await session.start(
        room=ctx.room,
        agent=agent,
    )

    logger.info(
        f"Technical Interviewer Agent online! Question {orchestrator.current_idx + 1}: '{active_q.question_text if active_q else 'Done'}'"
    )

    # Allow WebRTC jitter buffer to stabilize before streaming audio
    await asyncio.sleep(0.6)

    # Greeting: Handle session resume vs fresh start (natural greeting without meta-talk)
    if resumed and active_q:
        logger.info(f"Delivering resume greeting for {candidate_id} on Question {orchestrator.current_idx + 1}")
        await session.generate_reply(
            instructions=(
                f"Warmly welcome the candidate back to the {orchestrator.role_title} interview after a brief interruption. "
                f"Briefly reassure them that their prior progress was saved, and pick right back up on Question {orchestrator.current_idx + 1}: "
                f"'{active_q.question_text}'."
            )
        )
    elif active_q:
        # Natural, direct opening without meta-talk about question counts, scripts, or phases
        logger.info(f"Delivering natural interview opening for {candidate_id}")
        await session.generate_reply(
            instructions=(
                f"Give a brief, natural greeting to the candidate for the {orchestrator.role_title} interview. "
                f"Introduce yourself concisely as their AI interviewer and immediately ask the first question: "
                f"'{active_q.question_text}'. "
                f"CRITICAL DIRECTIVE: Do NOT state that you have prepared 3 questions, do NOT mention any scripts, phases, or question numbers. "
                f"Simply greet warmly (e.g. 'Hello, welcome to your technical interview! Let's get started with our first question...') "
                f"and present the question."
            )
        )
    else:
        # Fallback opening
        await session.generate_reply(
            instructions=(
                f"Warmly welcome the candidate to the {orchestrator.role_title} interview and ask if they are ready to begin."
            )
        )


if __name__ == "__main__":
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
            num_idle_processes=1,
            initialize_process_timeout=60.0,
        )
    )
