import logging
from schemas import QUESTION_CATEGORIES
from typing import List, Tuple, Dict, Optional
from resume_schemas import InterviewQuestion, CandidateProfile

logger = logging.getLogger("validation-service")

VALID_CATEGORIES = set(QUESTION_CATEGORIES)
VALID_DIFFICULTIES = {"Entry", "Mid-Level", "Senior", "Lead / Staff"}


def validate_single_question(q: InterviewQuestion, profile: CandidateProfile) -> Tuple[bool, Optional[str]]:
    """
    Validates a single interview question against grounding, relevance, clarity, and category rules.
    Returns (True, None) if valid, or (False, reason) if it fails validation.
    """
    # 1. Category correctness
    if q.category not in VALID_CATEGORIES:
        return False, f"Invalid category '{q.category}'. Must be one of {list(VALID_CATEGORIES)}."

    # 2. Clarity and Length
    q_clean = q.question.strip()
    if len(q_clean) < 30:
        return False, f"Question is too short ({len(q_clean)} chars) or lacks actionable detail."

    # 3. Completeness of rubric
    if not q.expected_concepts or len(q.expected_concepts) < 2:
        return False, "Expected concepts must include at least 2 key concepts."

    if not q.evaluation_criteria or len(q.evaluation_criteria) < 2:
        return False, "Evaluation criteria must specify at least 2 objective rubrics."

    if not q.follow_up_questions or len(q.follow_up_questions) == 0:
        return False, "At least 1 follow-up probe must be provided."

    # 4. Difficulty validation
    if q.difficulty not in VALID_DIFFICULTIES:
        return False, f"Difficulty '{q.difficulty}' not in {list(VALID_DIFFICULTIES)}."

    # 5. Evidence grounding & Relevance check
    all_skills_lower = {s.lower() for s in profile.skills}
    all_domains_lower = {d.lower() for d in profile.domains}
    all_project_names_lower = {p.name.lower() for p in profile.projects}
    all_tech_lower = set()
    for p in profile.projects:
        all_tech_lower.update(t.lower() for t in p.technologies)

    combined_corpus = " ".join([
        q.question.lower(),
        q.topic.lower(),
        (q.source_project or "").lower(),
        (q.source_evidence or "").lower(),
        " ".join(c.lower() for c in q.expected_concepts)
    ])

    if q.category == "Role-specific":
        # Role-specific question must connect to a listed skill, tool, or project
        has_skill_match = any(skill in combined_corpus for skill in all_skills_lower)
        has_tech_match = any(tech in combined_corpus for tech in all_tech_lower)
        has_project_match = any(proj in combined_corpus for proj in all_project_names_lower)
        has_evidence = bool(q.source_evidence and len(q.source_evidence.strip()) > 5)

        if not (has_skill_match or has_tech_match or has_project_match or has_evidence):
            return False, "Role-specific question lacks grounding in the candidate's listed skills, tools, or projects."

    elif q.category == "Behavioural":
        # Behavioural question must connect to a project or explicit responsibility
        has_project = bool(q.source_project and q.source_project.strip())
        has_evidence = bool(q.source_evidence and len(q.source_evidence.strip()) > 5)
        if not (has_project or has_evidence):
            return False, "Behavioural question must be grounded in an actual project or experience listed on the resume."

    elif q.category == "Situational":
        # Situational must present a realistic scenario aligned with domain or experience level
        if len(profile.domains) > 0:
            has_domain = any(domain in combined_corpus for domain in all_domains_lower)
            # Accept if the domain matches or the question is clearly framed as a workplace scenario
            scenario_terms = [
                "imagine", "suppose", "scenario", "situation", "what would you do", "how would you",
                "team", "client", "customer", "patient", "stakeholder", "deadline", "manager", "project",
            ]
            has_skill = any(skill in combined_corpus for skill in all_skills_lower)
            if not (has_domain or has_skill or any(term in combined_corpus for term in scenario_terms)):
                return False, "Situational question does not align with the candidate's domains of expertise."

    return True, None


def validate_question_set(
    questions: List[InterviewQuestion],
    profile: CandidateProfile,
) -> Tuple[bool, List[InterviewQuestion], List[Dict[str, str]]]:
    """
    Validates the complete set of questions.
    Checks:
    - Exactly 3 questions
    - Exactly 1 Situational, 1 Behavioural, 1 Role-specific
    - Distinctness / non-duplication
    - Individual question validity
    
    Returns:
        (is_all_valid, valid_questions_list, failed_questions_info)
    """
    failed: List[Dict[str, str]] = []
    valid: List[InterviewQuestion] = []

    # Check categories coverage
    category_counts = {c: 0 for c in QUESTION_CATEGORIES}
    for q in questions:
        if q.category in category_counts:
            category_counts[q.category] += 1

    # Check individual questions
    for q in questions:
        is_ok, reason = validate_single_question(q, profile)
        if is_ok:
            valid.append(q)
        else:
            logger.warning(f"Question failed validation [{q.category}]: {reason}")
            failed.append({
                "category": q.category,
                "question_id": q.question_id,
                "reason": reason,
            })

    # Check distinctness among valid questions
    for i in range(len(valid)):
        for j in range(i + 1, len(valid)):
            words_i = set(valid[i].question.lower().split())
            words_j = set(valid[j].question.lower().split())
            overlap = len(words_i & words_j) / max(len(words_i | words_j), 1)
            if overlap > 0.65:
                logger.warning(f"High overlap ({overlap:.2f}) between {valid[i].category} and {valid[j].category}")
                failed.append({
                    "category": valid[j].category,
                    "question_id": valid[j].question_id,
                    "reason": f"Too similar to {valid[i].category} question (lexical overlap: {overlap:.2f}).",
                })

    # Ensure all 3 required categories are satisfied
    missing_categories = [cat for cat, count in category_counts.items() if count == 0]
    for m in missing_categories:
        failed.append({
            "category": m,
            "question_id": f"MISSING_{m.upper()}",
            "reason": f"No question generated for required category '{m}'.",
        })

    is_all_valid = len(failed) == 0 and len(valid) == 3
    return is_all_valid, valid, failed
