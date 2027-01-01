"""Which turns code decides when the tool loop is the one engine (``ONE_ENGINE_ENABLED``).

The loop used to be asked for what a list allowed: twelve lanes, and a rule for every kind of
question found to be misread after that. Each rule was written after a wrong answer, and the next
misreading had none. "Are we safe from a lightning strike?" was told that nothing had been filed,
"what about the basement?" what cannot be automated, and "why is that only for new arrivals?" went
to a lane that looked for a cause (held-back set 4, 31 December 2026).

Here the list is turned round. Code decides what must not rest on a model's reading:

* something is to be DONE: an order to a system, a report to file, an alert to keep, a preference;
* something is to be MADE that no lookup makes: a plan of a floor, a file, a forecast;
* it is REFUSED by a rule: privacy, access, a source that is switched off;
* it cannot be read without a word from the person: "this room", with no room named.

Every other turn is a question, whatever lane it was read as, and the loop answers it. The lane is
still there when the loop gives no answer.

This module is asked only about a turn that ``first_attempt.wanted`` would not give the loop, so
with the setting on nothing the loop answered before goes anywhere else. Nothing here names a
building, a place in one, or a source of data.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, Optional

from shared.utils import get_logger

logger = get_logger(__name__)

#: How a turn was settled before any lane was named (``route_decision``).
_SETTLED_BY = (
    "referent_not_found",
    "report_location_reply",
    "deliberate_pending_resume",
    "locked_capability",
)

#: Asked, and not told: the last mark is a question's, or the first word asks.
_ASKS_RE = re.compile(
    r"\?\s*$|^\W*(?:(?:and|or|but|so|also|ok(?:ay)?|then)\W+)*(?:what|which|who|whose|whom|where|"
    r"when|why|how|is|are|was|were|do|does|did|has|have|had|can|could|will|would|should)\b",
    re.IGNORECASE,
)

#: An alert of the person's own, as against what the building raises.
_AN_ALERT_OF_MINE_RE = re.compile(
    r"\b(?:alert|notify|tell|warn|remind|let|ping|e-?mail|text|message|call|inform)\s+(?:me|us)\b|"
    r"\b(?:my|our)\s+(?:\w+\s+)?(?:alerts?|alarms?|notifications?|reminders?)\b|"
    r"\b(?:alerts?|alarms?|notifications?)\s+(?:do|have|did)\s+(?:i|we)\b|"
    r"^\W*(?:please\s+)?(?:set|create|add|make|stop|delete|remove|cancel|change|turn\s+off|watch)\b",
    re.IGNORECASE,
)

#: Somebody in particular. "Which rooms do people use the most?" is of nobody in particular.
_OF_SOMEBODY_RE = re.compile(
    r"\b(?:who|whom|whose|person|persons|someone|somebody|anyone|anybody|individuals?|employees?|"
    r"colleagues?|visitors?|names?|named|faces?|badges?|identif\w+|recogni[sz]e\w*|track\w*|"
    r"footage|he|she|him|her|his|hers|me|my|i)\b",
    re.IGNORECASE,
)

#: Whether there is a report, or what one says, orders none to be made.
_ASKS_OF_A_REPORT_RE = re.compile(
    r"^\W*(?:is|are|was|were|does|did|has|have|who|when|where|why|how|which)\b", re.IGNORECASE
)

#: A plan is wanted, or the place of one room on it.
_A_PLAN_RE = re.compile(
    r"\b(?:floor\s*plans?|plans?|maps?|layouts?|blueprints?|drawings?)\b|"
    r"\b(?:where(?:['\u2019]s|\s+(?:is|are))|show|display|draw|locate|find)\b.{0,40}\d",
    re.IGNORECASE,
)

#: Lanes that compile an answer of their own and have not been compared with the loop yet.
_NOT_COMPARED_YET = frozenset({"readiness_check", "fact_conflict", "comfort_history"})


def enabled() -> bool:
    """Whether every question is the loop's (``ONE_ENGINE_ENABLED``, with AGENT_FIRST_ENABLED)."""
    try:
        from shared.config import settings

        return bool(
            getattr(settings, "ONE_ENGINE_ENABLED", False)
            and getattr(settings, "AGENT_FIRST_ENABLED", False)
        )
    except Exception:  # pragma: no cover - a module loaded without the settings keeps it off
        return False


def _an_order(question: str, bus: Dict[str, Any]) -> str:
    from orchestrator.services.semantic_router import SemanticRouter

    from . import first_attempt

    ordered = (
        first_attempt._ORDERS_RE.match(question)
        or first_attempt._WANTS_DONE_RE.search(question)
        or SemanticRouter.is_control_command(question)
    )
    return "" if _ASKS_RE.search(question) and not ordered else "something is to be done"


def _a_report(question: str, bus: Dict[str, Any]) -> str:
    from orchestrator.services.report_intake_service import ReportIntakeService
    from orchestrator.services.report_statement import states_a_fault_or_hazard

    from . import first_attempt

    if ReportIntakeService().classify_action(question) != "create":
        return "it is about a report already filed"
    tells = (
        not _ASKS_RE.search(question)
        or states_a_fault_or_hazard(question)
        or first_attempt._WANTS_DONE_RE.search(question)
        or first_attempt._for_somebody_to_do(question)
    )
    return "something is reported" if tells else ""


