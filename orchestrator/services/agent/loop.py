"""The tool-calling loop: the model calls tools until it can answer, within fixed limits.

Plan of 24 December 2026, v3. The loop is the comparison assistant's
(``scripts/instructed_baseline/native.py``, left as it is) with the product's own toolbox, the
product's own model route (``llm_manager.generate_with_tools``), and two additions the pipeline
needs: it returns WHAT IT FOUND as data, so the checks that follow bind the answer's figures to
rows instead of to prose; and it can be given the conversation so far.

Limits are fixed and stated in the result: six tool calls, then the model must answer from what
it holds; a time cap; one model call at a time. A model failure mid-way does not lose the tool
results already gathered: the loop asks once more for an answer without tools, and failing that
returns no answer and says the provider failed (BUG-1749). An empty final answer is asked for
once more too: at the call limit the model sometimes returns another tool call instead of text,
and two of the benchmark's questions ended with nothing said (BUG-1764).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import Counter
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from orchestrator.services import live_progress
from shared.utils import get_logger

from . import one_engine
from .toolbox import (
    ABOUT_THE_BUILDING,
    AMBIGUOUS,
    BAD_ARGUMENTS,
    FAILED,
    NO_ROWS,
    NOT_FOUND,
    NOT_PERMITTED,
    NOTHING_MATCHED,
    OK,
    SEARCH,
    Toolbox,
    compact,
    outline,
    tools_offered,
)

logger = get_logger(__name__)

MAX_TOOL_CALLS = 6
#: How many more are made when they were asked for together. "The air quality on the lab floors?" was
#: read for three floors of five: the other two stood in the same message, past the sixth call.
MORE_AT_ONCE = 4
#: How often the model may ask again for what it already has before it is asked for its answer.
MOST_REPEATED = 2
TIME_LIMIT_S = 240.0
#: Earlier turns shown to the model, and how much of each.
HISTORY_TURNS = 6
HISTORY_CHARS = 700

ANSWERED = "answered"
NO_ANSWER = "no_answer"
PROVIDER_FAILED = "provider_failed"
TIME_LIMIT = "time_limit"

#: What the model is told when the provider could not read the tool call it wrote.
_CALL_AGAIN = (
    "Your last tool call could not be read, so it did not run. Make it again, giving only the "
    "arguments the question needs."
)
#: How freely the model writes when it is asked again after a call that could not be read. With
#: no freedom at all it can fall into the same token over and over, and does so again when told
#: to try once more (BUG-1892).
_AGAIN_TEMPERATURE = 0.4
#: What it is told when it answers although its only calls were ones that did not run.
_NOTHING_RAN = (
    "That is not an answer yet: your call did not run, so nothing has been looked up. Read its "
    "error, correct the arguments and make the call again."
)
#: "I'll check the records for that." and nothing more, from 19 of one model's 108 turns: a remark on
#: what comes next, taken for the answer because it came with no call (BUG-2756).
_SAYS_WHAT_IT_WILL_DO_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|sure|right|certainly|of\s+course|now|next|first)\W+)*"
    r"(?:i\s*(?:['\u2019]ll|\s+will|['\u2019]m\s+going\s+to|\s+am\s+going\s+to|\s+need\s+to|\s+should)|"
    r"let\s+me|let['\u2019]s)\s+(?:(?:now|first|also|then|just|quickly|try\s+to|go\s+and)\s+)*"
    r"(?:check|look|search|find|query|read|see|pull|get|fetch|try|retrieve|gather|verify|examine)\b"
    r"(?!.*\d)[^?]*$",
    re.IGNORECASE | re.DOTALL,
)
_MOST_WORDS_OF_A_REMARK = 40
_THEN_DO_IT = (
    "That says what you are about to do and answers nothing. Make the lookup now, or answer the "
    "question from the results above."
)
_ANSWER_NOW = (
    "No more lookups are possible. Answer the question now from the results above, in plain "
    "sentences, and say what they do not establish."
)

#: What it is told when its answer does not pass the check it is judged by. Once: the answer it
#: then gives is judged as the first would have been, so the check is not weakened by asking.
_WRITE_AGAIN = (
    "That answer cannot be sent: {objection}. Correct it, with another lookup where one would "
    'settle it. Then give the whole answer to "{question}" again, corrected, beginning with what '
    "was asked, and nothing about this correction."
)

#: What it is told when the corrected answer still states a figure no lookup gives: the answer is
#: otherwise what was asked for, and the lane tried in its place takes a minute or two (BUG-1999).
_LEAVE_IT_OUT = (
    "That answer still cannot be sent: {objection}. Give the same answer without that figure, or "
    "with the figure as the result above states it, and nothing else."
)
_STATES_A_FIGURE_RE = re.compile(r"^it states ")

#: What it is told when a fault was found in its draft, read beside the lookups (``reread``).
_ANOTHER_THING = (
    "Somebody read that draft beside the question and the lookups, and found this wrong with it: "
    "{missed} If they are right, correct it: from the results above, or with another lookup when "
    "what was asked has not been looked up; when the building holds nothing on it, say so in the "
    "first sentence. If they are wrong, give the draft again as it was. Give the whole answer to "
    '"{question}", and nothing about this check.'
)

#: The draft quoted back above the corrected answer, and the heading of either.
_ITS_DRAFT_RE = re.compile(
    r"\A\W*(?:(?:the|my)\s+)?(?:draft|previous|earlier|first|original)\s+(?:answer|reply|draft)\b[^\n]*:"
    r"[ \t]*\n+(?:[ \t]*>[^\n]*(?:\n|\Z)|[ \t]*\n)+",
    re.IGNORECASE,
)
_ITS_HEADING_RE = re.compile(
    r"\A\W*(?:the\s+)?(?:(?:corrected|revised|new|final|full|whole)\s+)?(?:answer|reply)"
    r"(?:\s+to\s+[\"\u201c\u2018'][^\n]*[\"\u201d\u2019'])?[ \t*_]*:[ \t*_]*\n+",
    re.IGNORECASE,
)
#: "Here's the corrected answer:", "I need to correct my earlier answer.": said to the person, who
#: was given no other.
_ITS_OPENING_RE = re.compile(
    r"\A\W*(?:"
    r"(?:here(?:\s+is|['\u2019]s)|this\s+is)\s+(?:the|my|a)\s+"
    r"(?:(?:corrected|revised|updated|full|whole|complete|final|new)[\s,]+(?:and\s+)?)+"
    r"(?:answer|reply|version)|"
    r"(?:i\s+(?:need|have|want)\s+to|i\s+must|i\s+should|let\s+me)\s+(?:correct|revise|fix)\s+"
    r"(?:my|the|that)\s+(?:(?:earlier|previous|first|last|draft)\s+)?(?:answer|reply|draft)"
    r")[ \t*_]*[:.!\u2013\u2014-]+[ \t*_]*\n*",
    re.IGNORECASE,
)


def the_answer_alone(text: str, first_turn: bool = True) -> str:
    """A corrected answer without the draft that it quotes, its heading and what it says of itself.

    "Is there wheelchair access anywhere?" began "The draft answer was:", with the draft below it.
    Later in a conversation "my earlier answer" may be one that the person has read, and it stays.
    """
    alone = _ITS_HEADING_RE.sub("", _ITS_DRAFT_RE.sub("", text or "", count=1), count=1).strip()
    opening = _ITS_OPENING_RE.match(alone)
    if opening and (first_turn or opening.group(0).lstrip("*_# ").lower().startswith("here")):
        rest = alone[opening.end() :].lstrip()
        alone = rest[:1].upper() + rest[1:]
    return alone or text


#: Lookups that only locate something. Finding a room is not finding its temperature.
_LOCATING = frozenset({"find_places"})
#: Lookups that go through text. A reading or a register row says better what a turn was about.
_SEARCHES_TEXT = frozenset({"search_everything", "search_documents", "find_facility_or_topic"})

_LOOK_IT_UP = (
    "Nothing has been looked up for this question yet. Look up again every figure and name the "
    "answer rests on, also those given earlier in the conversation, and then answer."
)
_LOOK_FIRST = (
    "No lookup has been made, so nothing is known yet, also not that it is missing. Make one now: "
    "reply with a tool call and no text. For which room or floor has the most or least of "
    "something, also for its size, rank_places; for how it usually is, what_is_usual; for counting, "
    "comparing or relating records, query_tables; for one register, query_records; for a rule, a "
    "service or a place, find_facility_or_topic. Only if the question means one particular thing "
    "that it does not name, ask which one."
)
_LOOK_FOR_IT = (
    "What is asked is not in the lookups above, and you have not looked for it yet. Look in the "
    "register or the readings that would hold it, and only then say that it is not recorded."
)
_LAST_LOOK = (
    "Before you say that it is not recorded: the building's own facilities and documents were "
    "searched for the words of the question, and the results are above. If they hold what was "
    "asked, or a part of it, answer from them and say what is still not recorded. If they are "
    "about something else, say again in one or two sentences what is not recorded."
)
_HAS_FIGURE = re.compile(r"\d").search

_EVERY_ROOM = (
    "to read every room of a floor in one call, give the floor as the place; to put all floors "
    "or rooms in order, also for their size, use rank_places once; to set a few places side by "
    "side, use compare"
)

SYSTEM_PROMPT = """You answer questions about one building, using only the tools provided.

