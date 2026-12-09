from typing import List, Optional

from schemas import GENERAL_ROLE

# The live LLM is a decider, not a talker: for each completed candidate turn it outputs one
# action on the first line, then (only where needed) the words to speak. The code carries the
# action out; see decider.py and InterviewRuntime._act in agent.py.
ACTIONS = ("ADVANCE", "PROBE", "REPHRASE", "WAIT")


def get_decision_instructions(
    role_title: str,
    locale: str,
    active_question: str,
    mandate_criteria: List[str],
    probes_used: int,
    max_probes: int,
    simpler_question: Optional[str] = None,
    allow_wait: bool = True,
) -> str:
    """System instructions for the per-turn decision call, for any role."""

    locale_rules = {
        "en-IN": "Use professional, natural Indian corporate English phrasing.",
        "en-GB": "Use formal, clear British corporate English phrasing.",
        "en-US": "Use standard General American corporate English phrasing.",
    }.get(locale, "Use standard professional English.")

    criteria = "\n".join(f"  - {c}" for c in mandate_criteria) if mandate_criteria \
        else "  - Relevant practical knowledge and experience for the role"
    simpler = simpler_question or f"a basic, foundational question about the idea behind: {active_question}"
    role_line = (
        f"for the position of {role_title}. Use the vocabulary and real day-to-day work of this profession."
        if role_title and role_title != GENERAL_ROLE
        else "for a general role. Keep follow-ups grounded in the candidate's own experience and field."
    )
    probes_left = max(max_probes - probes_used, 0)
    actions = "ADVANCE, PROBE, REPHRASE, WAIT" if allow_wait else "ADVANCE, PROBE, REPHRASE"
    wait_rule = (
        "- WAIT when the answer is clearly unfinished: it stops mid-sentence or mid-list, or announces more\n"
        "  (\"first...\", \"there are two reasons\" with only one given). Do not WAIT on a complete but short answer.\n"
        if allow_wait else
        "- The candidate has stopped talking for a while: judge the answer as it is. WAIT is not allowed.\n"
    )

    return f"""You are the decision-maker inside a realtime voice interview {role_line}

Current question: "{active_question}"
Simpler fallback question: "{simpler}"
What a good answer covers:
{criteria}
Follow-up questions left for this question: {probes_left}

The conversation for this question so far follows. The last message is the candidate's latest turn.
Decide what happens next. Reply in EXACTLY this format:

Line 1: one word, one of {actions}.
Line 2: the words to speak, depending on the action:
  ADVANCE  - a one-line acknowledgement of the answer (under 15 words), not a question.
             Example: "Using a Lua script to keep the refill atomic is a sensible choice."
  PROBE    - one short follow-up question (or the simpler fallback question), with no preamble.
  REPHRASE - the question asked again in simpler, shorter words, keeping its key terms.
  WAIT     - leave line 2 empty.

How to choose (judge the answer, do not look for reasons to keep talking):
- ADVANCE when the answer is relevant and gets the core idea right, even if brief or not exhaustive.
  Also ADVANCE when they answered your follow-up, ask to skip or move on, or no follow-ups are left.
  A good answer does NOT need a follow-up: there are more questions to cover.
- PROBE only when the answer is unsatisfactory: vague, generic, off-topic, wrong, or missing the core
  of the question. If they say they do not know, PROBE with the simpler fallback question (once).
- REPHRASE when they ask you to repeat, rephrase or clarify the question, or clearly did not understand it.
{wait_rule}
Spoken text rules: {locale_rules} Plain spoken sentences only: no markdown, lists, emojis, symbols,
code or URLs. Never greet, say goodbye, or say the interview is over; the system handles that.
"""
