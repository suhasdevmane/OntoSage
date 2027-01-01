# -*- coding: utf-8 -*-
"""The closures a building has recorded, said beside every question they change the answer of.

"Is the building open today?" was answered on 25 December with the hours of a normal Friday, a
study room was offered for that afternoon, and "are any closures planned?" got "none today". The
building's own register held a closure from the evening before to 4 January (BUG-1958). The
schema says what the record is for: opening hours say what is normal, a closure says what
overrides it. No model looks for an override it has not been told of, so it is told.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence

from shared.utils import get_logger

from . import opening, question_notes

logger = get_logger(__name__)

#: OntoSage's own class for the record; a building that keeps none has no line and no change.
REGISTER = "ClosurePeriod"
#: How far ahead a closure is worth saying to someone who did not ask for closures.
_AHEAD = timedelta(days=30)
_SHOW = 6


def _place(book: Any, said: str) -> Dict[str, Any]:
    """What a closure applies to, in words, and whether that is the whole building."""
    for place in book.places.values():
        if said and said in (place.local, place.iri):
            if place.kind == "building":
                return {"what": "the whole building", "whole": True, "floor": None}
            return {"what": place.said, "whole": False, "floor": place.floor}
    return {"what": said or "the building", "whole": not said, "floor": None}


async def between(tools: Any, start: str, end: str) -> List[Dict[str, Any]]:
    """The closures that touch a period, first to begin first. Times are the building's own.

    ``start`` and ``end`` are local, "YYYY-MM-DD HH:MM". Never raises: a closure that cannot be
    read must not cost a person the rest of an answer.
    """
    try:
        records, _classes = await tools._book()
        rows = records.rows.get(REGISTER) or []
        ends = records.ends_of(rows) if rows else None
        if not ends:
            return []
        places = await tools._map()
    except Exception as exc:
        logger.warning(f"[agent.closures] not read: {type(exc).__name__}: {exc}")
        return []
    found = []
    for row in rows:
        begun, over = records.period_of(row, ends)
        if not begun or not over or begun[:16] > end.replace(" ", "T")[:16]:
            continue
        if over[:16] <= start.replace(" ", "T")[:16]:
            continue
        where = _place(places, str(row.fields.get("appliesTo") or "").split("; ")[0])
        found.append(
            {
                "closed": where["what"],
                "from": begun[:16].replace("T", " "),
                "to": over[:16].replace("T", " "),
                "why": str(row.fields.get("closureReason") or row.label or ""),
                "_whole": where["whole"],
                "_floor": where["floor"],
            }
        )
    return sorted(found, key=lambda c: (not c["_whole"], c["from"]))


def shown(closures: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The closures as a tool result gives them."""
    return [{k: v for k, v in c.items() if v and not k.startswith("_")} for c in closures[:_SHOW]]


