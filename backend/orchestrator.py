import logging
from datetime import datetime, timezone
from typing import List, Optional
from schemas import GENERAL_ROLE, QuestionItem, TranscriptTurn

logger = logging.getLogger("interview-orchestrator")


def get_default_question_bank(role_title: str = GENERAL_ROLE) -> List[QuestionItem]:
    """General question bank used when no resume was uploaded. Works for any role:
    the role-specific question is phrased around whatever role is being hired for."""
    role = role_title if role_title and role_title != GENERAL_ROLE else None
    in_role = f"as a {role}" if role else "in your field"
    return [
        QuestionItem(
            id="Q1_SITUATIONAL",
            phase="SITUATIONAL",
            question_text=(
                f"Imagine that in your first month {in_role}, an important deadline is at risk because "
                "two people you depend on want conflicting things from you. How would you handle it?"
            ),
            mandate_criteria=[
                "Clarifies the goal and what is actually at stake before acting",
                "Communicates directly with the people involved and sets expectations",
                "Proposes a concrete plan, including what they would trade off and why",
            ],
            max_probes=2,
            simpler_question="When two people ask you for different things at the same time, how do you decide what to do first?",
        ),
        QuestionItem(
            id="Q2_BEHAVIOURAL",
            phase="BEHAVIOURAL",
            question_text=(
                "Tell me about a piece of work you are most proud of. What was your part in it, "
                "what made it difficult, and how did it turn out?"
            ),
            mandate_criteria=[
                "Describes a specific, real situation rather than a general habit",
                "Separates their own contribution from the team's",
                "Explains the outcome and what they learned or would do differently",
            ],
            max_probes=2,
            simpler_question="Can you tell me about any task or project you finished recently and how it went?",
        ),
        QuestionItem(
            id="Q3_ROLE_SPECIFIC",
            phase="ROLE_SPECIFIC",
            question_text=(
                f"What do you see as the most important skill for doing well {in_role}, and can you walk me "
                "through a real time you used it to solve a problem?"
            ),
            mandate_criteria=[
                "Names a skill that is genuinely central to the role and explains why",
                "Gives a concrete example showing hands-on depth, not surface familiarity",
                "Explains their reasoning and the choices they made along the way",
            ],
            max_probes=2,
            simpler_question="What is one thing you are good at in your work, and how do you use it day to day?",
        ),
    ]


class InterviewOrchestrator:
    """Simple linear state tracker for a 3-question interview session."""

    def __init__(
        self,
        candidate_id: str = "candidate-default",
        role_title: str = GENERAL_ROLE,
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

        self.questions: List[QuestionItem] = normalized_q if normalized_q else get_default_question_bank(role_title)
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
