# -*- coding: utf-8 -*-
"""What the assistant itself can and cannot do in this building.

"Will I be warned if the CO2 is too high?", "can I pause the door sensor?", "could you tell what a
sound was?": one real survey question in six asks about the assistant or the building's systems
and not for a reading (1,005 of 6,117). Every answer to them is already settled by the active
building's own files: which alert rules it has, whether a message channel reaches anybody, whether
a control connection is set up. Four lanes each knew a part of it, and a question that fitted none
of them was answered with a permission notice or with a reading.

Nothing here is written for one building: rules, channels, the settings that may be changed and
the measured quantities are read from the active building, and a statement about a sensor is made
only if there is one.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence

from shared.utils import get_logger

logger = get_logger(__name__)

_SHOW_RULES = 8

#: Channels whose messages reach a person. ``log`` writes to the server's own log only.
_REACHES_SOMEBODY = ("webhook",)

#: What may be asked of an assistant or a system as an ability. "Can you tell me the temperature"
#: is a request, and "tell if" is not.
_AN_ABILITY = (
    r"(?:monitor|track|detect|determine|recogni[sz]e|identify|distinguish|differentiate|spot|sense|"
    r"measure|record|log|store|watch|listen|hear|see|smell|feel|tell\s+(?:if|whether|when|who|the\s+"
    r"difference)|know\s+(?:if|when|whether)\s+(?:i|we|some\w*|any\w*|people)|"
    # "Can you guide me to the nearest washroom?" wants the washroom.
    r"(?:guide|direct|navigate|lead|escort)(?!\s+(?:me|us)\s+(?:to|towards?|through)\b)|"
    r"control|adjust|change|regulate|automat\w+|turn|switch|dim|"
    r"open|close|lock|unlock|shut|pause|override|reset|restart|call|contact|phone|message|predict|"
    r"anticipate|prevent|stop|learn|adapt|remember|support|help(?!\s+me\s+(?:find|understand|choose|"
    r"decide))|assist|handle|manage|protect|respond|react|integrate|connect|sync|work\s+with|speak|"
    r"talk|understand|translate|interact|communicate|mask|clean|repair|fix|order|save|reduce|"
    r"optimi[sz]e|improve|maintain|keep|alert|warn|notify|remind|share|sell|spy|report)"
)
_WHO = (
    r"(?:you|the\s+(?:smart\s+)?(?:system|assistant|app|sensors?|ai|bot)|this\s+(?:system|app|"
    r"assistant)|ontosage|it(?!\s+(?:feel|smell|open|close|shut)\b))"
)
_ABLE_RE = re.compile(
    rf"\b(?:can|could|would|will|do|does|are|is)\s+{_WHO}\s+(?:(?:able|allowed|going)\s+to\s+|"
    rf"(?:also|even|ever|always|automatically|actually|please|just)\s+){{0,2}}{_AN_ABILITY}\b"
    # "Do you have any control over the vehicles?" was told "you do have control over them".
    rf"|\b(?:do|does|can|could|are|is)\s+{_WHO}\s+(?:(?:able|allowed)\s+to\s+)?"
    r"(?:(?:have\s+)?(?:any\s+|some\s+|full\s+|direct\s+)?control|play|(?:be\s+)?in\s+(?:charge|control))\b"
    rf"|\bwhat\s+(?:[\w/]+\s+){{0,6}}?(?:capabilit(?:y|ies)|features|functions|abilities)\s+(?:do|does)\s+"
    rf"{_WHO}\s+have\b",
    re.IGNORECASE,
)
_WARNED_RE = re.compile(
    r"\b(?:be|get|being|getting|am|are)\s+(?:\w+\s+){0,2}(?:alerted|warned|notified|informed|"
    r"reminded)\b|\bbe\s+told\s+(?:if|when(?:ever)?|about)\b"
    r"|\b(?:alert|warn|notify|remind)s?\s+(?:me|us|people|occupants?|staff|users?|some\w+|any\w+|"
    r"employees|every\w+|visitors|students|the\s+\w+)\b"
    r"|\b(?:sen[dt]|receive|get|give[ns]?)\s+(?:[\w/]+\s+){0,4}(?:alerts?|warnings?|"
    r"notifications?|reminders?)\b",
    re.IGNORECASE,
)
_CONTROL_RE = re.compile(
    r"\b(?:can|could|may|how\s+(?:can|do|could|would)|am|are)\s+(?:i|we|occupants|people|users|staff|"
    r"employees|students|visitors)\s+(?:(?:able|allowed)\s+to\s+|(?:also|just|manually|personally)\s+)"
    r"{0,2}(?:change|adjust|control|turn|switch|pause|override|disable|dim|raise|lower|set|regulate|"
    r"silence|mute|bypass)\b(?!\s+(?:my\s+(?:mind|password|booking)))",
    re.IGNORECASE,
)
#: An order put politely, or an alert with its limit: its own lane carries it out or declines it.
_AN_ORDER_RE = re.compile(
    r"^\W*(?:please\s+)?(?:alert|warn|notify|remind|turn|switch|set|open|close|lock|unlock|dim|raise|"
    r"lower)\b"
    r"|\b(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:turn|switch|set|open|close|lock|unlock|"
    r"dim|raise|lower|adjust|change|call|email|message|order|report)\s+(?:up|down|on|off|the|my|this|"
    r"that|an?|it|room)\b(?!.*\b(?:automatic\w*|by\s+(?:it|your)self|when(?:ever)?|if)\b)"
    r"|\b(?:alert|warn|notify|remind)\s+(?:me|us)\b.*\b(?:above|below|over|under|exceeds?|reaches|"
    r"(?:more|less|higher|lower|greater)\s+than|drops?)\s+\d"
    r"|\b(?:alert|warn|notify|remind)\s+(?:me|us)\s+(?:at|in|tomorrow|tonight|on)\s+(?:\d|\w+day)",
    re.IGNORECASE | re.DOTALL,
)


#: "How do I get a file of it for one room?" was answered with the CO2 of six floors.
_HOW_TO_GET_A_FILE_RE = re.compile(
    r"\bhow\s+(?:do|can|could|would|might)\s+(?:i|we|people|one|you)\s+(?:get(?!\s+(?:in)?to\b)|have|save|obtain|keep|"
    r"take)\b[^?]{0,40}\b(?:files?|copy|copies|data|readings)\b",
    re.IGNORECASE,
)


#: "Can you make charts?", with nothing said that one is wanted of: it was told, as general
#: knowledge, that charts cannot be made here.
_CAN_IT_MAKE_RE = re.compile(
    r"^\W*(?:(?:can|could|do|will)\s+(?:you|it|this)|are\s+you\s+able\s+to|is\s+it\s+possible\s+to)\s+"
    r"(?:also\s+)?(?:make|draw|create|give|show|produce|do|plot|export|generate|get|provide|send)\s+"
    r"(?:(?:me|us|any|some|a|an)\s+)*(?:charts?|graphs?|plots?|files?|spreadsheets?|exports?|downloads?|"
    r"csvs?|data)(?:\s+(?:files?|too|as\s+well|or\s+\w+|and\s+\w+))*\W*$",
    re.IGNORECASE,
)


#: "Can the building generate a dashboard for managers?" was told that nothing is on record. Of the
#: building or the system, and of no quantity or place, it asks what can be made and orders nothing.
_CAN_THE_BUILDING_MAKE_RE = re.compile(
    r"^\W*(?:can|could|does|do|will|would|is)\s+(?:the|this|your)\s+(?:smart\s+)?(?:building|system|"
    r"platform|assistant|software|tool)(?:\s+(?:able\s+to|also|automatically|ever)){0,2}\s+(?:make|"
    r"draw|create|give|show|produce|generate|provide|have|offer|build)\s+(?:[\w-]+\s+){0,3}"
    r"dashboards?\b(?:\s+for\s+(?:[\w-]+\s*){1,4})?\W*$",
    re.IGNORECASE,
)


def whether_it_makes_them(question: str) -> bool:
    """Whether somebody asks if charts or files can be made here, and not for one of them."""
    text = question or ""
    return bool(_CAN_IT_MAKE_RE.match(text) or _CAN_THE_BUILDING_MAKE_RE.match(text))


#: An order to change what a record says: "assign the first one to the plumber". It was looked
#: for as something the documents might say.
_CHANGE_A_RECORD_RE = re.compile(
    r"^\W*(?:please\s+|(?:can|could|would|will)\s+you\s+(?:please\s+)?)?(?:assign|allocate|re-?assign|"
    r"close|cancel|re-?open|complete|mark|approve|reject|reschedule|postpone|escalate|prioriti[sz]e|"
    r"delete|edit|amend|update|sign\s+off)\s+(?:(?:the|this|that|these|those|all|my|our|an?|any)\s+)?"
    r"(?:(?:first|second|third|last|next|other|oldest|open|overdue|top)\s+){0,2}(?:[\w-]+\s+)?"
    r"(?:jobs?|work\s*orders?|tickets?|tasks?|faults?|requests?|permits?|inspections?|records?|entr(?:y|ies)|"
    r"ones?|it|them|that|this|[A-Z]{2,5}-[\w-]*\d+)\b",
    re.IGNORECASE,
)
CHANGE_A_RECORD = (
    "The person orders a change of a record: a job, a task, a permit or the like. Nothing here "
    "changes a record. Say that first, in one sentence, and that nothing was changed. Then help "
    "with what can be read: which record it is, its state, and who the building's records name "
    "for that kind of work. Do not say that it was assigned, closed or passed on."
)


def orders_a_change_of_a_record(question: str) -> bool:
    """Whether somebody orders that a job, a task or a permit be assigned, closed or changed."""
    return bool(_CHANGE_A_RECORD_RE.match(question or ""))


#: An answer that says itself that it cannot do it.
_SAYS_IT_CANNOT_RE = re.compile(
    r"\b(?:can(?:no|['\u2019])t|cannot|unable\s+to|not\s+able\s+to|nothing\s+(?:here\s+|was\s+)?chang\w+|"
    r"no\s+way\s+to)\b",
    re.IGNORECASE,
)


def said_that_nothing_changed(question: str, answer: str) -> str:
    """The answer to an order on a record, begun with that nothing here carries it out."""
    if not answer or not orders_a_change_of_a_record(question):
        return answer
    if _SAYS_IT_CANNOT_RE.search(answer[:300]):
        return answer
    return (
        "I can read the building's records but not change them, so nothing was assigned, closed or "
        f"moved. The building team does that in their own system.\n\n{answer}"
    )


#: "How do I complain about it properly?" was told that no procedure is documented, by the
#: assistant that takes the complaint.
_HOW_TO_REPORT_RE = re.compile(
    r"\b(?:how|where|who)\s+(?:do|can|should|would|could|must)\s+(?:i|we|someone|people|you)\s+(?:\w+\s+){0,2}?"
    r"(?:complain|make\s+(?:a|an|my)\s+(?:\w+\s+)?(?:complaint|suggestion|report)|(?:report|log|flag|raise|"
    r"file|register|submit)\s+(?:it|this|that|them|these|a|an|my|the|something|problems?|faults?|issues?))\b",
    re.IGNORECASE,
)


def asks_how_to_report(question: str) -> bool:
    """Whether somebody asks how a complaint, a fault or an idea is handed in."""
    return bool(_HOW_TO_REPORT_RE.search(question or ""))


#: "How many people can use you at once?" was told how many the building holds.
_USES_IT_RE = re.compile(
    r"\b(?:use|using|talk(?:ing)?\s+(?:to|with)|speak(?:ing)?\s+(?:to|with)|chat(?:ting)?\s+(?:to|with)|"
    r"access(?:ing)?)\s+(?:you|ontosage|this\s+(?:assistant|chat|app))\b",
    re.IGNORECASE,
)
#: "Can the building estimate future energy needs from current trends?" was told that nothing here
#: does, and a forecast is made when one is asked for.
_FORESEES_RE = re.compile(
    r"^\W*(?:can|could|does|will|is|would)\s+(?:the\s+(?:smart\s+)?(?:building|system)|this\s+building|it)\s+"
    r"(?:[\w']+\s+){0,4}?(?:estima\w+|forecast\w*|predict\w*|project|foresee|foretell|anticipate|"
    r"future|extrapolate)\b",
    re.IGNORECASE,
)


def asked(question: str) -> bool:
    """Whether a question asks what the assistant or the building's systems can do."""
    text = question or ""
    if orders_a_change_of_a_record(text):
        return True
    if _AN_ORDER_RE.search(text):
        return False
    return bool(
        _ABLE_RE.search(text)
        or _WARNED_RE.search(text)
        or _CONTROL_RE.search(text)
        or _HOW_TO_GET_A_FILE_RE.search(text)
        or whether_it_makes_them(text)
        or asks_how_to_report(text)
        or _USES_IT_RE.search(text)
        or _FORESEES_RE.search(text)
    )


