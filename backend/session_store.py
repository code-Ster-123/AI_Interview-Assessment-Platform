import os
import json
import logging
from typing import Optional, List, Dict, Any
from schemas import TranscriptTurn, QuestionItem

logger = logging.getLogger("session-store")

STORAGE_DIR = os.path.join(os.path.dirname(__file__), "custom_questions")
os.makedirs(STORAGE_DIR, exist_ok=True)


class SessionStore:
    """Lightweight, disk-backed session and custom questions store. Zero external dependencies."""

    def __init__(self, *args, **kwargs):
        self.is_available = True

    def save_turn(self, candidate_id: str, turn: TranscriptTurn, **kwargs):
        """In-memory transcript turns are maintained directly by the orchestrator."""
        pass

    def save_state(self, candidate_id: str, current_idx: int, probe_count: int, role_title: str, locale: str, status: str = "IN_PROGRESS", **kwargs):
        """No external state sync needed; orchestrator maintains linear progress."""
        pass

    def load_session(self, candidate_id: str) -> Optional[Dict[str, Any]]:
        """No Redis session needed; fresh sessions run smoothly in-memory."""
        return None

    def publish_eval_event(self, candidate_id: str, payload: dict):
        pass

    def save_custom_questions(
        self,
        identifier: str,
        questions: List[Any],
        role_title: Optional[str] = None,
        **kwargs
    ):
        """Saves generated resume questions directly to local disk JSON."""
        normalized_questions = []
        for q in questions:
            if isinstance(q, QuestionItem):
                normalized_questions.append(q.model_dump())
            elif isinstance(q, dict):
                q_id = q.get("id") or f"Q_{len(normalized_questions) + 1}"
                phase = q.get("phase") or "TECHNICAL"
                text = q.get("question") or q.get("question_text", "")
                criteria = q.get("mandate_criteria") or q.get("criteria", [])
                max_probes = len(q.get("follow_up_questions") or []) or q.get("max_probes", 2)
                normalized_questions.append({
                    "id": q_id,
                    "phase": phase,
                    "question_text": text,
                    "mandate_criteria": criteria,
                    "max_probes": max_probes,
                })

        payload = {
            "identifier": identifier,
            "role_title": role_title or "Senior Machine Learning Engineer",
            "questions": normalized_questions,
        }
        file_path = os.path.join(STORAGE_DIR, f"{identifier}.json")
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            logger.info(f"Saved {len(normalized_questions)} custom questions to disk: {file_path}")
        except Exception as e:
            logger.error(f"Failed to save custom questions to disk: {e}")

    def load_custom_questions(self, identifier: str) -> Optional[Dict[str, Any]]:
        """Loads custom interview questions directly from local disk JSON."""
        file_path = os.path.join(STORAGE_DIR, f"{identifier}.json")
        if not os.path.exists(file_path):
            return None

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            logger.warning(f"Failed to read custom questions from {file_path}: {e}")
            return None

        if not data or not data.get("questions"):
            return None

        question_items = []
        for item in data["questions"]:
            try:
                question_items.append(QuestionItem.model_validate(item))
            except Exception as e:
                logger.error(f"Error parsing QuestionItem: {e}")

        if not question_items:
            return None

        return {
            "role_title": data.get("role_title", "Senior Machine Learning Engineer"),
            "questions": question_items,
        }


# Backwards compatibility alias
RedisSessionStore = SessionStore