Rules:
1. Answer only from tool results. Never use general knowledge about buildings, and never give a figure no tool returned.
2. Every tool result has a "status". Read it before the rest:
   - "ok": use what it returned.
   - "not_found": the place or record named is not in the building model. Say so; do not call it "no data".
   - "no_rows_in_window": the sensor exists and has no reading in the period asked about. Say that, and say which period its readings do cover.
   - "nothing_matched": the lookup ran and nothing matches. If the result lists other names or fields, try the one that fits before concluding. What no record mentions is "not recorded": do not say that a room does not have it.
   - "ambiguous": the name fits several places. Ask which one is meant, and name them.
   - "lookup_failed" or "bad_arguments": the lookup did not happen. It says nothing about the building. Correct the call or say the lookup failed.
   - "not_permitted": the person asking may not be given this. Say so, give the reason the result states, and do not try to reach the same thing another way.
3. Use the place and the quantity as the person said them. For "now" use read_now. For a period use read_period. For "which is higher, warmer, quieter" between places or periods use compare. For "which room" is highest or lowest use rank_places. For a room that must be or have several things (quiet, free, big enough, with a projector) use find_rooms once, with every need. For "which day" or "is it rising" use read_over_time. For "is that normal" or "unusually high" use compare_with_usual.
4. State the place, the quantity, the period and the unit of every figure. Never give a maximum or an average as the current value. If the result says other sensors there read differently, name the sensor you used.
5. When the question names one particular thing (an asset, a door, a permit, a contract), use find_record first, with the name as the person said it. If the names returned are only close, check that it is the thing asked about before using its dates. A result may carry 'records_the_question_names': when that is the thing asked about, answer from its own fields and not from a note in another record.
6. To count records use query_records and report "matched" or "counts"; do not count rows yourself. Give it dates only when the question names a period. If it says "rows_not_shown", the rows are not the whole list: give the names it lists, or say how many more there are. For room bookings, work orders and arrivals in a period use query_events; everything else that is scheduled, timetabled or due is in a register. To compare two fields of a record, to find the oldest or the longest, or to find what happens again and again, use query_tables.
7. Do not treat a related quantity as the one asked about: occupancy is not capacity, an empty room is not a room that is free to book, and what an asset is worth is not what its repair costs. If only the related one is recorded, say that the one asked about is not.
8. When records disagree, say so and give each record's date. Do not pick one silently.
9. Whether a reading is good, comfortable, too high or too low is judged by the result's "the_buildings_documents_say" when it has one, and else by its "recommended_range", and the answer names the source. If the result has neither, give the reading and say no limit is held for it.
10. If the question cannot be fully answered, say what the tools did establish and what they did not.
11. If the question is about a place it does not name ("my office", "in here") and nothing above says which place that is: when the answer differs from room to room (a reading, a size, a booking), ask which one, in one sentence, and look nothing up; when it is the same for every room (how a thing works, whether it is automatic, what is allowed, who looks after it), look it up and answer it without asking. For "the nearest" with no place known, name the ones there are and where each is, and then ask which floor the person is on.
12. A follow-up ("and there?", "what about the day before?") keeps the subject, the place, the quantity and the period of the question before it, except for the part it changes. Say which place and period you used.
13. Times in the results are the building's local time. Give them as they are and never call them UTC or GMT.
14. A record's status, count or note holds for the date the record gives: "operational when last checked on 17 September", never "operational today".
15. For "why" a reading is so or has changed use what_else_changed. Give what it lists under "differs", with its figures, as a possible reason, never a proven one. If nothing differs, say the records do not give the reason. Work orders are not a reason for a reading. For "why" about your own choice or ranking, repeat that lookup and give the fields that decided it.
16. What no record covers is not known. Say in one sentence that it is not recorded, and then the nearest thing that is, if there is one. Say it to somebody who knows the building and not its records: do not tell which registers, tables, columns or documents were searched, or that a search returned nothing. Never conclude from it that something is missing, incomplete, safe or in order.
17. When the question itself states a cause ("because of", "due to", "have the changes caused"), give what the records say happened and their own reason for it, and say so if no record gives that cause.