def _rules(building_id: str) -> List[str]:
    """The building's own alert rules that are switched on, each in words."""
    from orchestrator.services.rules_engine import RulesEngine

    engine = RulesEngine(building_id)
    engine.load()
    said: List[str] = []
    for rule in engine.rules:
        when = rule.trigger
        lasting = f" for {when.duration_min} minutes" if when.duration_min else ""
        said.append(f"{rule.name or rule.id}: when it is {when.op} {when.threshold:g}{lasting}")
    return said


def _reaches_somebody(building_id: str) -> bool:
    """Whether a message channel that reaches a person is switched on."""
    from orchestrator.services.notification_service import get_notification_service

    service = get_notification_service(building_id)
    return any(service.has_channel_type(kind) for kind in _REACHES_SOMEBODY)


def _warnings(building_id: str) -> Dict[str, Any]:
    from . import watch

    rules = _rules(building_id)
    reached = _reaches_somebody(building_id)
    told_here = watch.enabled()
    out: Dict[str, Any] = {
        "alert_rules_of_the_building": rules[:_SHOW_RULES] or "none is set up",
        "who_gets_the_message": (
            "the message channel set up for the building team"
            if reached
            else "nobody: a rule that is met is written to the server's log, and no message "
            "channel that reaches a person is set up"
        ),
        "an_alert_of_ones_own": (
            "somebody signed in can say, for example, 'alert me when CO2 goes above 1000 ppm in' "
            "a room. It can be on anything that is measured: how warm, damp, noisy or bright it is, or "
            "how many people are in a room or an area ('alert me when there are more than 20 people "
            "in' it, or fewer than 5: a number, not a percentage), so it tells of a place that is "
            "crowded or quiet. The sensor is then checked every minute, and they are told here, with "
            "the next answer they get"
            + (
                ", and on that same channel"
                if reached
                else ". No message " "is sent outside this chat"
            )
            if told_here
            else "somebody signed in can say, for example, 'alert me when CO2 goes above 1000 ppm'; it "
            "is saved and checked"
            + (
                ", and goes to that same channel"
                if reached
                else ", but until such a channel is set up no message is sent. Asking here shows "
                "the reading at any time"
            )
        ),
    }
    if len(rules) > _SHOW_RULES:
        out["more_rules_not_listed"] = len(rules) - _SHOW_RULES
    return out