#: A question whose answer a closure changes: whether it is open, being there, a place to have
#: for a time, or why nobody is about. Every other question is answered as it was asked: told of
#: the closure in all cases, the model put it before the microwave, the printer and the helpdesk
#: number, whatever it was told about where to put it (BUG-1970).
_CHANGES_THE_ANSWER_RE = re.compile(
    # An open job, permit or risk is not a door.
    r"\b(?:re-?opens?|opens?(?!\s+(?:[\w-]+\s+){0,3}(?:jobs?|orders?|tickets?|incidents?|faults?|"
    r"issues?|permits?|risks?|alarms?|actions?|reports?|defects?|complaints?))|opened|opening|"
    r"clos(?:e(?!\s+(?:by|to)\b)|es|ed|ing|ures?)|shut|visit(?:s|ing)?|"
    # Hours of being open, and not the hours that a room was over a limit.
    r"(?:office|working|core|usual|normal|holiday|reception|desk|library|building|your|out[\s-]of|"
    r"after)[\s-]+hours|hours\s+(?:today|tomorrow|on\s+\w+day|over\s+\w+|this\s+week\w*)|"
    # Being let in, and not the card, the register or the log of who was.
    r"(?:have|get|gain|got|gets|is\s+there|allowed)\s+(?:\w+\s+)?access(?!\s+(?:cards?|codes?|"
    r"rights|permissions?|logs?|registers?|records?|control))|access\s+(?:hours|times|(?:to\s+)?the\s+building)|"
    r"look(?:ing)?\s+(?:a?round|inside)|"
    r"stay(?:ing)?|overnight|leave\s+(?:by|before|the\s+building|here)|(?:be|get|kicked|chucked)\s+out|"
    r"out\s+(?:of\s+here|by)|lock(?:s|ed)?\s+up|com(?:e|ing)\s+(?:in|to(?!\s+an?\s+end)|over|by)|get\s+in|arriv\w+|sign\s+in|book(?:ed|ing|able)?|reserve|free(?!\s+(?:of|from)\b)|"
    r"available|availability|vacant|empty|anyone|anybody|nobody|quiet(?:er|est)?|deserted|"
    r"should\s+(?:i|we)\s+know|(?:i|we)\s+should\s+know|"
    r"(?:access|entry|entrance)\s+restrict\w+|restrict\w+\s+(?:access|entry)|going\s+on(?!\s+with\b)|(?:what|what's|what\u2019s|what\s+is|anything|"
    r"something|events?)\s+happening(?!\s+(?:with|to)\b)|to\s+(?:work|study|sit|meet(?!\s+(?:what|"
    # "Can I change them to meet what I am looking for?" goes nowhere.
    r"(?:[\w-]+\s+){1,3}(?:needs?|targets?|standards?|goals?|demands?|requirements?|regulations?|"
    r"criteria|expectations?))\b))|"
    # "Where can I sit and work today?" was given five laboratories of a building that is shut.
    r"where\s+(?:can|could|may|should|do|shall)\s+(?:i|we)\s+(?:go\s+(?:and|to)\s+)?"
    r"(?:sit|work|study|meet|eat|wait|rest|relax|park|have\s+(?:lunch|a\s+\w+))|"
    r"use\s+(?:a|the|this|that)\s+(?:\w+\s+){0,2}(?:room|space|lab\w*|studio|theatre)|"
    r"(?:need|want|find)\s+(?:a|an|some)\s+(?:\w+\s+){0,3}(?:room|space|place|somewhere))\b",
    re.IGNORECASE,
)
#: A door propped open and an open-plan office are not opening hours.
_NOT_THE_HOURS_RE = re.compile(
    r"\b(?:prop\w*|wedg\w*|hold\w*|held|leav\w*|left|keep\w*|kept|jam\w*|have|with)\s+"
    r"(?:[\w-]+\s+){0,3}?(?:doors?|windows?|blinds?|vents?|dampers?|taps?)\s+open(?:ed)?\b"
    r"|\b(?:open|close|shut)(?:ed|ing|s)?\s+(?:up\s+)?(?:the|a|an|this|that|some|all|my|our)\s+"
    r"(?:\w+\s+)?(?:windows?|blinds?|vents?|dampers?|valves?|taps?|curtains?)\b"
    r"|\bopen[\s-]+(?:plan|spaces?|places?|areas?|offices?|air|data|source|windows?|doors?)\b"
    # "How many lifts are available right now?" was told none, because of a holiday.
    r"|\b(?:lifts?|elevators?|escalators?|hoists?|stairlifts?|generators?|boilers?|chillers?|pumps?|"
    r"sensors?|meters?|cameras?|parts?|spares?|data|readings?|records?|power|water|wi-?fi|heating|"
    r"cooling|"
    # "Is the repairman available this afternoon?" was told that nobody can come. Who is on call is
    # not in the opening hours, and an emergency number is answered all through a closure.
    r"repair\s?(?:man|men|person|people|er|ers)|technicians?|engineers?|plumbers?|electricians?|joiners?|"
    r"locksmiths?|contractors?|caretakers?|porters?|guards?|security|first[\s-]aiders?|wardens?|help)"
    r"\s+(?:(?:is|are|do\s+we\s+have|currently|still|now)\s+){0,2}available\b"
    # "Which sensors have gone quiet?" is no room to sit in.
    r"|\b(?:sensors?|meters?|loggers?|detectors?|cameras?|alarms?|feeds?)\b[^.?!]{0,25}\bquiet\b"
    # "What faults are open on floor 3?" was told that floor 3 is not open for use.
    r"|\b(?:jobs?|orders?|tickets?|incidents?|faults?|issues?|problems?|permits?|risks?|alarms?|"
    r"actions?|reports?|defects?|complaints?|cases?|requests?)\s+(?:(?:that|which)\s+)?"
    r"(?:(?:is|are|have|has|been|still|now|currently|remain|remains|left)\s+){0,3}"
    r"(?:open|opened|closed|shut)\b"
    # "And by what time have half of them arrived?" asks how others come, and was told of the holiday.
    r"|\b(?:people|persons|visitors|students|staff|employees|occupants|workers|colleagues|everyone|"
    r"everybody|most|half|they)\b(?:\s+[\w-]+){0,3}?\s+(?:arriv\w+|com(?:e|es|ing)\s+(?:in|to))\b"
    r"|\b(?:average|usual|typical|mean|normal|peak|busiest)\s+(?:time\s+of\s+)?arrivals?\b"
    r"|\barrival\s+(?:times?|hours?|pattern|peak)\b",
    re.IGNORECASE,
)
#: A kind of day, and no day of the calendar.
_ON_SUCH_DAYS_RE = re.compile(
    r"\b(?:on|at|during)\s+(?:the\s+)?(?:weekends|weekdays|(?:mon|tues|wednes|thurs|fri|satur|sun)days)\b"
    r"|\b(?:every|each)\s+(?:weekend|(?:mon|tues|wednes|thurs|fri|satur|sun)?day)\b"
    r"|\b(?:usually|normally|typically|generally)\s+(?:open|closed?|shut)\b",
    re.IGNORECASE,
)
#: "Which rooms were empty yesterday?" asks how things were.
_GONE_BY_RE = re.compile(
    r"\b(?:yesterday|was|were|did|last\s+(?:night|week|month|term|year))\b", re.IGNORECASE
)
_FOR_THEMSELVES_RE = re.compile(r"\b(?:i|i'm|i\u2019m|we|my|me|us|our)\b", re.IGNORECASE)
#: Somebody who means to go to a place, and not to know something about it.
_GOES_THERE_RE = re.compile(
    r"\bwhere\b|\b(?:can|could|may|should)\s+(?:i|we|my\s+\w+)\b(?!\s+(?:fit|seat|expect|call|contact|"
    r"have(?!\s+(?:an?|the|our)\s+(?:\w+\s+){0,2}(?:room|space|desk|place|table|hall|lab))|"
    r"bring|take|smoke|vape|hang|paint|drill|automat\w+|measure|predict|forecast|estimate|reduce|"
    r"lower|cut|save|improve|compare|track|monitor|export|download|calculate|analy[sz]e|know|tell|"
    r"trust|afford|prove|claim))|"
    r"\b(?:is|are)\s+there\s+(?:an?y?|some\w*)\b|\b(?:nearest|closest|somewhere|anywhere)\b|"
    r"(?<!\bdo\s)(?<!\bdid\s)\b(?:i|we)(?:'m|'re|\u2019m|\u2019re|\s+am|\s+are)?\s+(?:need|want|look(?:ing)?\s+for|coming|going|meeting(?=\s+(?:in|at|with|my|a|the\s+team|some\w+|up)\b))\b|"
    r"\bwhat\s+do\s+i\s+do\b",
    re.IGNORECASE,
)
#: Somebody who is there, whatever the hours say, and has no use for them.
_IN_AN_EMERGENCY_RE = re.compile(
    r"\b(?:alarms?|fire|smoke|gas\s+(?:leak|smell)|smell\w*\s+(?:of\s+)?gas|emergency|evacuat\w+|"
    r"injur\w+|hurt|bleeding|unconscious|collapsed|fainted|ambulance|first[\s-]aid\w*|defibrillator|"
    r"flood\w*|trapped|stuck\s+in)\b",
    re.IGNORECASE,
)
#: Nothing was found to go to.
_HAS_NONE_RE = re.compile(
    r"\b(?:do(?:es)?\s+not|no|not|none|isn['\u2019]t|don['\u2019]t)\b[^.]{0,60}\b(?:mention|record(?:ed|s)?|list(?:ed)?|"
    r"stock|entry|found|available)\b",
    re.IGNORECASE,
)
#: What a person goes to: the lookups that name a place in answer to "where can I ...?".
_NAMES_A_PLACE = frozenset(
    {"find_facility_or_topic", "find_places", "find_rooms", "search_everything", "query_events"}
)


