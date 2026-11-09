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
    ):
        super().__init__()
        self.orchestrator = orchestrator
        self.session = session_ref
        self.agent = agent_ref
        self.eval_callback = eval_callback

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
                f"Got it. Let's move on to the next area: {next_q.question_text}"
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
            # All questions completed
            wrap_instructions = get_wrap_up_instructions(self.orchestrator.role_title)
            if self.agent:
                self.agent.instructions = wrap_instructions
            if self.session and hasattr(self.session, "update_agent"):
                self.session.update_agent(self.agent)

            logger.info("All interview stages concluded. Initiating wrap-up.")
            if self.session:
                asyncio.create_task(
                    self.session.generate_reply(
                        instructions="Deliver the conclusion as specified in your wrap-up instructions, warmly thanking the candidate."
                    )
                )

            # Trigger background post-session evaluation
            if self.eval_callback:
                asyncio.create_task(self.eval_callback())

            return "All questions in the question bank have concluded. Interview completed."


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

    # Model and Voice configurations
    model_name = os.getenv("GEMINI_MODEL", "gemini-3.8-live")
    voice_name = os.getenv("GEMINI_VOICE", "Aoede")
    interview_locale = os.getenv("INTERVIEW_LOCALE", "en-US")
    role_title = os.getenv("ROLE_TITLE", "Senior Machine Learning Engineer")

    logger.info(
        f"Initializing Interviewer with {model_name} | Voice: {voice_name} | Locale: {interview_locale} | Role: {role_title}"
    )

    # Initialize Redis session store (WAL & Crash recovery)
    session_store = RedisSessionStore()

    # Initialize State Machine Orchestrator
    orchestrator = InterviewOrchestrator(
        candidate_id=candidate_id,
        role_title=role_title,
        locale=interview_locale,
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

    session = AgentSession(llm=realtime_model)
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

    # Greeting: Handle session resume vs fresh start
    if resumed and active_q:
        logger.info(f"Delivering resume greeting for {candidate_id} on Question {orchestrator.current_idx + 1}")
        await session.generate_reply(
            instructions=(
                f"Warmly welcome the candidate back to the {orchestrator.role_title} interview after a brief interruption. "
                f"Briefly reassure them that their prior progress was saved, and pick right back up on Question {orchestrator.current_idx + 1}: "
                f"'{active_q.question_text}'."
            )
        )
    else:
        # Standard initial opening
        await session.generate_reply(
            instructions=(
                f"Warmly welcome the candidate to the {orchestrator.role_title} interview. "
                f"Introduce yourself briefly as the AI Technical Interviewer, mention that you'll cover three areas "
                f"(production architecture, core LLM concepts, and system resilience), and then present the first question: "
                f"'{active_q.question_text if active_q else 'Ready to begin'}'."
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
