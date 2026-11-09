import os
import logging
from typing import List, Dict, Any, Optional
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("celery-tasks")

try:
    from celery import Celery
    CELERY_AVAILABLE = True
except ImportError:
    Celery = None
    CELERY_AVAILABLE = False

from evaluator import evaluate_interview_data
from session_store import RedisSessionStore

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", REDIS_URL)
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/1")

celery_app: Optional["Celery"] = None

if CELERY_AVAILABLE:
    try:
        celery_app = Celery(
            "interview_tasks",
            broker=CELERY_BROKER_URL,
            backend=CELERY_RESULT_BACKEND,
        )
        celery_app.conf.update(
            task_serializer="json",
            result_serializer="json",
            accept_content=["json"],
            timezone="UTC",
            enable_utc=True,
            task_track_started=True,
            task_time_limit=180,  # 3 minutes maximum per evaluation
        )
        logger.info(f"Celery app initialized with broker: {CELERY_BROKER_URL}")
    except Exception as e:
        logger.warning(f"Failed to initialize Celery app: {e}")
        celery_app = None
else:
    logger.info("Celery package not installed. Async queueing disabled (will use direct fallback).")


if celery_app:
    @celery_app.task(
        bind=True,
        name="tasks.evaluate_interview_task",
        autoretry_for=(Exception,),
        retry_backoff=True,
        retry_kwargs={"max_retries": 5},
    )
    def evaluate_interview_task(
        self,
        candidate_id: str,
        role_title: str,
        locale: str,
        transcript_turns: List[Dict[str, Any]],
        questions_data: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Celery background worker task for running Gemini 2.5 Flash post-interview evaluation.
        Features automatic exponential retry on API rate limits or transient errors.
        Publishes a real-time completion event to Redis Pub/Sub upon finish.
        """
        logger.info(f"[Celery Task {self.request.id}] Starting evaluation for {candidate_id}...")
        try:
            report = evaluate_interview_data(
                candidate_id=candidate_id,
                role_title=role_title,
                locale=locale,
                transcript_turns=transcript_turns,
                questions_data=questions_data,
            )

            # Publish completion event to Redis Pub/Sub for SSE / WebSocket listeners
            store = RedisSessionStore()
            if store.is_available:
                store.publish_eval_event(
                    candidate_id=candidate_id,
                    payload={
                        "status": "COMPLETED",
                        "overall_score": report.overall_score,
                        "recommendation": report.recommendation,
                        "task_id": self.request.id,
                    },
                )

            return report.model_dump()
        except Exception as exc:
            logger.error(f"[Celery Task {self.request.id}] Evaluation attempt failed: {exc}")
            raise self.retry(exc=exc)


def dispatch_evaluation_task(
    candidate_id: str,
    role_title: str,
    locale: str,
    transcript_turns: List[Any],
    questions_data: List[Any],
) -> Optional[str]:
    """
    Dispatches the interview evaluation to Celery if available.
    Returns the task_id if successfully queued, or None if Celery is not available.
    """
    if not CELERY_AVAILABLE or not celery_app:
        return None

    try:
        # Serialize turns and questions into JSON-safe dictionaries
        serializable_turns = [
            t.model_dump() if hasattr(t, "model_dump") else t
            for t in transcript_turns
        ]
        serializable_questions = [
            q.model_dump() if hasattr(q, "model_dump") else q
            for q in questions_data
        ]

        task = evaluate_interview_task.delay(
            candidate_id=candidate_id,
            role_title=role_title,
            locale=locale,
            transcript_turns=serializable_turns,
            questions_data=serializable_questions,
        )
        logger.info(f"✅ Dispatched evaluation for {candidate_id} to Celery queue (Task ID: {task.id})")
        return task.id
    except Exception as e:
        logger.warning(f"Could not dispatch evaluation task to Celery ({e}). Falling back to in-process execution.")
        return None