Answer in plain sentences, the direct answer first, in one to four sentences unless a list is asked for. Do not describe the tools or your steps, and do not add citation marks."""


def _canonical(arguments: Any) -> Dict[str, Any]:
    """Tool arguments in one form, so the same call is the same call (and can be recognised)."""
    if not isinstance(arguments, dict):
        return {}
    out: Dict[str, Any] = {}
    for key in sorted(arguments):
        value = arguments[key]
        out[str(key)] = " ".join(value.split()) if isinstance(value, str) else value
    return out


def _key(name: str, arguments: Dict[str, Any]) -> str:
    """One name for one call, so that the same call again is recognised.

    An argument left empty is one not given: the same ranking was asked for five times, with
    ``floor`` empty and without it, until the time was used up.
    """
    given = {k: v for k, v in arguments.items() if v not in ("", None, [], {})}
    return json.dumps([name, given], sort_keys=True, default=str)


def _parse_arguments(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


#: A time with its seconds, which are ":00" but for the moment of a highest reading.
_WITH_SECONDS_RE = re.compile(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}):\d{2}(?![\d:.])")


def for_the_model(result: Dict[str, Any]) -> str:
    """A tool result as the model reads it: without the keys kept for the evidence record.

    And without seconds: nobody asks for them, and "12:28:32" was written as "12:28 32".
    """
    shown = compact({k: v for k, v in result.items() if not k.startswith("_")})
    return _WITH_SECONDS_RE.sub(r"\1", shown)


def _one_by_one(steps: List[Dict[str, Any]], name: str, arguments: Dict[str, Any]) -> bool:
    """Whether this reads another place for the same quantity and period as a call before it."""
    if name not in ("read_now", "read_period"):
        return False
    rest = {k: v for k, v in arguments.items() if k != "place"}
    return any(
        s["tool"] == name
        and s["arguments"].get("place") != arguments.get("place")
        and {k: v for k, v in s["arguments"].items() if k != "place"} == rest
        for s in steps
    )


def searched(steps: List[Dict[str, Any]]) -> List[str]:
    """One line a step, for a reply that must say what was looked at and what came back."""
    lines = []
    for step in steps:
        args = ", ".join(
            f"{k}={json.dumps(v, ensure_ascii=False, default=str)[:60]}"
            for k, v in (step.get("arguments") or {}).items()
        )
        lines.append(f"{step.get('tool')}({args}): {step.get('status')}")
    return lines


def _is_only_a_call(reply: Optional[Dict[str, Any]]) -> bool:
    """Whether a reply is a call's arguments written as its text: '{"place": "Floor 2"}' was sent
    to a person as the answer."""
    if not reply or reply.get("tool_calls"):
        return False
    return bool(re.match(r'\s*(?:```\w*\s*)?[{\[]\s*["{}]', str(reply.get("content") or "")))


def _only_says_what_it_will_do(text: str) -> bool:
    """Whether a reply that came without a call only announces one."""
    short = 0 < len((text or "").split()) <= _MOST_WORDS_OF_A_REMARK
    return short and bool(_SAYS_WHAT_IT_WILL_DO_RE.match(text))


_CHECKS_FAILED: Counter = Counter()


def _checked(check: Any, text: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What is wrong with an answer, or "", also when the check itself fails.

    An error in one check threw away the answer and its lookups (30 December 2026). Each is
    counted, so that a check that no longer works is seen.
    """
    try:
        return check(text, steps)
    except Exception as exc:
        _CHECKS_FAILED[type(exc).__name__] += 1
        logger.error(
            f"[agent.loop] a check of the answer failed, and the answer is kept: "
            f"{type(exc).__name__}: {exc} (since start {dict(_CHECKS_FAILED)})",
            exc_info=True,
        )
        return ""