#: Where a lookup says the time it was made for.
_WHEN_ASKED = ("free_from", "start", "date_from")


#: "The week before the closure", with nothing said of which.
_THE_CLOSURE_RE = re.compile(
    r"\b(?:the|this|our|that)\s+(?:(?:christmas|new\s+year|winter|summer|easter|holiday|current|recent|"
    r"last|building)\s+)*(?:closure|shut\s?down)\b(?!\s+(?:of|on|in|for)\b)",
    re.IGNORECASE,
)
_BACK = timedelta(days=60)


async def _which_is_meant(tools: Any, question: str, moment: datetime) -> str:
    """The closure of the whole building that "the closure" is, with the week on each side, or "".

    "How much electricity did each floor use the week before the closure?", asked while the
    building was closed, was answered by asking which of its closures is meant.
    """
    here = tools._to_local(moment)[:16]
    first, last = (tools._to_local(moment + by)[:16] for by in (-_BACK, _BACK))
    whole = [c for c in await between(tools, first, last) if c["_whole"]]
    now = [c for c in whole if c["from"] <= here < c["to"]]
    over = [c for c in whole if c["to"] <= here]
    ahead = [c for c in whole if c["from"] > here]
    gone = _GONE_BY_RE.search(question or "")
    meant = now[:1] or (over[-1:] or ahead[:1] if gone else ahead[:1] or over[-1:])
    if not meant:
        return ""
    begins, ends = (datetime.strptime(meant[0][k], "%Y-%m-%d %H:%M") for k in ("from", "to"))
    # A day the building shuts on part of the way through is not of the week before.
    until = begins.replace(hour=0, minute=0)
    after = ends.replace(hour=0, minute=0)
    return (
        f"'The closure', with nothing else said of it, is that of the whole building from "
        f"{meant[0]['from']} to {meant[0]['to']} ({meant[0]['why']}): do not ask which. The week "
        f"before it is {until - timedelta(days=7):%Y-%m-%d} to {until - timedelta(days=1):%Y-%m-%d}"
        f", the week after it {after:%Y-%m-%d} to {after + timedelta(days=6):%Y-%m-%d}."
    )


