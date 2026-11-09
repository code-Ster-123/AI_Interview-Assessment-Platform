import os
import json
import logging
import asyncio
from typing import List, Dict, Any, Optional
from google import genai
from google.genai import types

from resume_schemas import (
    CandidateProfile,
    InterviewQuestion,
    ConsolidatedAssessmentResponse,
)
from validation_service import validate_question_set, validate_single_question

logger = logging.getLogger("resume-service")

# User configured model: gemini-3.1-flash-lite (with fallback option)
PRIMARY_MODEL = os.getenv("RESUME_MODEL", "gemini-3.1-flash-lite")
FALLBACK_MODEL = os.getenv("RESUME_FALLBACK_MODEL", "gemini-2.5-flash")


def get_genai_client() -> genai.Client:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set in environment or backend/.env")
    return genai.Client(api_key=api_key)


def _call_gemini_structured(client: genai.Client, prompt: str, schema_cls):
    """Executes a structured generation with automatic fallback if primary model is unavailable."""
    models_to_try = [PRIMARY_MODEL]
    if FALLBACK_MODEL not in models_to_try:
        models_to_try.append(FALLBACK_MODEL)

    last_error = None
    for model_name in models_to_try:
        try:
            logger.info(f"Generating structured response using model: {model_name}")
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=schema_cls,
                    temperature=0.2,
                ),
            )
            return schema_cls.model_validate_json(response.text)
        except Exception as e:
            logger.warning(f"Generation with {model_name} failed ({e}). Checking next model option...")
            last_error = e

    raise RuntimeError(f"All model attempts failed for structured generation: {last_error}")


def generate_consolidated_assessment(
    pages_data: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Consolidated single-turn pipeline:
    1. Parses resume text into structured CandidateProfile (Stages 2 & 3).
    2. Generates exactly 3 personalized questions (Situational, Behavioural, Technical) (Stage 4).
    3. Validates questions and regenerates failed ones on demand (Stage 5).
    """
    client = get_genai_client()

    # Format resume with clear page markers
    formatted_pages = []
    for page in pages_data:
        p_num = page.get("page_number", 1)
        p_text = page.get("text", "")
        formatted_pages.append(f"--- PAGE {p_num} ---\n{p_text}")
    full_resume_text = "\n\n".join(formatted_pages)

    prompt = f"""You are an elite technical hiring assessor and talent profiler.
Perform two tasks based STRICTLY on the extracted resume text below:

TASK 1: CANDIDATE PROFILING
- Extract a structured candidate profile into 'profile'.
- Ground every claim, technology, and project strictly in the text.
- Do NOT infer or hallucinate achievements, responsibilities, or years of experience.
- When referencing evidence, include the 1-indexed source_page and verbatim source_text quote.
- Use empty lists or null for missing information.

TASK 2: PERSONALIZED QUESTION GENERATION
Generate EXACTLY THREE personalized interview questions grounded directly in this candidate's profile:

1. SITUATIONAL (1 question):
   - Category: "Situational"
   - Must evaluate practical decision-making, trade-offs, and problem-solving in a realistic engineering scenario.
   - Grounded in candidate's domain of expertise or technology ecosystem.

2. BEHAVIOURAL (1 question):
   - Category: "Behavioural"
   - Must explore a GENUINE past project, ownership scenario, technical challenge, or collaboration experience stated in the resume.
   - Do NOT fabricate experiences. Link directly to source_project and source_evidence quote.

3. TECHNICAL (1 question):
   - Category: "Technical"
   - Must probe architectural depth, internal mechanics, or implementation trade-offs of a specific technology or system listed in the resume.
   - Must distinguish deep hands-on expertise from superficial familiarity.
   - Link directly to source_project and source_evidence quote.

EXTRACTED RESUME PAGES:
{full_resume_text}
"""

    logger.info("Executing consolidated profile & question generation...")
    parsed_result = _call_gemini_structured(client, prompt, ConsolidatedAssessmentResponse)

    profile = parsed_result.profile
    questions = parsed_result.questions

    # Stage 5: Validation & Targeted Regeneration
    logger.info("Validating generated question set...")
    is_valid, valid_questions, failed_info = validate_question_set(questions, profile)

    if not is_valid:
        logger.info(f"Targeted regeneration required for {len(failed_info)} question(s)...")
        # Regenerate only failed questions
        final_questions_map = {q.category: q for q in valid_questions}
        for item in failed_info:
            cat = item.get("category")
            if cat not in final_questions_map:
                reason = item.get("reason", "Failed validation criteria")
                try:
                    repaired_q = regenerate_single_question(cat, profile, full_resume_text, reason)
                    final_questions_map[cat] = repaired_q
                except Exception as re_err:
                    logger.error(f"Failed to regenerate {cat} question: {re_err}")

        # Ensure order: Situational, Behavioural, Technical
        ordered = []
        for c in ["Situational", "Behavioural", "Technical"]:
            if c in final_questions_map:
                ordered.append(final_questions_map[c])
            elif len(questions) > len(ordered):
                # Fallback to original if missing
                ordered.append(questions[len(ordered)])
        questions = ordered

    return {
        "profile": profile.model_dump(),
        "questions": [q.model_dump() for q in questions],
    }


def regenerate_single_question(
    category: str,
    profile: CandidateProfile,
    resume_context: str,
    failure_reason: str,
) -> InterviewQuestion:
    """Regenerates a single failed question targeted to its category and failure reason."""
    client = get_genai_client()

    category_instructions = {
        "Situational": (
            "Present a realistic engineering scenario in the candidate's domain testing "
            "practical decision-making, incident handling, or trade-offs."
        ),
        "Behavioural": (
            "Ask about an actual project or role on the resume, focusing on ownership, "
            "engineering challenges, or cross-functional collaboration. Ground strictly in source_evidence."
        ),
        "Technical": (
            "Probe implementation details, architectural trade-offs, and internals of a tool, "
            "framework, or project listed on the resume. Distinguish deep experience from surface familiarity."
        ),
    }

    instructions = category_instructions.get(category, "Ask a rigorous, grounded interview question.")

    prompt = f"""You are regenerating a single {category} interview question that previously failed validation.

FAILURE REASON: {failure_reason}

CATEGORY: {category}
CATEGORY OBJECTIVE:
{instructions}

CANDIDATE PROFILE SUMMARY:
Skills: {", ".join(profile.skills)}
Domains: {", ".join(profile.domains)}
Projects: {", ".join([p.name for p in profile.projects])}

SOURCE RESUME CONTEXT:
{resume_context[:3000]}

Generate exactly one valid {category} InterviewQuestion matching the schema.
Ensure source_project and source_evidence are populated where applicable.
"""

    logger.info(f"Regenerating single question for category: {category}...")
    repaired = _call_gemini_structured(client, prompt, InterviewQuestion)
    repaired.category = category  # Enforce category consistency
    return repaired