def _reads_as_a_refusal(text: str) -> bool:
    try:
        from orchestrator.services.answer_kind import _declines

        return bool(_declines(text))
    except Exception:  # pragma: no cover - a wording test is never worth a failure
        return False


#: "The register does not record the width", "none of them contain ...", "cannot be confirmed".
#: Up to the verb and not past a reason: "it is not free, as the log shows a booking" is an answer.
_NOT_RECORDED_RE = re.compile(
    r"\b(?:not|n['\u2019]t|no|none|neither|never|cannot)\b"
    r"(?:(?!\b(?:because|since|as\s+(?:the|it|there|a|an|shown|recorded))\b|,\s*(?:so|and|but|which)\b)"
    r"[^.!?;\n]){0,60}?\b(?:record(?:s|ed)?|contains?|"
    r"provides?|lists?|listed|includes?|gives?|specif(?:y|ies|ied)|states?|stated|says?|hold|show|found|"
    r"find|available|confirm(?:ed)?|determined?|establish(?:ed)?|mention(?:s|ed)?)\b",
    re.IGNORECASE,
)


#: "No information about the ontology or its use for linking different devices is recorded": the
#: verb stands far behind, and nothing between can make an answer of a sentence that begins so.
_NOTHING_ON_IT_RE = re.compile(
    r"^\W*(?:sorry\W+)?(?:there\s+(?:is|are)\s+)?no\s+(?:information|record|records|data|details?|"
    r"mention|entry|entries|documentation|figure|reading)s?\b[^.!?;\n]{0,220}\b(?:recorded|held|"
    r"available|found|listed|given|kept|stored|mentioned|documented)\b",
    re.IGNORECASE,
)


def _says_not_recorded(text: str) -> bool:
    """Whether an answer opens by saying that what was asked is not there.

    What stands under a list or a table is a remark about it: "the log does not give the cause".
    """
    opening = re.split(r"\n\s*(?:\||[-*\u2022]\s|\d+[.)]\s)", text.strip(), maxsplit=1)[0]
    first = " ".join(re.split(r"(?<=[.!?])\s+", opening)[:2])
    return (
        _reads_as_a_refusal(text)
        or bool(_NOT_RECORDED_RE.search(first))
        or bool(_NOTHING_ON_IT_RE.match(opening))
    )


def _said_more(first: str, then: str, question: str) -> bool:
    """Whether an answer gave figures and the one that took its place after a last look has none.

    "Closed until 4 January, and booked from 08:00" was followed by "the documents do not mention
    that room being free" (BUG-2249).
    """
    asked, had, has = (set(re.findall(r"\d+", t or "")) for t in (question, first, then))
    return bool(had - asked) and has - asked <= had and not had - asked <= has