def change_the_answer(question: str, history: Sequence[Dict[str, Any]] = ()) -> bool:
    """Whether a closure bears on a question, or on the one a short follow-up goes on from."""
    if _THE_CLOSURE_RE.search(question or ""):
        return True
    if _GONE_BY_RE.search(question or ""):
        return False
    if _CHANGES_THE_ANSWER_RE.search(_NOT_THE_HOURS_RE.sub(" ", question or "")):
        return True
    if len(str(question or "").split()) > 8:
        return False
    asked = [str(t.get("content") or "") for t in history if t.get("role") == "user"]
    return bool(asked) and bool(
        _CHANGES_THE_ANSWER_RE.search(_NOT_THE_HOURS_RE.sub(" ", asked[-1]))
    )


#: The question is whether it is open, or is of now: the closure is the answer to it, or its start.
_OF_BEING_OPEN_RE = re.compile(
    r"\b(?:open\w*|re-?open\w*|clos(?:e|es|ed|ing|ures?)|shut|hours|holidays?|christmas|new\s+year|"
    r"now|today|tonight|tomorrow|currently|at\s+the\s+moment|this\s+(?:morning|afternoon|evening|week\w*)|"
    r"weekends?|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|free|available|vacant|empty|busy|quiet\w*|"
    r"need|want|visit\w*|com(?:e|ing)|go(?:ing)?|get\s+in\w*|let\s+in|access|allowed|enter|stay\w*|"
    r"work(?:ing)?|anyone|anybody|nobody|safe|why)\b",
    re.IGNORECASE,
)
_A_TIME_BY_IT_RE = re.compile(
    r"\b(?:before|since|until|after|during|in)\s+(?:the\s+)?(?:\w+\s+)?(?:closure|holidays?|christmas)\b",
    re.IGNORECASE,
)
_IT_IS_CLOSED_RE = re.compile(
    r"^\W{0,4}(?:(?:please\s+)?note\W+(?:that\s+)?|at\s+the\s+moment,?\s+|right\s+now,?\s+)?(?:the|this)\s+(?:whole\s+)?"
    r"building\s+(?:is|remains|stays|has\s+been|will\s+be)\s+(?:\w+\s+){0,2}?(?:closed|shut)\b",
    re.IGNORECASE,
)
_CLOSED_TO_RE = re.compile(
    r"\b(?:to|until|till|through)\s+(\d{4})-(\d\d)-(\d\d)(?:[\sT]+(?:at\s+)?(\d\d:\d\d))?",
    re.IGNORECASE,
)
#: What is left of an answer is an answer by itself, and does not lean on the sentence taken out.
_LEANS_ON_IT_RE = re.compile(
    r"^\W*(?:it|this|that|these|those|therefore|so|however|but|during|because|as\s+a\s+result|"
    r"consequently|hence|then|only|no\s+rooms?|nobody)\b",
    re.IGNORECASE,
)
_LEAST_LEFT = 60


