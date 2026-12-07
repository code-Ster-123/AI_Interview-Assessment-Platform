import os
import logging
from typing import List, Dict, Any
from google import genai
from google.genai import types

from resume_schemas import (
    CandidateProfile,
    InterviewQuestion,
    ConsolidatedAssessmentResponse,
)
from validation_service import validate_question_set
from schemas import QUESTION_CATEGORIES, normalize_category

logger = logging.getLogger("resume-service")

# User configured model: gemini-3.1-flash-lite (retried once on failure)
PRIMARY_MODEL = os.getenv("RESUME_MODEL", "gemini-3.1-flash-lite")


def get_genai_client() -> genai.Client:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set in environment or backend/.env")
    return genai.Client(api_key=api_key)


def _call_gemini_structured(client: genai.Client, prompt: str, schema_cls):
    """Executes a structured generation, retrying the configured model once on failure."""
    model_name = PRIMARY_MODEL
    last_error = None
    for attempt in (1, 2):
        try:
            logger.info(f"Generating structured response using model: {model_name} (attempt {attempt})")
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
            logger.warning(f"Generation with {model_name} failed ({e}).")
            last_error = e

    raise RuntimeError(f"All model attempts failed for structured generation: {last_error}")


def generate_consolidated_assessment(
    pages_data: List[Dict[str, Any]],
    role_title: str = "",
) -> Dict[str, Any]:
    """
    Consolidated single-turn pipeline:
    1. Parses resume text into structured CandidateProfile (Stages 2 & 3).
    2. Generates exactly 3 personalized questions (Situational, Behavioural, Role-specific) (Stage 4).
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

    role_line = (
        f"The candidate is being interviewed for this role: {role_title}. Use exactly this as target_role."
        if role_title
        else "No role was specified. Infer the single most likely role this candidate is applying for from the resume and return it as target_role."
    )

    prompt = f"""You are an experienced hiring assessor who interviews candidates for any profession,
from engineering and healthcare to sales, design, operations, finance, and the trades.
Adapt every question to the norms, vocabulary, and real work of the target role.

TARGET ROLE:
{role_line}

Perform two tasks based STRICTLY on the extracted resume text below:

TASK 1: CANDIDATE PROFILING
- Extract a structured candidate profile into 'profile'.
- Ground every claim, skill, and project or job strictly in the text.
- Do NOT infer or hallucinate achievements, responsibilities, or years of experience.
- When referencing evidence, include the 1-indexed source_page and verbatim source_text quote.
- Use empty lists or null for missing information.

TASK 2: PERSONALIZED QUESTION GENERATION
Generate EXACTLY THREE personalized interview questions grounded directly in this candidate's profile:

1. SITUATIONAL (1 question):
   - Category: "Situational"
   - Must evaluate practical judgement, prioritisation, and problem-solving in a realistic scenario someone in the target role would face.
   - Grounded in the candidate's domain of expertise and the day-to-day reality of the target role.

2. BEHAVIOURAL (1 question):
   - Category: "Behavioural"
   - Must explore a GENUINE past project, job, responsibility, challenge, or collaboration experience stated in the resume.
   - Do NOT fabricate experiences. Link directly to source_project and source_evidence quote.

3. ROLE-SPECIFIC (1 question):
   - Category: "Role-specific"
   - Must probe hands-on depth in a specific skill, method, tool, or body of knowledge that is central to the target role and listed in the resume
     (e.g. system design for an engineer, patient assessment for a nurse, deal qualification for a salesperson, design critique for a designer).
   - Must distinguish deep hands-on expertise from superficial familiarity.
   - Link directly to source_project and source_evidence quote.

EXTRACTED RESUME PAGES:
{full_resume_text}
"""

    logger.info("Executing consolidated profile & question generation...")
    parsed_result = _call_gemini_structured(client, prompt, ConsolidatedAssessmentResponse)

    profile = parsed_result.profile
    questions = parsed_result.questions
    target_role = (role_title or parsed_result.target_role or "").strip()
    for q in questions:
        q.category = normalize_category(q.category)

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
                    repaired_q = regenerate_single_question(cat, profile, full_resume_text, reason, target_role)
                    final_questions_map[cat] = repaired_q
                except Exception as re_err:
                    logger.error(f"Failed to regenerate {cat} question: {re_err}")

        # Ensure order: Situational, Behavioural, Role-specific
        ordered = []
        for c in QUESTION_CATEGORIES:
            if c in final_questions_map:
                ordered.append(final_questions_map[c])
            elif len(questions) > len(ordered):
                # Fallback to original if missing
                ordered.append(questions[len(ordered)])
        questions = ordered

    return {
        "target_role": target_role,
        "profile": profile.model_dump(),
        "questions": [q.model_dump() for q in questions],
    }


def regenerate_single_question(
    category: str,
    profile: CandidateProfile,
    resume_context: str,
    failure_reason: str,
    target_role: str = "",
) -> InterviewQuestion:
    """Regenerates a single failed question targeted to its category and failure reason."""
    client = get_genai_client()

    category_instructions = {
        "Situational": (
            "Present a realistic scenario someone in the target role would face, testing "
            "practical judgement, prioritisation, and trade-offs."
        ),
        "Behavioural": (
            "Ask about an actual project, job, or responsibility on the resume, focusing on ownership, "
            "challenges, or collaboration. Ground strictly in source_evidence."
        ),
        "Role-specific": (
            "Probe hands-on depth in a skill, method, tool, or body of knowledge central to the target role "
            "and listed on the resume. Distinguish deep experience from surface familiarity."
        ),
    }

    instructions = category_instructions.get(category, "Ask a rigorous, grounded interview question.")

    prompt = f"""You are regenerating a single {category} interview question that previously failed validation.

FAILURE REASON: {failure_reason}

TARGET ROLE: {target_role or "infer from the resume"}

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