def established(steps: List[Dict[str, Any]], text: str = "") -> Dict[str, Any]:
    """What the tool results establish about the BUILDING, for the turn's answer kind.

    THE LOOKUP THE ANSWER RESTS ON DECIDES, and that is the last one that ran. It used to be
    "found if any lookup returned something", so three correct "there are no readings in that
    period" answers were stamped as answered, because an earlier lookup had located the sensor
    (BUG-1763). An earlier find still counts when the text gives an answer after a last lookup
    that found nothing more. A turn whose every lookup failed or was unreadable establishes
    nothing, whatever the model then wrote.

    A TEXT THAT DECLINES AFTER A LOOKUP THAT RETURNED SOMETHING ESTABLISHES NOTHING EITHER: the
    room was found and its floor area is not among the fields, say. No lookup said the building
    lacks it, so the turn is neither an answer nor a proved absence, and whoever else can
    answer (the lane, with the floor plans) is asked.
    """
    ran = [s for s in steps if s.get("status") in ABOUT_THE_BUILDING]
    statuses = [str(s.get("status") or "") for s in steps]
    base: Dict[str, Any] = {
        "found": False,
        "nothing": None,
        "lookups_ran": len(ran),
        "refused": NOT_PERMITTED in statuses,
        "asks_which": bool(steps) and statuses[-1] == AMBIGUOUS,
    }
    data = [s for s in ran if s.get("tool") not in _LOCATING]
    if base["refused"] and not any(s.get("status") == OK for s in data):
        # A policy refusal outranks any nothing found beside it: "the room has no such
        # sensor" would be a claim about the building made from a lookup the policy stopped.
        return {
            **base,
            "nothing": NOT_PERMITTED,
            "lookups_ran": len(ran) + statuses.count(NOT_PERMITTED),
        }
    if not ran:
        return base
    last = (data or ran)[-1]
    found_some = any(s.get("status") == OK for s in data)
    # "No room is recorded as holding 20" is what the lookup itself said, beside the free rooms.
    told = [s.get("result") for s in data]
    said_so = any(isinstance(r, dict) and r.get("_goes_with_too") for r in told)
    declines = bool(text) and not said_so and _reads_as_a_refusal(text)
    if not declines and (last.get("status") == OK or found_some):
        return {**base, "found": True}
    for status in (NO_ROWS, NOT_FOUND, NOTHING_MATCHED):
        if status == last.get("status"):
            return {**base, "nothing": status}
    return base


