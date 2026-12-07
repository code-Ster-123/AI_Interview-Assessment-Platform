from enum import Enum
from typing import List, Literal, Optional
from pydantic import BaseModel, Field

class LocaleEnum(str, Enum):
    EN_IN = "en-IN"
    EN_GB = "en-GB"
    EN_US = "en-US"

class PhaseEnum(str, Enum):
    SITUATIONAL = "SITUATIONAL"
    BEHAVIOURAL = "BEHAVIOURAL"
    ROLE_SPECIFIC = "ROLE_SPECIFIC"


# Used when neither the recruiter, the resume, nor ROLE_TITLE names a role.
GENERAL_ROLE = "General"

# Question categories produced by the resume generator. "Technical" is the
# pre-role-agnostic name for "Role-specific" and is still accepted on load.
QUESTION_CATEGORIES = ("Situational", "Behavioural", "Role-specific")
CATEGORY_ALIASES = {"technical": "Role-specific"}


def normalize_category(category: str) -> str:
    c = (category or "").strip()
    return CATEGORY_ALIASES.get(c.lower(), c)


def category_to_phase(category: str) -> str:
    return normalize_category(category).upper().replace("-", "_")

class QuestionItem(BaseModel):
    id: str = Field(..., description="Unique question identifier")
    phase: str = Field(
        ..., description="Interview phase category: SITUATIONAL, BEHAVIOURAL, or ROLE_SPECIFIC"
    )
    question_text: str = Field(..., description="The main question posed to candidate")
    mandate_criteria: List[str] = Field(
        ..., description="Key points a strong answer must address"
    )
    max_probes: int = Field(
        default=2, description="Maximum number of follow-up probes allowed"
    )
    simpler_question: Optional[str] = Field(
        default=None, description="A simplified/foundational alternative if candidate does not know the main concept"
    )

class TranscriptTurn(BaseModel):
    speaker: Literal["candidate", "interviewer"] = Field(
        ..., description="Speaker role: candidate or interviewer"
    )
    text: str = Field(..., description="Spoken utterance text")
    timestamp: str = Field(..., description="ISO 8601 formatted timestamp")

class CriterionAssessment(BaseModel):
    criterion: str = Field(..., description="The specific mandate criterion evaluated")
    met: bool = Field(..., description="Whether the candidate met this criterion")
    evidence_quote: str = Field(
        ..., description="Direct quote or specific paraphrase from candidate as evidence"
    )

class QuestionBreakdown(BaseModel):
    question_id: str = Field(..., description="Question identifier evaluated")
    score: int = Field(..., ge=1, le=5, description="Score on 1-5 scale")
    criteria_met: List[CriterionAssessment] = Field(
        default_factory=list, description="Assessment per mandate criterion"
    )
    summary_critique: str = Field(
        ..., description="Qualitative critique of candidate's answer"
    )

class FinalInterviewReport(BaseModel):
    candidate_id: str = Field(..., description="Unique candidate identifier")
    role_title: str = Field(..., description="Job role being interviewed for")
    overall_score: int = Field(
        ..., ge=1, le=5, description="Overall calibrated score from 1 to 5"
    )
    recommendation: Literal["STRONG HIRE", "HIRE", "LEAN HIRE", "NO HIRE"] = Field(
        ..., description="Final hiring recommendation"
    )
    technical_depth_score: int = Field(
        ..., ge=1, le=5, description="Depth of role-specific knowledge and skill from 1 to 5"
    )
    communication_score: int = Field(
        ..., ge=1, le=5, description="Assessment of clarity and conciseness from 1 to 5"
    )
    question_breakdowns: List[QuestionBreakdown] = Field(
        default_factory=list, description="Individual question assessments"
    )
    red_flags_or_anomalies: List[str] = Field(
        default_factory=list, description="Hallucinations, evasions, or severe gaps identified"
    )
    executive_summary: str = Field(
        ..., description="High-level synthesis for hiring manager"
    )
