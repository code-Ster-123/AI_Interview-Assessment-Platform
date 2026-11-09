import logging
from datetime import datetime, timezone
from typing import List, Optional, Any
from schemas import QuestionItem, TranscriptTurn

logger = logging.getLogger("interview-orchestrator")


def get_default_question_bank() -> List[QuestionItem]:
    """Default question bank for a Senior Machine Learning Engineer / Data Scientist."""
    return [
        QuestionItem(
            id="Q1_RESUME",
            phase="RESUME_VALIDATION",
            question_text="Could you walk me through an end-to-end machine learning system you deployed to production, specifically explaining how you handled data drift and model monitoring in your pipeline?",
            mandate_criteria=[
                "Describes an actual production ML system architecture (feature ingestion, serving, latency constraints)",
                "Explains drift detection techniques (e.g. KS test, PSI, embedding drift, or prediction distribution shifts)",
                "Articulates automated alerting, fallback heuristics, or retraining triggers"
            ],
            max_probes=2
        ),
        QuestionItem(
            id="Q2_CORE_TECH",
            phase="CORE_TECHNICAL",
            question_text="In large language model inference, how does Multi-Query Attention and KV cache optimization improve throughput and memory footprint compared to standard Multi-Head Attention?",
            mandate_criteria=[
                "Explains the quadratic/linear KV cache memory footprint during autoregressive token generation",
                "Clarifies how Multi-Query Attention (MQA) or Grouped-Query Attention (GQA) reduces memory bandwidth bottlenecks by sharing key/value heads",
                "Distinguishes compute-bound prefill phase versus memory-bandwidth-bound decode phase"
            ],
            max_probes=2
        ),
        QuestionItem(
            id="Q3_SITUATIONAL",
            phase="SITUATIONAL",
            question_text="Suppose your real-time ML recommendation service experiences sudden P99 latency spikes of 5 seconds during high-traffic surges. How would you systematically diagnose and mitigate this bottleneck?",
            mandate_criteria=[
                "Outlines a structured isolation methodology across network, feature store IO, batching, and GPU inference",
                "Provides concrete engineering mitigations (e.g. dynamic request batching, model quantization/TensorRT, caching, asynchronous fallbacks)",
                "Defines graceful degradation strategies to ensure strict SLA/SLO adherence"
            ],
            max_probes=2
        )
    ]


class InterviewOrchestrator:
    """State machine governing technical interview progress, probing limits, and transcripts."""

    def __init__(
        self,
        candidate_id: str = "candidate-default",
        role_title: str = "Senior Machine Learning Engineer",
        locale: str = "en-US",
        questions: Optional[List[QuestionItem]] = None,
        session_store: Optional[Any] = None,
    ):
        self.candidate_id = candidate_id
        self.role_title = role_title
        self.locale = locale
        self.questions: List[QuestionItem] = questions if questions is not None else get_default_question_bank()
        self.current_idx: int = 0
        self.current_probe_count: int = 0
        self.transcript: List[TranscriptTurn] = []
        self.session_store = session_store

    def restore_from_store(self) -> bool:
        """
        Attempts to restore state machine and transcripts from Redis session store.
        Returns True if an existing session was resumed, False otherwise.
        """
        if not self.session_store or not getattr(self.session_store, "is_available", False):
            return False

        saved = self.session_store.load_session(self.candidate_id)
        if saved and saved.get("transcript"):
            self.current_idx = min(saved.get("current_idx", 0), len(self.questions))
            self.current_probe_count = saved.get("probe_count", 0)
            self.transcript = saved.get("transcript", [])
            logger.info(
                f"🔄 Successfully resumed interview session for {self.candidate_id} from Redis! "
                f"Position: Question {self.current_idx + 1}, Probes: {self.current_probe_count}, "
                f"Prior turns: {len(self.transcript)}"
            )
            return True
        return False

    def _sync_state(self):
        """Helper to sync current state machine coordinates to Redis."""
        if self.session_store and getattr(self.session_store, "is_available", False):
            status = "COMPLETED" if self.is_finished() else "IN_PROGRESS"
            self.session_store.save_state(
                candidate_id=self.candidate_id,
                current_idx=self.current_idx,
                probe_count=self.current_probe_count,
                role_title=self.role_title,
                locale=self.locale,
                status=status,
            )

    def get_active_question(self) -> Optional[QuestionItem]:
        """Returns the currently active interview question, or None if completed."""
        if 0 <= self.current_idx < len(self.questions):
            return self.questions[self.current_idx]
        return None

    def record_probe(self) -> bool:
        """
        Increments the probe count for the current question.
        Returns True if within allowed probe limits, or False if max_probes reached.
        """
        active_q = self.get_active_question()
        if not active_q:
            return False

        self.current_probe_count += 1
        self._sync_state()
        return self.current_probe_count <= active_q.max_probes

    def advance_question(self) -> Optional[QuestionItem]:
        """
        Advances the state machine to the next question.
        Resets probe count for the new question.
        """
        self.current_idx += 1
        self.current_probe_count = 0
        self._sync_state()
        return self.get_active_question()

    def append_transcript(self, speaker: str, text: str) -> TranscriptTurn:
        """Records a timestamped utterance into the interview transcript and syncs to Redis WAL."""
        normalized_speaker = "candidate" if "cand" in speaker.lower() or "user" in speaker.lower() else "interviewer"
        turn = TranscriptTurn(
            speaker=normalized_speaker,
            text=text.strip(),
            timestamp=datetime.now(timezone.utc).isoformat()
        )
        self.transcript.append(turn)

        if self.session_store and getattr(self.session_store, "is_available", False):
            self.session_store.save_turn(self.candidate_id, turn)
            self._sync_state()

        return turn

    def is_finished(self) -> bool:
        """Returns True if all interview questions in the bank have been concluded."""
        return self.current_idx >= len(self.questions)

    def get_progress_summary(self) -> str:
        """Returns readable progress summary."""
        total = len(self.questions)
        current = min(self.current_idx + 1, total)
        return f"Question {current}/{total} (Probe {self.current_probe_count})"