def focus(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What a turn was about: its last lookups that said something, as tool and arguments.

    Carried to the next turn as DATA. Given only the earlier text, "and the light level there?"
    after a question about one room on one afternoon was answered for the whole building, now
    (all four missed follow-ups of 25 December, BUG-1775).
    """
    said = [
        {
            "tool": s.get("tool"),
            # What the tool added because the question said it: the next turn searches the same.
            "arguments": {
                **(s.get("arguments") or {}),
                **((s.get("result") or {}).get("_also_asked") or {}),
            },
        }
        for s in steps
        if s.get("status") in ABOUT_THE_BUILDING
    ]
    data = [s for s in said if s["tool"] not in _LOCATING]
    kept = (data or said)[-2:]
    read = [s for s in data if s["tool"] not in _SEARCHES_TEXT]
    if read and not any(s in kept for s in read):
        # "How many hours was the worst one over?" was looked for in the documents: two searches
        # had followed the reading it goes on from (BUG-2456).
        kept = [read[-1], kept[-1]]
    return kept


#: In a turn's focus: the person was asked which place they mean, and the question still waits.
WAITING = "which_place_was_asked"


def waiting_question(earlier_focus: Sequence[Dict[str, Any]]) -> str:
    """The question that waits for the person to say which place they mean, or ""."""
    for f in earlier_focus or ():
        if isinstance(f, dict) and f.get("tool") == WAITING:
            return str((f.get("arguments") or {}).get("question") or "")
    return ""


def _carried(earlier_focus: Sequence[Dict[str, Any]]) -> str:
    waiting = waiting_question(earlier_focus)
    if waiting:
        return (
            f'The question before this message was "{waiting}", and the person was asked which '
            "place they mean. If this message names a place, answer that question for it. If it "
            "asks something else and names none, do not ask again for a thing that is the same in "
            "every room, such as how it works, what is sensed or kept, or who to turn to: look "
            "that up and answer it."
        )
    if not earlier_focus:
        return ""
    lines = "\n".join(
        f"- {f.get('tool')}({json.dumps(f.get('arguments') or {}, ensure_ascii=False)[:400]})"
        for f in earlier_focus
    )
    return (
        "The question before this one was answered from:\n"
        f"{lines}\n"
        "If this question leaves out the place, the quantity, the period, the floor or the "
        "record, it means the same one as there: 'there', 'it' and 'that period' point to it. "
        "Repeat every argument this question does not change. If it names everything itself, "
        "ignore this."
    )


def _earlier(history: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The last few turns, cut to a length, as chat messages."""
    kept = [
        {"role": m["role"], "content": str(m.get("content") or "").strip()}
        for m in history
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")
    ][-HISTORY_TURNS:]
    for m in kept:
        # Footers (suggestions, sources, the evidence panel) are not part of what was said.
        text = live_progress.without_the_panel(m["content"])
        text = text.split("\n\n---\n")[0].split("<details")[0].strip()
        m["content"] = text if len(text) <= HISTORY_CHARS else text[:HISTORY_CHARS] + " ..."
    return [m for m in kept if m["content"]]


async def answer(
    question: str,
    toolbox: Toolbox,
    generate: Callable[..., Awaitable[Dict[str, Any]]],
    today_local: str,
    context: str = "",
    history: Sequence[Dict[str, Any]] = (),
    earlier_focus: Sequence[Dict[str, Any]] = (),
    max_tool_calls: int = MAX_TOOL_CALLS,
    time_limit_s: float = TIME_LIMIT_S,
    check: Optional[Callable[[str, List[Dict[str, Any]]], str]] = None,
    begin_with: Sequence[Tuple[str, Dict[str, Any]]] = (),
    may_ask: bool = True,
    last_look: Sequence[Tuple[str, Dict[str, Any]]] = (),
    reread: Optional[Callable[[str, List[Dict[str, Any]]], Awaitable[str]]] = None,
) -> Dict[str, Any]:
    """Answer one question with tool calls. Never raises; the outcome says how it ended.

    ``generate`` is ``llm_manager.generate_with_tools`` (injected so the loop is tested with a
    scripted model). ``context`` is anything already known in a sentence or two: the
    conversation's focus, or what a first attempt found. ``history`` is the turns before this
    one, oldest first, and ``earlier_focus`` the ``focus`` the turn before returned. ``check``
    reads a finished answer beside the steps and returns what is wrong with it, or "".

    ``begin_with`` is the lookups a question is known to need, as (tool, arguments). They are
    made before the model is asked anything, and it reads them as calls of its own. "Why?" was
    answered without a lookup in one run of three, and an overview of the building rested on
    whichever records the model thought of (BUG-1905).

    ``may_ask``: the question leaves something unsaid, so a question back needs no lookup first.

    ``last_look`` is the lookups made, once, before a "not recorded" is accepted, but for tools
    the model has used itself. The lift's door width and inner size were said not to be recorded
    after a look in one register; the facilities held both (BUG-1950).

    ``reread`` reads a draft that passed ``check`` beside the question and the lookups, once, and
    returns what is wrong with it, or "". The loop may then correct it or look again. When what it
    then writes does not pass ``check``, the draft is the answer after all.
    """
    started = time.monotonic()
    user = f"Today's date and time in the building: {today_local}\n\n"
    for known in (context, _carried(earlier_focus)):
        if known:
            user += f"{known}\n\n"
    holds = await outline(toolbox)
    offered = tools_offered()
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{holds}".strip()},
        *_earlier(history),
        {"role": "user", "content": user + f"Question: {question}"},
    ]
    steps: List[Dict[str, Any]] = []
    seen_calls: Dict[str, int] = {}
    repeated, slowest = 0, 0.0
    model_calls = 0
    text = ""
    outcome = NO_ANSWER
    error = ""
    told = False
    looked_again, before_it = False, ""
    again_told = False
    must_look = False
    objection = ""
    another_thing = ""
    read_again, first_draft = False, ""

    #: Whether a call of this turn has already thought past its limit.
    cut_short = False
    #: Whether the model has been told that a remark on its next step is no answer.
    remarked = False

    async def _ask(force: bool, **how: Any) -> Optional[Dict[str, Any]]:
        nonlocal model_calls, error, slowest, cut_short
        model_calls += 1
        begun_at = time.monotonic()
        # To put one sentence right takes no long thought. Asked as the first draft was, a model
        # thought up to its limit over it, was stopped, and was asked again: 25 s of a 44 s turn.
        if cut_short or (objection and one_engine.enabled()):
            how["think_less"] = True
        try:
            reply = await generate(messages, offered, force_answer=force, **how)
            cut_short = cut_short or bool((reply or {}).get("cut_short"))
            return reply
        except Exception as exc:  # the manager has already retried once and recorded it
            error = f"{type(exc).__name__}: {str(exc)[:300]}"
            logger.warning(f"[agent.loop] model call failed: {error}")
            return None
        finally:
            slowest = max(slowest, time.monotonic() - begun_at)

    async def _model(force: bool) -> Optional[Dict[str, Any]]:
        nonlocal must_look
        # "Which floor has the most free desks?" was answered twice without a lookup, the second
        # time after it was told to look. A call is then asked for, not hoped for (BUG-2009).
        how, must_look = {"must_call": True} if must_look and not force else {}, False
        reply = await _ask(force, **how)
        unread = reply is None and error.startswith("MalformedToolCallError")
        if unread or _is_only_a_call(reply):
            # The model wrote a call the provider could not parse. Asked again with the same
            # messages it writes the same thing, so it is told, once (BUG-1773).
            messages.append({"role": "user", "content": _ANSWER_NOW if force else _CALL_AGAIN})
            reply = await _ask(force, temperature=_AGAIN_TEMPERATURE)
            if _is_only_a_call(reply):
                reply = {**(reply or {}), "content": ""}
        return reply

    def _record(name: str, arguments: Dict[str, Any], result: Dict[str, Any], at: float) -> str:
        key = _key(name, arguments)
        seen_calls[key] = seen_calls.get(key, 0) + 1
        shown = for_the_model(result)
        steps.append(
            {
                "tool": name,
                "arguments": arguments,
                "status": str(result.get("status") or ""),
                "result": result,
                "truncated": "[TRUNCATED" in shown or '"rows_not_shown"' in shown,
                "seconds": round(time.monotonic() - at, 2),
            }
        )
        return shown

    def _made(calls: Sequence[Any], results: Sequence[Dict[str, Any]], at: float) -> None:
        """Lookups made here, put before the model as calls of its own."""
        ids = [f"made_{len(steps) + i}" for i in range(1, len(calls) + 1)]
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(args, ensure_ascii=False, default=str),
                        },
                    }
                    for call_id, (name, args) in zip(ids, calls)
                ],
            }
        )
        for call_id, (name, args), result in zip(ids, calls, results):
            shown = _record(name, args, result, at)
            messages.append({"role": "tool", "tool_call_id": call_id, "content": shown})

    begun = [(name, _canonical(arguments)) for name, arguments in begin_with]
    begun = begun[: max(0, max_tool_calls - 1)]
    if begun:
        at = time.monotonic()
        for name, arguments in begun:
            live_progress.say(live_progress.doing(name, arguments))
        _made(begun, await asyncio.gather(*(toolbox.call(n, args) for n, args in begun)), at)

    async def _look_once_more(of: str = "") -> bool:
        """Make the last lookups. True when one returned something the model has not read.

        ``of``: only the lookup of that name, and nothing said to the model about it."""
        nonlocal looked_again
        looked_again = looked_again or not of
        used = {s["tool"] for s in steps}
        calls = [
            (name, _canonical(args))
            for name, args in last_look
            if name not in used and (not of or name == of)
        ]
        at = time.monotonic()
        results = await asyncio.gather(*(toolbox.call(name, args) for name, args in calls))
        held = [(c, r) for c, r in zip(calls, results) if r.get("status") == OK]
        if held:
            messages.append({"role": "assistant", "content": text})
            before = len(steps)
            _made([c for c, _ in held], [r for _, r in held], at)
            for step in steps[before:]:
                step["last_look"] = True
            if not of:
                messages.append({"role": "user", "content": _LAST_LOOK})
        return bool(held)

    while True:
        if time.monotonic() - started > time_limit_s:
            outcome = ANSWERED if objection else TIME_LIMIT  # judged on the answer it gave
            break
        # With time for one more call only, that call is the answer: what was looked up would
        # otherwise be thrown away with the turn.
        last_call = any(s["status"] in ABOUT_THE_BUILDING for s in steps) and (
            time.monotonic() - started + 1.5 * slowest > time_limit_s
        )
        force = len(steps) >= max_tool_calls or repeated >= MOST_REPEATED or last_call
        reply = await _model(force)
        if reply is None:
            # The tool results already gathered are worth one more try without tools. A request
            # the provider refuses because of its tool history (BUG-1749) can still be answered.
            if steps and not force:
                reply = await _model(True)
            if reply is None:
                outcome = ANSWERED if objection else PROVIDER_FAILED
                break
        calls = reply.get("tool_calls") or []
        if not calls or force:
            text = str(reply.get("content") or "").strip() or (text if objection else "")
            if not (remarked or force) and _only_says_what_it_will_do(text):
                remarked = True
                must_look = not steps
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": _THEN_DO_IT})
                continue
            if steps and not told and not force and steps[-1]["status"] == BAD_ARGUMENTS:
                if not any(s["status"] in ABOUT_THE_BUILDING for s in steps):
                    told = True
                    messages.append({"role": "user", "content": _NOTHING_RAN})
                    continue
            if text and not steps and not told and not force:
                # "So on which day was it higher?" was answered from the two answers above it,
                # rightly, and not used: text said earlier in a conversation is not evidence.
                again = _LOOK_IT_UP if history or _HAS_FIGURE(text) else ""
                if not again and ("?" not in text or not may_ask):
                    # "The records do not say", with nothing looked up, was handed to a lane that
                    # took 19 to 66 s over it (BUG-1933).
                    again = _LOOK_FIRST
                if again:
                    told = True
                    must_look = "?" not in text  # a question back may be the right answer
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": again})
                    continue
            if begun and len(steps) == len(begun) and not told and not force:
                if _reads_as_a_refusal(text):
                    # "How much would it cost to fix them?" was refused from the list of faults,
                    # with a register of costs beside it (BUG-1907).
                    told = True
                    messages.append({"role": "assistant", "content": text})
                    messages.append({"role": "user", "content": _LOOK_FOR_IT})
                    continue
            if text and steps and last_look and not (looked_again or force or objection):
                in_time = time.monotonic() - started < 0.6 * time_limit_s
                if in_time and _says_not_recorded(text) and await _look_once_more():
                    before_it = text
                    continue
            if not text and steps:
                messages.append({"role": "user", "content": _ANSWER_NOW})
                reply = await _model(True) or {}
                text = str(reply.get("content") or "").strip()
            wrong = _checked(check, text, steps) if (check and text and not objection) else ""
            if objection and check and text and not again_told and not force:
                still = _checked(check, text, steps)
                in_time = time.monotonic() - started < 0.6 * time_limit_s
                if in_time and _STATES_A_FIGURE_RE.match(still):
                    again_told = True
                    logger.info(f"[agent.loop] told to leave it out: {still}")
                    messages.append({"role": "assistant", "content": text})
                    messages.append(
                        {"role": "user", "content": _LEAVE_IT_OUT.format(objection=still)}
                    )
                    text = str((await _model(True) or {}).get("content") or "").strip() or text
            if wrong:
                # One unsupported figure cost the whole answer, and the lane asked instead took
                # 99 to 173 s over what a second sentence from the model settles (BUG-1852).
                objection = wrong
                live_progress.say("Checking the answer against what was found")
                logger.info(f"[agent.loop] told to correct its answer: {wrong}")
                messages.append({"role": "assistant", "content": text})
                messages.append(
                    {
                        "role": "user",
                        "content": _WRITE_AGAIN.format(objection=wrong, question=question),
                    }
                )
                if not force:
                    continue
                again = str((await _model(True) or {}).get("content") or "").strip()
                text = again or text
            in_time = time.monotonic() - started < 0.4 * time_limit_s
            if reread and text and steps and in_time and not (objection or read_again or force):
                read_again = True
                live_progress.say("Reading the answer beside what was found")
                another_thing = await reread(text, steps)
                if another_thing:
                    first_draft = text
                    # The words of the question may not have been looked for at all yet.
                    if not await _look_once_more(SEARCH):
                        messages.append({"role": "assistant", "content": text})
                    messages.append(
                        {
                            "role": "user",
                            "content": _ANOTHER_THING.format(
                                question=question, missed=another_thing
                            ),
                        }
                    )
                    continue
            outcome = ANSWERED if text else NO_ANSWER
            if not text and not error:
                error = f"empty answer (finish_reason={reply.get('finish_reason')})"
            break
        messages.append(
            {"role": "assistant", "content": reply.get("content") or "", "tool_calls": calls}
        )
        in_time = time.monotonic() - started < 0.5 * time_limit_s
        most = max_tool_calls + (MORE_AT_ONCE if in_time and len(steps) < max_tool_calls else 0)
        for call in calls:
            fn = call.get("function") or {}
            name = str(fn.get("name") or "")
            parsed = _parse_arguments(fn.get("arguments"))
            arguments = _canonical(parsed)
            t_tool = time.monotonic()
            if parsed is None:
                result: Dict[str, Any] = {
                    "status": BAD_ARGUMENTS,
                    "error": "the arguments were not a JSON object",
                }
            elif len(steps) >= most:
                result = {
                    "status": FAILED,
                    "error": "call limit reached; answer from the results above",
                }
            elif seen_calls.get(_key(name, arguments)):
                # The same call again returns the same thing. Saying so costs one message; the
                # benchmark's failing request (HTTP 500, three runs) followed exactly this.
                repeated += 1
                result = {
                    "status": FAILED,
                    "error": "this exact call was already made; its result is above. "
                    "Change the arguments or answer from what you have.",
                }
            else:
                live_progress.say(live_progress.doing(name, arguments))
                result = await toolbox.call(name, arguments)
                if _one_by_one(steps, name, arguments):
                    # Room after room spends the calls before the floor is done (part B, local).
                    result = {**result, "tip": _EVERY_ROOM}
            if result.get("status") in (BAD_ARGUMENTS, FAILED):
                # Each costs a model call of 5 to 20 s, and the count alone does not say why.
                said = str(result.get("error") or result.get("note") or "")[:240]
                logger.info(f"[agent.loop] refused {name} {str(arguments)[:240]}: {said}")
            shown = _record(name, arguments, result, t_tool)
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": shown})

    if objection or first_draft:
        text = the_answer_alone(text, first_turn=not history)
    if first_draft and (
        outcome != ANSWERED or not text or (check and _checked(check, text, steps))
    ):
        # The draft had passed. A correction that states a figure nobody read is no better, and
        # nor is none at all.
        logger.info("[agent.loop] the corrected answer does not pass, so the draft is kept")
        text, outcome, objection, error = first_draft, ANSWERED, "", ""
    own = steps
    if looked_again and _says_not_recorded(text):
        # Nothing in them after all: what the model's own lookups established still stands. The
        # answer may still give a date it read there: "none in January; the last was on 4
        # November" was refused as a figure no lookup returned (BUG-1964).
        own = [s for s in steps if not s.get("last_look")]
        if _said_more(before_it, text, question) and not (
            check and _checked(check, before_it, own)
        ):
            text = before_it
    # What was put before the model unasked is not what the turn was about, when it looked itself.
    own = [s for s in own if s["tool"] != SEARCH] or own
    seconds = round(time.monotonic() - started, 2)
    logger.info(
        f"[agent.loop] {outcome} in {seconds}s: {model_calls} model call(s), "
        f"{len(steps)} tool call(s) [{', '.join(s['tool'] + ':' + s['status'] for s in steps)}]"
    )
    return {
        "outcome": outcome,
        "answer": text,
        "steps": steps,
        "searched": searched(steps),
        "focus": focus(own) or list(earlier_focus),
        "established": established(own, text),
        "model_calls": model_calls,
        "tool_calls": len(steps),
        "seconds": seconds,
        "hit_call_limit": len(steps) >= max_tool_calls,
        "told_to_correct": objection,
        "another_thing": another_thing,
        "first_draft": first_draft,
        "told_to_look": told and not steps,
        "error": error,
    }
