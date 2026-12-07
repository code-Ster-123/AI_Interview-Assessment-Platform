from pydantic import BaseModel, Field
from typing import List, Optional


class Evidence(BaseModel):
    claim: str = Field(description="The specific claim, skill, or achievement from the resume")
    source_page: int = Field(description="The 1-indexed PDF page number where this claim was found")
    source_text: str = Field(description="Verbatim text quote from the resume supporting this claim")
    confidence: float = Field(description="Calibrated confidence score between 0.0 and 1.0", ge=0.0, le=1.0)


class Project(BaseModel):
    name: str = Field(description="Name or title of the project")
    description: str = Field(description="Concise factual description of the project")
    technologies: List[str] = Field(default_factory=list, description="Tools, technologies, methods, or equipment used")
    responsibilities: List[str] = Field(default_factory=list, description="Candidate's explicit responsibilities")
    measurable_outcomes: List[str] = Field(default_factory=list, description="Measurable results: metrics, scale, revenue, quality, or other outcomes")
    evidence: List[Evidence] = Field(default_factory=list, description="Evidence references supporting project claims")


class CandidateProfile(BaseModel):
    skills: List[str] = Field(default_factory=list, description="Explicit skills, tools, methods, and certifications")
    experience_years: Optional[float] = Field(default=None, description="Estimated total years of professional experience, or null if unspecified")
    domains: List[str] = Field(default_factory=list, description="Domains of expertise (e.g. Distributed Systems, Clinical Nursing, B2B Sales, Brand Design, Corporate Finance)")
    projects: List[Project] = Field(default_factory=list, description="Projects and employment roles detailed on the resume")
    education: List[str] = Field(default_factory=list, description="Degrees, institutions, and relevant certifications")


class InterviewQuestion(BaseModel):
    question_id: str = Field(description="Unique identifier e.g. Q_SITUATIONAL_1, Q_BEHAVIOURAL_1, Q_ROLE_SPECIFIC_1")
    question: str = Field(description="The exact interview question text to pose to the candidate")
    category: str = Field(description="Must be exactly 'Situational', 'Behavioural', or 'Role-specific'")
    difficulty: str = Field(description="Calibrated difficulty: 'Entry', 'Mid-Level', 'Senior', or 'Lead / Staff'")
    topic: str = Field(description="Specific skill, topic, or scenario focus")
    expected_concepts: List[str] = Field(description="Key concepts, trade-offs, or methodologies a strong answer should demonstrate")
    source_project: Optional[str] = Field(default=None, description="Name of the referenced project or experience from the resume")
    source_evidence: Optional[str] = Field(default=None, description="Direct quote or fact from the resume that grounds this question")
    evaluation_criteria: List[str] = Field(description="Objective rubrics detailing what a good answer should demonstrate")
    follow_up_questions: List[str] = Field(description="1-2 targeted follow-up probes to test depth without being excessive")
    estimated_duration_seconds: int = Field(default=300, description="Estimated recommended duration for candidate's response in seconds")


class ConsolidatedAssessmentResponse(BaseModel):
    target_role: str = Field(description="The role being interviewed for: the recruiter-provided role if given, otherwise the single most likely role inferred from the resume (e.g. 'Registered Nurse', 'Account Executive', 'Backend Engineer')")
    profile: CandidateProfile = Field(description="Structured candidate profile parsed from the resume")
    questions: List[InterviewQuestion] = Field(description="Exactly three interview questions: 1 Situational, 1 Behavioural, and 1 Role-specific")