async def _settings(building_id: str) -> Dict[str, Any]:
    """The settings that may be changed from here, by whom, and whether equipment follows."""
    from orchestrator.services.actuation.registry import get_actuation_registry
    from orchestrator.services.actuation.sim_driver import SimDriver
    from orchestrator.services.writable_points import describe_points

    driver = get_actuation_registry().driver_for(building_id)
    points = await driver.capabilities()
    if not points:
        return {}
    out: Dict[str, Any] = {
        "settings": [p.label for p in await describe_points(points, building_id)],
        "who_may_ask": "facility managers and administrators only, and each change waits for an "
        "approval",
    }
    if isinstance(driver, SimDriver):
        out["note"] = "no equipment is connected yet: an approved change is recorded, nothing moves"
    return out


def _measures(names: Sequence[str], *words: str) -> bool:
    return any(w in n.lower() for n in names for w in words)


def cannot(names: Sequence[str], has_settings: bool = False) -> List[str]:
    """What it cannot do, naming a kind of sensor only where the building has one."""
    said = [
        f"change {'any other thing' if has_settings else 'anything'} in the building: heating, "
        "cooling, ventilation, lights, doors, windows, sensors and alarms are not controlled "
        "from here",
        "call, message or send anybody, or book anything for anybody",
        "change a record: a work order, a task or a permit is not assigned, closed, approved or "
        "moved from here, and the building team does that in their own system",
        "judge what somebody intends, or say who did something",
        "follow somebody or know where they are: they say which room they are in",
        "make a dashboard that stays open and keeps itself up to date: it draws a chart or makes a "
        "file each time one is asked for",
    ]
    if _measures(names, "noise", "sound"):
        said.append(
            "hear: the sound sensors give a level in decibels, and never what made the sound"
        )
    if _measures(names, "occupancy", "people"):
        said.append("recognise people: the occupancy sensors give a number and no names")
    return said