def said_last(question: str, answer: str) -> str:
    """An answer that begins with the closure of the building, with that at its end.

    "Where do I park my bike?" was answered in its second paragraph, after a holiday and "you
    cannot use any internal facilities until the closure ends"; "what rooms can I book for ten
    people?" began with "no rooms can be booked at this time" (30 December 2026). The closure is
    said in one plain sentence, without what the model made of it. Whoever asks whether it is open,
    or about now, is told of the closure first, as it was written.
    """
    text = (answer or "").strip()
    # "The week before the closure" is a time, and asks of no door.
    asked = _A_TIME_BY_IT_RE.sub(" ", question or "")
    if not _IT_IS_CLOSED_RE.match(text) or _OF_BEING_OPEN_RE.search(asked):
        return answer
    cut = re.search(r"(?<=[.!])(?:\*\*)?\s+", text)
    if not cut:
        return answer
    first, rest = text[: cut.start()], text[cut.end() :].strip()
    if len(rest) < _LEAST_LEFT or _LEANS_ON_IT_RE.match(rest):
        return answer
    until = _CLOSED_TO_RE.search(re.sub(r"[\u2010-\u2014]", "-", first).replace("\u202f", " "))
    if not until:
        return answer
    day = datetime(*(int(g) for g in until.groups()[:3]))
    at = f", {until.group(4)}" if until.group(4) else ""
    return f"{rest}\n\nThe building is closed until {day.day} {day:%B %Y}{at}."