def _an_alert(question: str, bus: Dict[str, Any]) -> str:
    return "an alert of the person's own" if _AN_ALERT_OF_MINE_RE.search(question) else ""


def _about_somebody(question: str, bus: Dict[str, Any]) -> str:
    from orchestrator.services.privacy.inference_classes import classify_inference

    of_somebody = classify_inference(question) or _OF_SOMEBODY_RE.search(question)
    return "it is about somebody in particular" if of_somebody else ""


def _which_place(question: str, bus: Dict[str, Any]) -> str:
    """A question back stands when the person's own words leave the place open, or say nothing."""
    from orchestrator.services.referent_resolver import detect_space_deixis

    from . import first_attempt

    if not _ASKS_RE.search(question):
        return "it says too little to be looked up"
    if detect_space_deixis(question):
        return "the place it is about was not named"
    if "ambiguous_follow_up" in (bus.get("parse_rules_applied") or []):
        return "it could be about several places"
    if not bus.get(first_attempt.EARLIER_KEY) and first_attempt.points_at_nothing(question):
        return "nothing was said before for it to point at"
    return ""


def _a_document(question: str, bus: Dict[str, Any]) -> str:
    from . import first_attempt

    if _ASKS_OF_A_REPORT_RE.match(question):
        return ""
    return "a document is to be made" if first_attempt._makes_something(question) else ""


def _a_plan(question: str, bus: Dict[str, Any]) -> str:
    from orchestrator.services.floor_plan_service import floor_plan_service

    wanted = _A_PLAN_RE.search(question) or floor_plan_service.is_floor_plan_query(question)
    return "a plan of the building is wanted" if wanted else ""


def _ahead(question: str, bus: Dict[str, Any]) -> str:
    from . import first_attempt

    return "a forecast is wanted" if first_attempt._LOOKS_AHEAD_RE.search(question) else ""


def _about_the_assistant(question: str, bus: Dict[str, Any]) -> str:
    """ "Who are you?" is; "who gives people directions, can you?" asks for something here."""
    from orchestrator.services.self_description import is_self_question

    itself = is_self_question(question) or not _ASKS_RE.search(question)
    return "it is about the assistant itself" if itself else ""


def _not_of_this_building(question: str, bus: Dict[str, Any]) -> str:
    """A general question goes to the lane of general knowledge, as ``first_attempt`` decided."""
    return "it is not about this building"


def _always(why: str) -> Callable[[str, Dict[str, Any]], str]:
    return lambda question, bus: why


#: The lanes that may be code's, each with the test that says why. A lane that is not here only
#: answers questions, and its questions are the loop's.
_CODE_DECIDES: Dict[str, Callable[[str, Dict[str, Any]], str]] = {
    "control": _an_order,
    "maintenance": _a_report,
    "complaint": _a_report,
    "feedback": _a_report,
    "safety_report": _a_report,
    "suggestion": _a_report,
    "alert": _an_alert,
    "privacy_refusal": _about_somebody,
    "clarification": _which_place,
    "report": _a_document,
    "planner": _a_document,
    "floor_plan": _a_plan,
    "trend": _ahead,
    "self_description": _about_the_assistant,
    "general": _not_of_this_building,
    "general_knowledge": _not_of_this_building,
    "general_guidance": _not_of_this_building,
    "scope_boundary": _not_of_this_building,
    "greeting": _always("nothing is asked"),
    "preference_management": _always("something is to be kept about the person"),
    "session_recall": _always("it is about the conversation"),
    "export": _always("a file is to be made"),
    "visualization": _always("a chart is to be made"),
}


def decided_by_code(lane: str, question: str, bus: Optional[Dict[str, Any]]) -> str:
    """Why code decides this turn, or "" when it is a question for the loop."""
    from orchestrator.services.report_statement import order_to_log

    from . import first_attempt, second_attempt, watch

    bus, question = bus or {}, question or ""
    decision = bus.get("route_decision") or {}
    for how in decision.get("overrides_applied") or []:
        if str(how).split(":")[0] in _SETTLED_BY:
            return f"settled before a lane was named ({str(how).split(':')[0]})"
    if order_to_log(question):
        return "it orders a report to be logged"
    if bus.get(watch.ORDERS_KEY):
        return "it is an order about an alert of the person's own"
    if (bus.get("user_context") or {}).get("deliberate_pending"):
        return "the reply belongs to a question that is already open"
    if bus.get("referent_refusal_result"):
        return "what it is about is not in this building"
    if lane in _NOT_COMPARED_YET:
        return f"the {lane} lane compiles its own answer"
    test = _CODE_DECIDES.get(lane)
    why = test(question, bus) if test else ""
    if why:
        return why
    if first_attempt._for_a_lane_that_makes_it(question) and lane not in ("report", "planner"):
        return "a chart, a file, a plan or a forecast is asked for"
    return second_attempt.refused_by_a_rule(bus) or ""


def takes(lane: str, question: str, bus: Optional[Dict[str, Any]]) -> bool:
    """Whether the loop answers a turn that the list of its lanes would not have given it."""
    if not enabled():
        return False
    why = decided_by_code(lane, question, bus)
    if why:
        logger.info(f"[one_engine] code decides the {lane or 'unnamed'} turn: {why}")
    return not why