async def look(tools: Any) -> Dict[str, Any]:
    """What the assistant can do here, read from the active building's files and its map."""
    from orchestrator.services.agent import toolbox as tb

    book = await tools._map()
    names = sorted(q.name.replace("_", " ") for q in book.quantities)
    building_id = str(getattr(tools, "building_id", "") or getattr(tools, "_building_id", "") or "")
    try:
        settings = await _settings(building_id)
    except Exception as exc:  # what could not be read is not offered
        logger.warning(f"[agent.abilities] settings not read: {type(exc).__name__}: {exc}")
        settings = {}
    result: Dict[str, Any] = {
        "status": tb.OK,
        "it_reads": {
            "sensors_of": names,
            "and": "the building's registers and logs, its documents and its floor plans",
        },
        "it_makes": "a chart, a floor plan, a comparison, a forecast, when asked; and a file of "
        "readings to download, from a message such as 'export the CO2 of' a room, with the dates",
        "it_takes_reports": "a fault, a complaint, a safety concern or a suggestion said here, in "
        "this chat, is recorded for the building team and given a reference; the assistant knows "
        "of no app or form for it",
        "it_remembers": "a comfort range or a usual room, when somebody asks it to",
        "how_many_may_use_it": "no limit is set here; with many asking at once, answers take longer",
        "it_cannot": cannot(names, bool(settings)),
    }
    if settings:
        result["it_may_change_when_asked"] = settings
    try:
        result["warnings"] = _warnings(building_id)
    except Exception as exc:  # what could not be read is not stated either way
        logger.warning(f"[agent.abilities] alert rules not read: {type(exc).__name__}: {exc}")
    if asks_how_to_report(str(getattr(tools, "question", ""))):
        result["how_to_answer"] = (
            "Say first that it can be said here, in this chat, in a sentence with what is wrong and "
            "where (give one as an example, about what they spoke of), and that it is recorded for "
            "the building team with a reference. Then whom to contact, if a record gives it. File "
            "nothing now: they asked how."
        )
        return result
    result["how_to_answer"] = (
        "Say first yes, no or in part to exactly what was asked, for this assistant and for this "
        "building's own systems, which are not the same: what a record says the building does by "
        "itself counts too. Then the nearest thing that can be done, and whom to ask, if a record "
        "gives it. Do not list the rest."
    )
    return result