async def last_word(tools: Any, question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """One sentence for somebody sent to a place of a building that is closed now, or ""."""
    if re.search(r"\bclos(?:ed|ure)|\b(?:not|next)\s+opens?\b|opening\s+hours", answer or "", re.I):
        return ""
    if not _FOR_THEMSELVES_RE.search(question or "") or not _GOES_THERE_RE.search(question):
        return ""  # what the wifi is called, or how many a room holds, is so while it is shut
    if _HAS_NONE_RE.search((answer or "").strip().split("\n")[0]):
        return ""
    if _IN_AN_EMERGENCY_RE.search(question):
        return ""  # "the fire alarm is going off, what do I do?" is not told the opening hours
    if not any(s.get("tool") in _NAMES_A_PLACE and s.get("status") == "ok" for s in steps):
        return ""
    try:
        here = tools._to_local(tools._now())[:16]
    except Exception:  # a toolbox without a clock is a test's
        return ""
    whole = [c for c in await between(tools, here, here) if c["_whole"]]
    if not whole:
        return await _not_open_today(tools, question, here, steps)
    until = datetime.strptime(whole[0]["to"], "%Y-%m-%d %H:%M")
    asked = [str((s.get("arguments") or {}).get("free_from") or "") for s in steps]
    if any(a[:10] > f"{until:%Y-%m-%d}" for a in asked if a):
        return ""  # a room for a day after it
    why = f" ({whole[0]['why']})" if whole[0]["why"] else ""
    return f"The building is closed until {until.day} {until:%B %Y, %H:%M}{why}."


async def _not_open_today(
    tools: Any, question: str, here: str, steps: Sequence[Dict[str, Any]]
) -> str:
    """The same for a day of the week on which the building's own hours have it shut, or ""."""
    now = datetime.fromisoformat(here.replace(" ", "T"))
    asked = [str((s.get("arguments") or {}).get(k) or "") for s in steps for k in _WHEN_ASKED]
    if not any(d.date() == now.date() for d in opening.days_asked(question, now)):
        return ""
    if any(a[:10] != f"{now:%Y-%m-%d}" for a in asked if re.match(r"\d{4}-\d\d-\d\d", a)):
        return ""  # a place for another day
    hours = await opening.of_the_building(tools)
    if hours.week is None or hours.week[now.weekday()]:
        return ""  # late on a day it is open, whoever asks is inside or knows the time
    again = opening.next_open(hours.week, now)
    return f"The building's recorded opening hours have none for {opening.DAYS[now.weekday()]}" + (
        f"; it next opens on {again}." if again else "."
    )


async def _hours_now(tools: Any, here: str, question: str = "") -> str:
    """Whether the building is open, by its recorded hours, at the time asked about or now."""
    hours = await opening.of_the_building(tools)
    if hours.week is None:
        return ""
    now = datetime.fromisoformat(here.replace(" ", "T"))
    return (
        f'Recorded opening hours: "{hours.text}", which is {opening.in_words(hours.week)}. '
        + " ".join(opening.at_the_time_asked(hours, question, now))
        + " When the time asked about is outside them, say so in one sentence. That is not the "
        "whole answer: go on to the rooms, the places, the person or the figure asked for, as on "
        "a day it is open."
    )


#: A question about the hours, asked while a closure lasts.
_ABOUT_THE_HOURS_RE = re.compile(
    r"\b(?:(?:re-?)?open(?:s|ing)?|clos(?:e|es|ing)|shut|hours|get\s+in|let\s+in)\b", re.IGNORECASE
)


async def _hours_beside(
    tools: Any, here: str, question: str, whole: Sequence[Dict[str, Any]]
) -> str:
    """The recorded week, and the day asked about when no closure covers it, while one lasts.

    "When does the building open on Monday?", asked in the Christmas closure, was told that no
    opening hours are recorded: they were left out for as long as the building was closed.
    """
    hours = await opening.of_the_building(tools)
    if hours.week is None or not _ABOUT_THE_HOURS_RE.search(question or ""):
        return ""

    def _covered(day: datetime) -> bool:
        # The day it ends on is told with the closure itself, from the hour it ends.
        return any(c["from"][:10] <= f"{day:%Y-%m-%d}" <= c["to"][:10] for c in whole)

    now = datetime.fromisoformat(here.replace(" ", "T"))
    of_the_day = opening.at_the_time_asked(hours, question, now, _covered)
    return (
        f'Recorded opening hours, outside that closure: "{hours.text}", which is '
        f"{opening.in_words(hours.week)}. " + " ".join(of_the_day)
    ).strip()


async def _open_after(tools: Any, closure: Dict[str, Any]) -> str:
    """The hours of the day a closure of the building ends on, by the recorded week.

    "And the day after?" New Year's Day was answered with the hours of Monday to Friday. It is a
    Saturday, and the closure ends at eight that morning.
    """
    hours = await opening.of_the_building(tools)
    if hours.week is None:
        return ""
    until = datetime.strptime(closure["to"][:16], "%Y-%m-%d %H:%M")
    ends = until.replace(hour=0, minute=0) + timedelta(days=1)
    left = opening.open_then(hours.week, until, ends)
    name = f"{until:%A %Y-%m-%d}"
    if left and until < ends:
        said = " and ".join(f"{a:%H:%M} to {b:%H:%M}" for a, b in left)
        return f"; {name} is then open {said}"
    again = opening.next_open(hours.week, until)
    return f"; it next opens on {again}" if again else ""


#: "The building is currently closed, so no new electricity readings are being taken."
_CLOSED_SO_NONE_RE = re.compile(
    r"(\b(?:closed|closure|shut)\b[^.!?\n]*?)\s*(?:[,;\u2014\u2013-]\s*)?\b(?:so|and\s+so|therefore|"
    r"which\s+means|meaning|hence)\b[^.!?\n]*?\bno\b[^.!?\n]{0,40}\b(?:readings?|measurements?|data|"
    r"sensors?|doors?|records?)\b[^.!?\n]*(?=[.!?\n]|$)",
    re.IGNORECASE,
)


#: "Because the building is closed until 4 January, no current usage is recorded for that time."
_NONE_AS_CLOSED_RE = re.compile(
    r"(?:^|(?<=[.!?\n]))[ \t]*(?:because|since|as)\s+the\s+\w+\s+is\s+(?:currently\s+|now\s+)?(?:closed|shut)\b"
    r"[^.!?\n]*?,\s*(?:there\s+(?:is|are)\s+)?no\b[^.!?\n]{0,40}\b(?:readings?|measurements?|data|usage|use|"
    r"consumption|sensors?|records?)\b[^.!?\n]*[.!?]?",
    re.IGNORECASE,
)


def not_the_reason(text: str) -> str:
    """A text without a closure given as the reason that nothing was measured (BUG-2369).

    Sensors, meters and door contacts go on in a closed building, and no record here says that
    they stop. What is said of the closure itself is kept.
    """
    text = _CLOSED_SO_NONE_RE.sub(lambda m: m.group(1).rstrip(" ,;"), text or "")
    return _NONE_AS_CLOSED_RE.sub("", text).strip() or text


def first_day_open(question: str, whole: Sequence[Dict[str, Any]], here: str) -> str:
    """The first such weekday after the closure that the next one falls in, as a line, or "".

    "I need a room for six on a Tuesday afternoon", asked in a closure, was told that no room can
    be used now, for three turns. The next Tuesday was inside it and the one after was not.
    """
    if question_notes.asks_what_is_usual(question) or _GONE_BY_RE.search(question or ""):
        return ""
    lines = []
    now = datetime.strptime(here[:16].replace("T", " "), "%Y-%m-%d %H:%M")
    for name, day in question_notes.weekdays_to_come(question, now):
        first = day
        while any(c["from"][:10] < f"{first:%Y-%m-%d}" < c["to"][:10] for c in whole):
            first += timedelta(days=7)
        if first != day:
            lines.append(
                f"The next {name}, {day:%Y-%m-%d}, is inside the closure; the first {name} after "
                f"it is {first:%Y-%m-%d}. When no date was given, look up {first:%Y-%m-%d}, answer "
                "for it, and say why that one."
            )
    return "\n".join(lines)


async def said(tools: Any, now: Optional[datetime] = None, question: str = "") -> str:
    """The closures in force now and in the next weeks, in a sentence each for the model, or ""."""
    try:
        moment = now or tools._now()
        here = tools._to_local(moment)[:16]
        ahead = tools._to_local(moment + _AHEAD)[:16]
    except Exception:  # a toolbox without a clock is a test's
        return ""
    meant = ""
    if _THE_CLOSURE_RE.search(question or ""):
        meant = await _which_is_meant(tools, question, moment)
        if meant and _GONE_BY_RE.search(question or ""):
            return meant  # how things were before it; whether it is open now is not asked
    found = await between(tools, here, ahead)
    shut_now = any(c["_whole"] and c["from"] <= here for c in found)
    if shut_now and _ON_SUCH_DAYS_RE.search(question or ""):
        # "Is that spot still open on weekends?" was answered with the holiday it was asked in.
        until = next(c["to"] for c in found if c["_whole"] and c["from"] <= here)
        return (
            f"{await _hours_now(tools, here, question)}\nThis question is about how it is on such "
            "days in general: answer it from the recorded opening hours first. That the building is "
            f"closed now, until {until}, is said last, in one short sentence."
        ).strip()
    if shut_now:
        hours = await _hours_beside(tools, here, question, [c for c in found if c["_whole"]])
    else:
        hours = await _hours_now(tools, here, question)
    if not found:
        return hours
    later = first_day_open(question, [c for c in found if c["_whole"]], here)
    asked = opening.moments_asked(question, datetime.fromisoformat(here.replace(" ", "T")))
    lines = []
    for c in found[:_SHOW]:
        when = "CLOSED NOW" if c["from"] <= here else "still to come"
        then = await _open_after(tools, c) if c["_whole"] else ""
        if asked and not any(
            c["from"] < f"{b:%Y-%m-%d %H:%M}" and c["to"] > f"{a:%Y-%m-%d %H:%M}" for a, b in asked
        ):
            # "Will the doors be open at 6 pm on Saturday?" was told of the holiday that ends that
            # morning, and that at 18:00 on the Thursday before "the doors will still be closed".
            then = "; the time asked about is NOT in it, so it is no reason and is left out"
        lines.append(f"- {when}: {c['closed']}, from {c['from']} to {c['to']} ({c['why']}){then}")
    return (
        "Closures this building has recorded. They override its normal opening hours, and an "
        "empty timetable or booking log does not make a closed place free to use:\n"
        + "\n".join(lines)
        + "\nWhen the time asked about is inside a closure, say that closure in one sentence, with "
        "its dates and what it still allows; it settles whether the place can be used then. Then "
        "answer the question itself: the usual hours, the place, the person or the figure asked "
        "for, as it holds when the building is open. An answer that gives only the closure "
        "answers nothing but 'is it open?'. What is read NOW during a closure is how the closed "
        "building is: 'no one is in the meeting rooms, because the building is closed', never 'when "
        "the building is open, all rooms are empty'. A closure keeps people out. It does not say that lifts, "
        "plant, alarms, Security or people on call have stopped: say that only if a record does."
        + (f"\n{later}" if later else "")
        + (f"\n{hours}" if hours else "")
        + (f"\n{meant}" if meant else "")
    )
