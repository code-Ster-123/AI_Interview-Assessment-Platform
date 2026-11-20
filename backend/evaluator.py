import os
import json
import logging
import asyncio
from datetime import datetime, timezone
from typing import List, Dict, Any, Union
from google import genai
from google.genai import types

from schemas import FinalInterviewReport, QuestionItem, TranscriptTurn
from orchestrator import InterviewOrchestrator

logger = logging.getLogger("interview-evaluator")


def evaluate_interview_data(
    candidate_id: str,
    role_title: str,
    locale: str,
    transcript_turns: List[Union[TranscriptTurn, Dict[str, Any]]],
    questions_data: List[Union[QuestionItem, Dict[str, Any]]],
) -> FinalInterviewReport:
    """
    Synchronous core evaluation function using the same model as resume generation
    (default: gemini-3.1-flash-lite) with structured JSON output.
    Can be run directly or inside a Celery background worker task.
    """
    raw_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    api_key = raw_key.strip().strip('"').strip("'") if raw_key else None
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set in environment or backend/.env")

    client = genai.Client(api_key=api_key)

    eval_model = (os.getenv("EVALUATION_MODEL") or os.getenv("RESUME_MODEL", "gemini-3.1-flash-lite")).strip().strip('"').strip("'")
    fallback_model = (os.getenv("RESUME_FALLBACK_MODEL", "gemini-2.5-flash")).strip().strip('"').strip("'")

    # Normalize transcript turns
    formatted_turns = []
    for t in transcript_turns:
        if isinstance(t, dict):
            spk = t.get("speaker", "candidate").upper()
            txt = t.get("text", "")
            ts = t.get("timestamp", "")
            formatted_turns.append(f"[{ts}] {spk}: {txt}")
        elif isinstance(t, TranscriptTurn):
            formatted_turns.append(f"[{t.timestamp}] {t.speaker.upper()}: {t.text}")
        else:
            formatted_turns.append(str(t))
    transcript_text = "\n".join(formatted_turns)

    # Normalize question criteria
    questions_context = []
    for q in questions_data:
        if isinstance(q, dict):
            q_id = q.get("id", "Q")
            q_phase = q.get("phase", "GENERAL")
            q_text = q.get("question_text", "")
            criteria = q.get("mandate_criteria", [])
        else:
            q_id = q.id
            q_phase = q.phase
            q_text = q.question_text
            criteria = q.mandate_criteria

        criteria_str = "\n".join([f"    - {c}" for c in criteria])
        questions_context.append(
            f"Question ID: {q_id} ({q_phase})\n"
            f"Question: {q_text}\n"
            f"Mandate Criteria:\n{criteria_str}"
        )
    questions_text = "\n\n".join(questions_context)

    evaluation_prompt = f"""You are a principal engineer conducting an objective, rigorous post-interview evaluation for the role of {role_title}.

CANDIDATE ID: {candidate_id}
LOCALE: {locale}

EVALUATION RUBRIC & QUESTIONS:
{questions_text}

COMPLETE INTERVIEW TRANSCRIPT:
{transcript_text}

INSTRUCTIONS:
1. Objectively evaluate whether the candidate met each specific mandate criterion for each question.
2. For every criterion, provide an exact evidence quote or close paraphrase from the candidate's speech.
3. Assess technical depth (1-5), communication clarity (1-5), and assign an overall calibrated score (1-5).
4. Identify any red flags, non-answers, hallucinations, or evasions under red_flags_or_anomalies.
5. Provide a concise, hiring-manager-ready executive summary and recommendation (STRONG HIRE, HIRE, LEAN HIRE, NO HIRE).
"""

    logger.info(f"Starting post-interview evaluation with {eval_model} for candidate: {candidate_id}...")

    try:
        response = client.models.generate_content(
            model=eval_model,
            contents=evaluation_prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=FinalInterviewReport,
                temperature=0.2,
            ),
        )
        report_data = FinalInterviewReport.model_validate_json(response.text)
    except Exception as e:
        logger.error(f"Structured evaluation error with {eval_model}: {e}. Retrying with fallback model {fallback_model}...")
        response = client.models.generate_content(
            model=fallback_model,
            contents=f"{evaluation_prompt}\n\nRespond with valid JSON matching the FinalInterviewReport schema.",
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        report_data = FinalInterviewReport.model_validate_json(response.text)

    # Save report to backend/evaluations/
    eval_dir = os.path.join(os.path.dirname(__file__), "evaluations")
    os.makedirs(eval_dir, exist_ok=True)

    timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"{candidate_id}_{timestamp_str}.json"
    filepath = os.path.join(eval_dir, filename)

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(report_data.model_dump(), f, indent=2)

    logger.info(f"============================================================")
    logger.info(f"✅ INTERVIEW EVALUATION COMPLETED FOR {candidate_id}")
    logger.info(f"Recommendation: {report_data.recommendation} | Overall Score: {report_data.overall_score}/5")
    logger.info(f"Report saved to: {filepath}")
    logger.info(f"============================================================")

    return report_data


async def generate_evaluation_report(orchestrator: InterviewOrchestrator) -> FinalInterviewReport:
    """
    Async wrapper for direct in-process evaluation execution.
    Runs evaluate_interview_data inside an asyncio thread pool.
    """
    return await asyncio.to_thread(
        evaluate_interview_data,
        candidate_id=orchestrator.candidate_id,
        role_title=orchestrator.role_title,
        locale=orchestrator.locale,
        transcript_turns=orchestrator.transcript,
        questions_data=orchestrator.questions,
    )
