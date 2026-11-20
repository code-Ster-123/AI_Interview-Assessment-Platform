import logging
from datetime import datetime, timezone
from typing import List, Optional
from schemas import QuestionItem, TranscriptTurn

logger = logging.getLogger("interview-orchestrator")


def get_default_question_bank() -> List[QuestionItem]:
    """Default question bank for a Senior Machine Learning Engineer."""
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
            max_probes=2,
            simpler_question="At a high level, how do you know when a machine learning model deployed in production starts degrading, and what is data drift?"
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
            max_probes=2,
            simpler_question="At a high level, why does generating text token-by-token with an LLM consume significant memory, or what is the purpose of caching during attention?"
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
            max_probes=2,
            simpler_question="If a backend service or API suddenly gets very slow under heavy user traffic, where would you check first to find and fix the bottleneck?"
        )
    ]


class InterviewOrchestrator:
    """Simple linear state tracker for 3-question technical interview session."""

    def __init__(
        self,
        candidate_id: str = "candidate-default",
        role_title: str = "Senior Machine Learning Engineer",
        locale: str = "en-US",
        questions: Optional[List[QuestionItem]] = None,
    ):
        self.candidate_id = candidate_id
        self.role_title = role_title
        self.locale = locale

        # Normalize questions list into QuestionItem instances
        normalized_q = []
        if questions:
            for q in questions:
                if isinstance(q, QuestionItem):
                    normalized_q.append(q)
                elif isinstance(q, dict):
                    normalized_q.append(QuestionItem.model_validate(q))

        self.questions: List[QuestionItem] = normalized_q if normalized_q else get_default_question_bank()
        self.current_idx: int = 0
        self.current_probe_count: int = 0
        self.transcript: List[TranscriptTurn] = []

    def get_active_question(self) -> Optional[QuestionItem]:
        """Returns the currently active interview question, or None if completed."""
        if 0 <= self.current_idx < len(self.questions):
            return self.questions[self.current_idx]
        return None

    def record_probe(self) -> bool:
        """Increments probe count for current question. Returns True if within limit."""
        active_q = self.get_active_question()
        if not active_q:
            return False
        self.current_probe_count += 1
        return self.current_probe_count <= active_q.max_probes

    def advance_question(self) -> Optional[QuestionItem]:
        """Advances to the next question in the 3-question sequence."""
        self.current_idx += 1
        self.current_probe_count = 0
        return self.get_active_question()

    def append_transcript(self, speaker: str, text: str) -> TranscriptTurn:
        """Records timestamped utterance into in-memory transcript list."""
        normalized_speaker = "candidate" if "cand" in speaker.lower() or "user" in speaker.lower() else "interviewer"
        turn = TranscriptTurn(
            speaker=normalized_speaker,
            text=text.strip(),
            timestamp=datetime.now(timezone.utc).isoformat()
        )
        self.transcript.append(turn)
        return turn

    def is_finished(self) -> bool:
        """True if all questions in the bank have been asked."""
        return self.current_idx >= len(self.questions)

    def get_progress_summary(self) -> str:
        """Returns readable progress summary, e.g. Question 1/3."""
        total = len(self.questions)
        current = min(self.current_idx + 1, total)
        return f"Question {current}/{total} (Probe {self.current_probe_count})"
