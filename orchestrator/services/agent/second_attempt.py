"""When a second attempt is made, and when its answer may replace the first.

Plan of 24 December 2026, W2. The keyed benchmark (bldg1, three runs) found the pipeline
leaving 15 or 16 of 50 answerable questions unanswered, and a tool-calling assistant answering
8 or 9 of those. It also found that assistant wrong on 7 of 50 where the pipeline was wrong on
1 or 2. So a second attempt is worth making and is not to be trusted on its own word:

WHEN     only when the first attempt DID NOT ANSWER and nothing on record establishes why
         (``answer_kind``: ``did_not_answer``, not established). A refusal that IS established
         (the place is not in the graph, the window is empty, a policy refused) is left alone:
         a second look at an established absence can only add a wrong answer.
HOW      ``loop.answer`` over the product's own tools, inside what is left of the request's
         deadline. A turn that would run past the deadline loses its first answer as well, so
         with too little time left no attempt is made.
WHETHER  its answer replaces the first only if every figure it states is in a tool result
         (the claim binder, over the tool results) and at least one lookup actually ran.
         Otherwise the first answer stands, with one sentence saying what else was looked at.

Everything is counted, because a part that fails open and is not counted is a part nobody can
say was working (`counts`).
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterator,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from shared.utils import get_logger

from . import abilities, another_period, by_meaning, closures, examples
from . import loop as agent_loop
from . import question_notes, reread
from .complete import (
    amount_given_as_a_load,
    a_record_of_another,
    called_well_or_ill_wrongly,
    current_though_old,
    ground_floor_taken_for_another,
    late_left_out,
    nearest_given_as_all,
    none_without_reading,
    only_how_many,
    part_given_as_whole,
    rooms_left_out,
    rows_left_out,
    state_left_out,
    usual_left_out,
)
from .held import in_words as held_in_words
from .held import measured as measured_here
from .toolbox import (
    AMBIGUOUS,
    NO_ROWS,
    NOT_FOUND,
    NOT_PERMITTED,
    NOTHING_MATCHED,
    OK,
    SEARCH,
    Toolbox,
    by_meaning_on,
)

logger = get_logger(__name__)

#: Seconds kept back from the request deadline for the rest of the response step.
_MARGIN_S = 25.0
#: Below this, a model call and a lookup cannot both fit; the attempt is not started.
_MIN_USEFUL_S = 40.0

_COUNTS: Dict[str, int] = {
    "wanted": 0,
    "skipped_no_time": 0,
    "ran": 0,
    "accepted_found": 0,
    "accepted_typed_nothing": 0,
    "accepted_asks_which": 0,
    "kept_first_nothing_found": 0,
    "rejected_unbound_figure": 0,
    "refused_by_policy": 0,
    "no_answer": 0,
    "provider_failed": 0,
    "time_limit": 0,
    "error": 0,
    "rejected_name_not_found": 0,
    "sentence_left_out": 0,
    "told_to_correct": 0,
    "corrected": 0,
    "read_again": 0,
    "answered_after_that": 0,
}


def counts() -> Dict[str, int]:
    """How often a second attempt was wanted, ran, and ended each way, since start."""
    return dict(_COUNTS)


def enabled() -> bool:
    """Whether a second attempt may be made at all (``SECOND_ATTEMPT_ENABLED``)."""
    try:
        from shared.config import settings

        return bool(getattr(settings, "SECOND_ATTEMPT_ENABLED", False))
    except Exception:  # pragma: no cover - a module loaded without the settings keeps it off
        return False


#: The lanes whose job is to answer a question from the building's data. A second attempt is a
#: LOOKUP, so it is made only for these. Listed, not derived: every other lane either declines
#: on purpose (privacy, control, scope), takes a report, asks back, or produces something a
#: lookup cannot (a file, a chart, a forecast, a verdict against a standard), and a new lane
#: should have to be put here deliberately.
ELIGIBLE_LANES = frozenset(
    {
        "sensor_data",
        "analytics",
        "compare",
        "anomaly",
        "metadata",
        "discovery",
        "register",
        "events",
        "capability",
        "spatial_query",
        "observability",
        "asset_state",
    }
)

#: Lane results that mean a rule, not a lookup, decided this turn.
_REFUSAL_KEYS = ("privacy_refusal_result", "control_result", "report_intake_result")


def refused_by_a_rule(bus: Optional[Dict[str, Any]]) -> str:
    """Why a rule decided this turn, or "" when none did.

    A turn a privacy class, an access policy or an action rule refused is NEVER looked at
    again: the refusal is the answer, and a second attempt reading the stores directly would
    be a way round it. Read from what the turn recorded, never from the answer's wording.
    """
    results = bus if isinstance(bus, dict) else {}
    for key in _REFUSAL_KEYS:
        if results.get(key):
            return f"the turn was decided by {key}"
    decision = results.get("disclosure_decision")
    if isinstance(decision, dict) and decision.get("refused"):
        return "a disclosure policy refused"
    if results.get("applied_policies"):
        return "an access policy was applied to this turn"
    for key, value in results.items():
        if key.endswith("_result") and isinstance(value, dict) and value.get("denied_by_policy"):
            return f"an access policy refused the {key[: -len('_result')]} lane"
    return ""


def wanted(
    kind: Optional[Dict[str, Any]], bus: Optional[Dict[str, Any]], lane: str = ""
) -> Tuple[bool, str]:
    """(make a second attempt, why or why not) from the turn's stamped answer kind and lane."""
    if not isinstance(kind, dict) or not kind.get("kind"):
        return False, "the turn was not classified"
    if isinstance(bus, dict) and bus.get("cache_hit"):
        return False, "the answer was replayed from the cache"
    if isinstance(bus, dict) and (bus.get("agent_first_result") or {}).get("ran"):
        return False, "the loop was asked first and has already looked"
    if kind.get("kind") != "did_not_answer":
        return False, f"the first attempt's answer is of kind {kind.get('kind')}"
    if kind.get("established"):
        return False, "the first attempt's refusal is established"
    rule = refused_by_a_rule(bus)
    if rule:
        return False, rule
    if str(lane or "") not in ELIGIBLE_LANES:
        return False, f"the {lane or 'unnamed'} lane does not answer by lookup"
    return True, str(kind.get("why") or "the first attempt did not answer")


def seconds_left(bus: Optional[Dict[str, Any]], deadline_s: float) -> float:
    """What is left of the request's deadline, from the stage times the turn recorded."""
    spent_ms = 0.0
    for entry in (bus or {}).get("lane_outcomes") or []:
        if isinstance(entry, dict) and isinstance(entry.get("duration_ms"), (int, float)):
            spent_ms += float(entry["duration_ms"])
    return float(deadline_s) - spent_ms / 1000.0 - _MARGIN_S


#: A thousands gap written as a thin or no-break space ("45 288"), which reads as two figures.
_THIN_GAP_RE = re.compile("(?<=[0-9])[\u00a0\u2009\u202f](?=[0-9]{3}(?![0-9]))")
#: A telephone number, however its groups are spaced. It is one name and not three figures: with
#: thin spaces the recorded emergency number was read as a figure no lookup gave, and the answer
#: was sent back to have it taken out.
_PHONE_RE = re.compile(
    "(?<![0-9.,:/-])(?:[+][0-9]{1,3}|0)(?:[ \u00a0\u2009\u202f()\u2010\u2011-]*[0-9]){7,12}(?![0-9:/])"
)
_CLOCK_RE = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)|\b(\d{1,2}):(\d{2})(?::\d{2})?\b", re.I
)
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")
#: The T of a written moment ("2026-08-11T14:55"), which hides its hour from a word boundary.
_ISO_T_RE = re.compile(r"(?<=\d)T(?=\d{2}:)")


#: A moment as a store writes it: "2026-09-17T13:19:01", with any of the dashes a model uses.
_STORE_MOMENT_RE = re.compile(
    r"(?<!\d)(\d{4}([-\u2010\u2011])\d{2}\2\d{2})T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z?)(?![\d:])"
)


def moments_in_words(text: str) -> str:
    """ "2026-09-17T13:19:01" as a person writes it: "2026-09-17 13:19"."""
    return _STORE_MOMENT_RE.sub(
        lambda m: f"{m.group(1)} {m.group(3)}" + (" UTC" if m.group(4) else ""), text or ""
    )


def _phones_in(text: str) -> Set[str]:
    """The telephone numbers a text gives, as their digits."""
    return {re.sub(r"\D", "", m.group(0)) for m in _PHONE_RE.finditer(text or "")}


def _without_known_phones(answer: str, known: Set[str]) -> str:
    """The answer without the telephone numbers its question or its lookups gave."""

    def one(m: "re.Match[str]") -> str:
        return "that number" if re.sub(r"\D", "", m.group(0)) in known else m.group(0)

    return _PHONE_RE.sub(one, answer or "") if known else answer


def _said_before(text: str, on_24h: bool = False) -> Tuple[Set[float], Set[int]]:
    """The figures and the clock times (as minutes) a text states.

    A person's "2:55" is either half of the day. ``on_24h`` says the text writes 14:55 for the
    afternoon, as lookups and their arguments do, and then "2:55" is the night.
    """
    plain = _ISO_T_RE.sub(" ", _THIN_GAP_RE.sub("", text or "").replace(",", ""))
    clocks: Set[int] = set()
    for m in _CLOCK_RE.finditer(plain):
        hour = int(m.group(1) or m.group(4))
        minute = int(m.group(2) or m.group(5) or 0)
        half = (m.group(3) or "").lower().replace(".", "")
        if half:
            hour = hour % 12 + (12 if half == "pm" else 0)
        clocks.add(hour * 60 + minute)
        if not half and not on_24h:
            clocks.add((hour % 12) * 60 + minute)  # "1:00" said of "13:00", and the reverse
            clocks.add((hour % 12 + 12) * 60 + minute)
    return {abs(float(n)) for n in _NUMBER_RE.findall(plain)}, clocks


def without_the_question(text: str, question: str) -> str:
    """The answer without the person's own question written above it."""
    first, _, rest = (text or "").strip().partition("\n")

    def words(of: str) -> List[str]:
        return re.findall(r"\w+", of.lower())

    return rest.strip() if rest.strip() and words(first) == words(question) else text


_SAID_HALF_RE = re.compile(r"\b(\d{1,2}):(\d{2})(\s*)([ap])(\.?m\b\.?)", re.IGNORECASE)


_MONTH_SHORT = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_A_WHOLE_DATE = (
    r"(?P<iso>\d{4}[\u2010-\u2015-]\d{2}[\u2010-\u2015-]\d{2})|"
    rf"(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<month>{'|'.join(m.title() for m in _MONTH_SHORT)})"
    r"[a-z]*\.?,?\s+(?P<year>(?:19|20)\d\d)"
)
_WEEKDAY_OF_RE = re.compile(
    rf"\b(?P<said>{'|'.join(_WEEKDAYS)})(?P<gap>,?\s+(?:the\s+)?)(?P<date>{_A_WHOLE_DATE})\b"
)


def with_the_right_weekday(text: str) -> str:
    """The answer with the weekday that its dates fall on.

    A date is checked against what the lookups gave and the word before it was not: the water of
    "Saturday 13 December 2026" was that of a Sunday.
    """

    def right(m: "re.Match[str]") -> str:
        iso = re.sub("[\u2010-\u2015]", "-", m.group("iso") or "")
        if not iso:
            month = _MONTH_SHORT.index(m.group("month").lower()) + 1
            iso = f"{m.group('year')}-{month:02d}-{int(m.group('day')):02d}"
        day = _as_day(iso)
        return f"{_WEEKDAYS[day.weekday()]}{m.group('gap')}{m.group('date')}" if day else m.group(0)

    return _WEEKDAY_OF_RE.sub(right, text or "")


_A_VERDICT_RE = re.compile(
    r"\b(?:is|are|be|being|was)\s+(?:not\s+|therefore\s+|also\s+|currently\s+)*(?:fully\s+|legally\s+)?"
    r"(?:non-?\s?)?complian(?:t|ce)\b|\b(?:does|do)\s+not\s+(?:fully\s+)?(?:meet|comply)\b|"
    r"\b(?:into|full|regulatory)\s+(?:\w+\s+)?compliance\b|\b(?:certif\w+)\b",
    re.IGNORECASE,
)
_NO_VERDICT = (
    "No record here certifies that a regulation is met or broken, so I can't say yes or no. What "
    "the records do show is what has been checked and what is overdue."
)


def without_a_verdict_in_law(question: str, text: str) -> str:
    """An answer to "is the building compliant with every regulation?" without the yes or no.

    Told so beforehand, it still began with "the building is not fully compliant".
    """
    if not question_notes.asks_for_a_verdict_in_law(question):
        return text
    kept = []
    for line in (text or "").split("\n"):
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z])", line)
        good = [p for p in parts if not _A_VERDICT_RE.search(p)]
        if good and re.fullmatch(r"\W*(?:yes|no)\W*", good[0], re.IGNORECASE):
            good = good[1:]
        if good or not line.strip():
            kept.append(" ".join(good))
    rest = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return f"{_NO_VERDICT}\n\n{rest}".strip()


def in_the_right_half(text: str, question: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The answer with "12:03 am" as "12:03 pm" where the lookups give 12:03 and never 00:03.

    The check on figures takes a time without its half, so an answer about noon gave its
    highest reading "at 12:03 am" (BUG-2209). A time that was asked with, looked up or returned
    is left as it stands.
    """
    held = json.dumps(
        [[s.get("arguments") or {}, s.get("result") or {}] for s in steps],
        default=str,
        ensure_ascii=False,
    )
    given = _said_before(held, on_24h=True)[1] | _said_before(question)[1]

    def put_right(m: "re.Match[str]") -> str:
        hour, minute, half = int(m.group(1)), int(m.group(2)), m.group(4)
        if not 1 <= hour <= 12:
            return m.group(0)
        said = (hour % 12 + (12 if half.lower() == "p" else 0)) * 60 + minute
        if said in given or (said + 720) % 1440 not in given:
            return m.group(0)
        other = {"a": "p", "p": "a", "A": "P", "P": "A"}[half]
        return f"{m.group(1)}:{m.group(2)}{m.group(3)}{other}{m.group(5)}"

    return _SAID_HALF_RE.sub(put_right, text or "")


_SIGNS = {"GBP": "\u00a3", "EUR": "\u20ac", "USD": "$", "JPY": "\u00a5", "CNY": "\u00a5", "INR": "\u20b9",
          "KRW": "\u20a9"}  # fmt: skip
_A_SIGN_RE = re.compile(r"[$\u00a3\u20ac\u00a5\u20b9\u20a9]\s?(?=\d)")


def in_its_currency(text: str, question: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The answer with its amounts in the currency the lookups gave them in (BUG-2218)."""
    held = {str((s.get("result") or {}).get("amounts_are_in") or "") for s in steps} - {""}
    if len(held) != 1:
        return text
    code = held.pop()
    given = json.dumps([s.get("result") for s in steps], default=str, ensure_ascii=False)
    sign = _SIGNS.get(code, f"{code} " if re.fullmatch(r"[A-Z]{3}", code) else "")

    def put_right(m: "re.Match[str]") -> str:
        one = m.group(0).strip()
        return m.group(0) if one in question or f"{one}" in given else sign

    return _A_SIGN_RE.sub(put_right, text or "")


#: "Parking is free to use", from a record that says no charge is recorded and none may be assumed.
_FOR_NOTHING_RE = re.compile(
    r"\b(?:free\s+(?:to\s+use|of\s+charge|parking|for\s+(?:everyone|all|staff|students|visitors))|"
    r"(?:is|are|it['\u2019]s)\s+(?:completely\s+|entirely\s+)?free(?=\s*[.,;!]|\s*$)|for\s+free|at\s+no\s+(?:cost|"
    r"charge)|no\s+charge(?!\s+is\s+recorded)|costs?\s+nothing)\b",
    re.IGNORECASE | re.MULTILINE,
)
_A_PRICE_RE = re.compile(
    r"\b(?:park\w*|charges?|costs?|price|pay|fee|ticket|hire|print\w*)\b", re.I
)


def said_to_be_free(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """A claim that something costs nothing which no lookup makes, in words, or "" (BUG-2219)."""
    said = _FOR_NOTHING_RE.search(answer or "")
    if not said:
        return ""
    begins = (answer or "").rfind(".", 0, said.start()) + 1
    if not _A_PRICE_RE.search((answer or "")[begins : said.end() + 60]):
        return ""  # "Room 7.31 is free at 10": nobody is in it
    given = json.dumps([s.get("result") for s in steps], default=str, ensure_ascii=False)
    if _FOR_NOTHING_RE.search(given):
        return ""
    return (
        f"it says '{said.group(0)}', and no result above says that it costs nothing. Say what is "
        "recorded of the charge, or that none is recorded, which does not make it free"
    )


#: Two times that share one "pm": "1-5 pm", "from 1 to 5 pm".
_CLOCK_RANGE_RE = re.compile(
    r"\b(\d{1,2}(?::\d{2})?)(\s*(?:-|\u2010|\u2011|\u2013|\u2014|to|and|until)\s*)"
    r"(\d{1,2}(?::\d{2})?)\s*(am|pm|a\.m\.|p\.m\.)",
    re.I,
)


_IN_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
#: A day said without its year: "24 Dec", "January 4th".
_DAY_ALONE_RE = re.compile(
    rf"\b(?:(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_IN_MONTH}|{_IN_MONTH}\s+(\d{{1,2}})"
    r"(?:st|nd|rd|th)?)\b(?!,?\s+(?:19|20)\d\d)",
    re.IGNORECASE,
)


#: "on 4, 6, 7, 8 and 9 January": several days that share one month.
_ONE_DAY = r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\s+)?\d{1,2}(?:st|nd|rd|th)?"
_DAY_LIST_RE = re.compile(
    rf"\b(?P<days>{_ONE_DAY}(?:(?:\s*,\s*(?:and\s+)?|\s+(?:and|&)\s+){_ONE_DAY})+)"
    rf"\s+(?:of\s+)?{_IN_MONTH}"
    r"(?:,?\s+(?:19|20)\d\d)?",
    re.IGNORECASE,
)


def _without_known_days(text: str, days: Set[str]) -> str:
    """The answer without the days it says without their year, when a lookup gave that date.

    "Closed 24 Dec 17:00 to 4 Jan" was sent back for stating 24, beside a result that holds
    2026-12-24 17:00.
    """
    held = {(int(d[8:10]), int(d[5:7])) for d in days if len(d) >= 10}

    def one(m: "re.Match[str]") -> str:
        day, month = int(m.group(1) or m.group(4)), (m.group(2) or m.group(3)).lower()[:3]
        return "that day" if (day, _MONTH_SHORT.index(month) + 1) in held else m.group(0)

    def several(m: "re.Match[str]") -> str:
        month = _MONTH_SHORT.index(m.group(2).lower()[:3]) + 1
        said = [int(d) for d in re.findall(r"\d{1,2}", m.group("days"))]
        return "those days" if all((d, month) in held for d in said) else m.group(0)

    return _DAY_ALONE_RE.sub(one, _DAY_LIST_RE.sub(several, text or "")) if held else text


def _without_known_times(text: str, clocks: Set[int]) -> str:
    """The answer without the times of day its question or its lookups gave.

    The binder reads "between 1 pm and 5 pm" as the figures 1 and 5. A question that names its
    hours gives both; a follow-up ("I meant Room 3.56") does not, and its answer was handed to
    the lane for stating the period it had looked up.
    """

    def shared(m: "re.Match[str]") -> str:
        return f"{m.group(1)} {m.group(4)}{m.group(2)}{m.group(3)} {m.group(4)}"

    def known(m: "re.Match[str]") -> str:
        return "that time" if _said_before(m.group(0))[1] & clocks else m.group(0)

    spread = _CLOCK_RANGE_RE.sub(shared, text)
    # "from 11 to 2 pm" is 11 am: the shared reading is used only when both ends are known.
    if all(_said_before(m.group(0))[1] & clocks for m in _CLOCK_RE.finditer(spread)):
        text = spread
    return _CLOCK_RE.sub(known, text)


def _repeats(raw: str, figures: Set[float], clocks: Set[int]) -> bool:
    """Whether a claimed figure only repeats one that was asked with."""
    _, times = _said_before(raw)
    if times:
        return bool(times & clocks)
    numbers = [abs(float(n)) for n in _NUMBER_RE.findall(raw.replace(",", ""))]
    return bool(numbers) and all(n in figures for n in numbers)


#: "20.0-26.0 °C", with any dash: a range, whose second figure was read as minus 26. Not a
#: date, a time, a code or a room number, which hold more on either side. The unit may stand
#: twice: "30 % - 60 %" was sent back as a figure of -60 % and cost the answer.
_SPAN_RE = re.compile(
    r"(?<![\w.:/\-\u2010-\u2015\u2212])(\d+(?:\.\d+)?)"
    r"(\s?(?:%|\u00b0\s?[CF]?|ppm|dB|lux|kWh|kW|W|m\u00b2|m))?\s?[\-\u2010-\u2015\u2212]\s?"
    r"(\d+(?:\.\d+)?)(?![\w:/\-\u2010-\u2015\u2212]|\.\d)"
)
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
#: "180", said by a field whose name says what it counts: inspectionIntervalDays.
_INTERVAL_FIELD_RE = re.compile(r"(day|week|month|year)s?(?![a-z])", re.IGNORECASE)
_COUNT_OF_DAYS_RE = re.compile(r"^(\d+)[\s-]*(day|week)s?$", re.IGNORECASE)
_LIST_LINE_RE = re.compile(r"(?m)^\s*(?:[-*\u2022]|\d+[.)])\s+\S")
_TABLE_LINE_RE = re.compile(r"(?m)^\s*\|(?!\s*:?-{2,}).*\|\s*$")


def _ranges_in_words(text: str) -> str:
    """ "20.0-26.0" as "20.0 to 26.0"; a year and month ("2026-12") is left as it is."""

    def spelt(m: "re.Match[str]") -> str:
        first, unit, second = m.group(1), m.group(2) or "", m.group(3)
        if re.fullmatch(r"(?:19|20)\d\d", first) and re.fullmatch(r"0\d|1[0-2]", second):
            return m.group(0)
        return f"{first}{unit} to {second}"

    return _SPAN_RE.sub(spelt, text)


def _dates_in(text: str) -> Set[str]:
    """The whole dates a text states, as YYYY-MM-DD."""
    from orchestrator.services import claim_binder as cb

    return {c.iso_date for c in cb.extract_claims(text or "") if c.iso_date} | {
        m.group(0) for m in _ISO_DATE_RE.finditer(text or "")
    }


def _as_day(iso: str) -> Optional[date]:
    try:
        return date.fromisoformat(iso)
    except ValueError:
        return None


def _fields(value: Any) -> Iterator[Tuple[str, Any]]:
    """Every (field, plain value) of a lookup's result, however deep."""
    if isinstance(value, dict):
        for key, held in value.items():
            if isinstance(held, (dict, list)):
                yield from _fields(held)
            else:
                yield str(key), held
    elif isinstance(value, list):
        for held in value:
            yield from _fields(held)


def _names_in_keys(value: Any) -> Iterator[str]:
    """What a result names in its keys: the "Floor 5" of {"Floor 5": 70}."""
    if isinstance(value, dict):
        for key, held in value.items():
            if re.search(r"\d", str(key)):
                yield str(key)
            yield from _names_in_keys(held)
    elif isinstance(value, list):
        for held in value:
            yield from _names_in_keys(held)


def _part_of_a_name(raw: str, sentence: str, names: Set[str]) -> bool:
    """Whether a figure is the 5 of a "Floor 5" that a lookup counted by."""
    said = f" {sentence.lower()} "
    return any(
        raw.strip() in re.findall(r"\d+(?:\.\d+)?", name)
        and re.search(rf"(?<![\w.]){re.escape(name)}(?![\w.]*\d)", said)
        for name in names
    )


def _in_a_name_given(raw: str, answer: str, given: str) -> bool:
    """Whether a figure is the 7 of a "CIBSE LG 7" that a lookup returned, wherever it stands.

    A standard's own number was read as a figure no lookup gave: the answer was sent back twice,
    took 20 s instead of 3, and came out citing "CIBSE LG and the SLL Code" (BUG-2207).
    """
    figure = re.escape(raw.strip())
    said = [m.start() for m in re.finditer(rf"(?<![\w.,:]){figure}(?![\w%\u00b0]|[.,:]\d)", answer)]
    names = [
        (m.start("n"), " ".join(m.group(0).split()))
        for m in re.finditer(rf"\b[A-Z][\w&-]*\s+(?P<n>{figure})(?![\w%\u00b0]|[.,:]\d)", answer)
    ]
    held = " ".join(given.split())
    kept = {at for at, name in names if re.search(rf"\b{re.escape(name)}(?![\w.])", held)}
    return bool(said) and set(said) <= kept


def _counted_on(iso: str, rows: List[Dict[str, Any]]) -> bool:
    """Whether a date is a recorded date and a recorded interval: last visited, plus 180 days.

    Asked if a lift inspection was overdue, the model added 180 days to 16 June, got 16
    December, and called it due on a day no record gives (it is the 13th).
    """
    day = _as_day(iso)
    if day is None:
        return False
    spans: Set[Tuple[int, str]] = set()
    held: Set[date] = set()
    for field, value in _fields(rows):
        unit = _INTERVAL_FIELD_RE.search(field)
        if unit and re.fullmatch(r"\d{1,4}", str(value).strip()):
            spans.add((int(str(value)), unit.group(1).lower()))
        held |= {d for d in map(_as_day, _dates_in(str(value))) if d}
    for start in held:
        for many, unit in spans:
            if unit in ("day", "week"):
                if start + timedelta(days=many * (7 if unit == "week" else 1)) == day:
                    return True
                continue
            months = many * (12 if unit == "year" else 1)
            if start.day == day.day and (day.year - start.year) * 12 + day.month - start.month == (
                months
            ):
                return True
    return False


def _between_dates(raw: str, days: Set[str]) -> bool:
    """Whether "9 days" is the time between two of the dates the answer rests on."""
    said = _COUNT_OF_DAYS_RE.match(raw.strip())
    if not said:
        return False
    many = int(said.group(1)) * (7 if said.group(2).lower() == "week" else 1)
    known = sorted(d for d in map(_as_day, days) if d)
    return any((b - a).days == many for i, a in enumerate(known) for b in known[i + 1 :])


def _counts_its_own_list(raw: str, answer: str) -> bool:
    """Whether a figure is the number of rows the answer itself lists ("the ten rooms are")."""
    if not re.fullmatch(r"\d{1,2}", raw.strip()):
        return False
    rows = len(_TABLE_LINE_RE.findall(answer))
    return int(raw) >= 2 and int(raw) in (len(_LIST_LINE_RE.findall(answer)), rows - 1)


_MORE_RE = re.compile(
    r"\b(?:more|higher|greater|increase\w*|rise|rose|up|above|over|warmer)\b", re.I
)
_LESS_RE = re.compile(
    r"\b(?:less|lower|fewer|decrease\w*|drop\w*|fell|fall|down|below|under|cooler|reduc\w+|sav\w+)\b",
    re.I,
)


def _part_totals(rows: Any) -> Set[float]:
    """The totals in the results that a lookup says cover only a part of their period."""
    found: Set[float] = set()
    if isinstance(rows, dict):
        if rows.get("total_covers") and isinstance(rows.get("total"), (int, float)):
            found.add(abs(float(rows["total"])))
        rows = list(rows.values())
    if isinstance(rows, list):
        for held in rows:
            found |= _part_totals(held)
    return found


def _worked_out(claim: Any, held: Sequence[Any], part: Set[float] = frozenset()) -> bool:
    """Whether a figure follows from two the answer gives beside it, each of them supported.

    "Last week was 16,198 kWh, 7,675 more than the 8,523 of the week before (90 %)" was refused
    and cost 160 s (BUG-1879): one of the two was the answer before's, so the binder, which
    reads this turn's rows, had only one of them. The reader has both and can check the sum. A
    percentage must be of the right one: more is of the smaller figure, less is of the larger.
    ``part``: only what follows from one of these figures counts.
    """
    value = abs(claim.value) if claim.value is not None else 0.0
    if value < 10 and not claim.decimals:
        return False  # a small whole number falls out of some pair by chance
    unit, near = str(claim.unit or "").lower(), str(claim.sentence)
    percent = unit in ("%", "percent", "percentage") or str(claim.raw).strip().endswith("%")
    slack = 0.5 * 10 ** -int(claim.decimals or 0) + 1e-6
    more, less = bool(_MORE_RE.search(near)), bool(_LESS_RE.search(near))
    for one in held:
        for other in held:
            a, b = abs(one.value), abs(other.value)
            if a <= b or not b or (part and not {a, b} & part):
                continue
            if not percent:
                units = {str(c.unit or "").lower() for c in (one, other)}
                if len(units) == 1 and unit in (*units, "") and abs(a - b - value) <= slack:
                    return True
                continue
            of = (
                [a - b, b] if more or not less else None,
                [a - b, a] if less or not more else None,
            )
            if any(x and abs(100 * x[0] / x[1] - value) <= slack for x in of):
                return True
    return False


def _today() -> str:
    from orchestrator.services.requested_interval import building_local_now

    return building_local_now().strftime("%Y-%m-%d")


def _left_out(result: Dict[str, Any]) -> List[str]:
    """How many rows of a result the model was told are not shown."""
    if not any(k in result for k in ("rows", "places")):
        return []
    return re.findall(r'"rows_not_shown": (\d+)', agent_loop.for_the_model(result))


#: "on floors 2, 3 and 4", "levels 1 to 3", "Floor2", "on_floor": 2. The binder reads the first of
#: a list as a figure of its own, and an answer that repeated the record's very words was refused
#: (BUG-1971).
_FLOORS_SAID_RE = re.compile(
    r"(?:floors?|levels?)[\s\"':_]{0,4}(\d{1,2}(?:(?:\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or|to)\s+|\s*[-\u2013&]\s*)"
    r"(?:floors?\s+|levels?\s+)?\d{1,2}(?!\d|[.:]\d))*)(?!\d|[.:]\d)",
    re.IGNORECASE,
)


def _floors_in(text: str) -> Set[str]:
    """The floor numbers a text names, each floor of a range with them."""
    found: Set[str] = set()
    for said in _FLOORS_SAID_RE.findall(text or ""):
        found |= set(re.findall(r"\d+", said))
        for low, high in re.findall(r"(\d+)\s*(?:to|-|\u2013)\s*(\d+)", said):
            found |= {str(n) for n in range(int(low), min(int(high), int(low) + 60) + 1)}
    return found


#: "From 21 December 00:00 to 27 December 23:59" states two days and no reading.
_ENDS_OF_A_DAY = frozenset({"00:00", "23:59", "24:00", "00:00:00", "23:59:59"})


def bind(
    answer: str,
    steps: List[Dict[str, Any]],
    question: str,
    stated: str = "",
    today: str = "",
) -> Dict[str, Any]:
    """Which of the answer's figures the tool results hold. Never raises.

    The claim binder is run over the tool results exactly as it is run over a lane's rows. It
    is told nothing of the tools: a figure either appears in something a lookup returned (or
    follows from it by arithmetic the binder recognises) or it does not.
    """
    try:
        from orchestrator.services import claim_binder as cb

        rows = [s.get("result") for s in steps if isinstance(s.get("result"), dict)]
        # "62 more are not listed": the model was given that number with the shortened list.
        rows += [{"rows_not_shown": int(n)} for r in rows for n in _left_out(r)]
        results = {"sql_result": {"success": True, "rows": rows}}
        named = {k.lower() for k in _names_in_keys(rows)}
        # {"Thursday 2027-01-07": "08:00 to 18:00"}: a day a result lists by is a day it gives.
        listed_days = {m.group(0) for k in named for m in _ISO_DATE_RE.finditer(k)}
        # A FIGURE THE ANSWER REPEATS FROM THE QUESTION IS NOT A CLAIM. Measured on 62 answers,
        # the check without this rejected nine, all of them correct: eight restated the
        # question's own times or limit ("above 25.5 °C", "from 1 pm to 5 pm") and one wrote a
        # count with a thin space (BUG-1762). The arguments of the lookups count as asked too:
        # they are the question's period in another form.
        # So do the ranges the person has saved ("within your 22 to 24 °C"): ``stated``.
        figures, clocks = _said_before(f"{question}\n{stated}")
        # Not escaped: a dash written as \u2013 joins the hour after it ("08:00\u201316:30").
        put = " ".join(
            json.dumps(s.get("arguments") or {}, default=str, ensure_ascii=False) for s in steps
        )
        put_figures, put_clocks = _said_before(put, on_24h=True)
        # A lookup writes 14:55:13 and an answer says "2:55 pm": the same time, which the
        # binder compares as text. Only the TIMES of the results are read here; their other
        # figures are the binder's business.
        clocks |= (
            put_clocks
            | _said_before(json.dumps(rows, default=str, ensure_ascii=False), on_24h=True)[1]
        )
        figures |= put_figures
        # A DATE IS ONE FIGURE. Compared by its parts, an invented 2026-12-16 passed because
        # 2026, 12 and 16 each stood somewhere in the question or the answer before (BUG-1865).
        asked_days = _dates_in(f"{question}\n{stated}\n{put}") | {today or _today()}
        said_days = _dates_in(answer) | {today or _today()}
        given = json.dumps(rows, default=str, ensure_ascii=False)
        # "2026-09-17T13:19:01", copied from a row, was read as the times 19:01 and sent back
        # twice for a 19 that no lookup gave: 106 s for a list of alarms.
        answer = moments_in_words(answer or "")
        answer = _without_known_phones(answer, _phones_in(f"{question}\n{stated}\n{given}"))
        answer = _without_known_days(
            answer, asked_days | {m.group(0) for m in _ISO_DATE_RE.finditer(given)}
        )
        answer = _ranges_in_words(answer)

        floors = _floors_in(json.dumps(rows, default=str, ensure_ascii=False))

        def allowed(claim: Any) -> bool:
            raw = str(claim.raw)
            if raw.strip() in _ENDS_OF_A_DAY:
                return True
            if claim.iso_date:
                return claim.iso_date in asked_days | listed_days or _counted_on(
                    claim.iso_date, rows
                )
            return (
                _repeats(raw, figures, clocks)
                or _between_dates(raw, said_days)
                or _counts_its_own_list(raw, answer)
                or _part_of_a_name(raw, str(claim.sentence), named)
                or _in_a_name_given(raw, answer, given)
                or raw.strip() in _floors_in(str(claim.sentence)) & floors
            )

        report = cb.analyse(
            _without_known_times(_THIN_GAP_RE.sub("", answer), clocks),
            results,
            mode=cb.MODE_RECORD,
            lane="sql_result",
            question=question,
        )
        numeric = [c for c in report.claims if c.kind == "numeric"]
        unheld = [c for c in numeric if c.binding == "unbound" and not allowed(c)]
        held = [
            c
            for c in numeric
            if c not in unheld and c.value is not None and not c.iso_date and c.unit != "time"
        ]
        # A week read in part is not subtracted from a whole one, whoever does it (BUG-1880).
        part = _part_totals(rows)
        loose = [
            str(c.raw)
            for c in numeric
            if (c in unheld and not _worked_out(c, held))
            or (part and c.binding != "bound" and _worked_out(c, held, part))
        ]
        limit = limit_nobody_gave(answer, steps, question, stated)
        loose += [x for x in (limit, wrong_way_round(answer)) if x and x not in loose]
        tally = report.counts()
        return {
            "checked": True,
            "figures": int(tally.get("numeric", 0)),
            "unbound_figures": len(loose),
            "unbound": loose[:8],
            # The binder's own record of this text, for the bus when the answer is accepted:
            # the record already there describes the first answer's text.
            "report": report.as_dict(),
        }
    except Exception as exc:
        logger.warning(f"[second_attempt] binding skipped: {type(exc).__name__}: {exc}")
        return {"checked": False, "figures": 0, "unbound_figures": 0, "unbound": []}


def looked_at(steps: List[Dict[str, Any]]) -> List[str]:
    """What the lookups covered, in a reader's words, each thing once."""
    said: List[str] = []

    def add(text: str) -> None:
        if text and text not in said:
            said.append(text)

    for step in steps:
        args = step.get("arguments") or {}
        result = step.get("result") or {}
        tool = step.get("tool")
        if step.get("status") not in (OK, NO_ROWS, NOT_FOUND, NOTHING_MATCHED, AMBIGUOUS):
            continue  # a lookup that did not run looked at nothing
        place, quantity = args.get("place", ""), args.get("quantity", "")
        if tool == "read_now":
            add(f"the newest {quantity} reading in {place}")
        elif tool in ("read_period", "read_over_time"):
            add(f"{quantity} in {place} from {args.get('start', '')} to {args.get('end', '')}")
        elif tool == "compare":
            sides = [
                str(x.get("place", "")) for x in args.get("sides") or [] if isinstance(x, dict)
            ]
            add(f"{quantity} in {' and '.join(dict.fromkeys(sides))}")
        elif tool == "compare_with_usual":
            add(f"what is usual for {quantity} in {place}")
        elif tool == "rank_places":
            add(f"{quantity} in the rooms of {args.get('floor') or 'the building'}")
        elif tool == "find_rooms":
            needs = [str(n.get("need") or "") for n in result.get("needs") or []]
            add(f"rooms by {', '.join(n for n in needs if n) or 'what they must have'}")
        elif tool == "find_places":
            add(f"places named “{args.get('text', '')}”")
        elif tool == "find_record":
            add(f"records named “{args.get('name', '')}”")
        elif tool == "query_records":
            add(f"the {result.get('register_title') or args.get('register', '')} register")
        elif tool == "query_events":
            add(f"the log of {args.get('kind', 'event')}s")
        elif tool == "query_tables":
            read = [str(t).replace("_", " ") for t in result.get("tables_read") or {}]
            add(f"the records of {', '.join(read)}" if read else "")
        elif tool == "do_they_move_together":
            add(f"{quantity} beside {args.get('other_quantity')} in {place}")
        elif tool == "what_else_changed":
            add(f"what else changed with {quantity} in {place}")
        elif tool == "what_is_wrong_now":
            add("the alarm, outage, status, incident and work order records")
        elif tool == "what_is_due":
            add("the due dates in every register")
        elif tool == "what_changed":
            add("what every log and register dates in that period")
        elif tool == "what_is_measured":
            add("the list of sensors with stored readings")
        elif tool == "what_can_be_done":
            add("what the assistant can do in this building")
        elif tool == "what_is_usual":
            add(f"what {quantity} usually is on {args.get('days') or 'a day'}")
        elif tool == "about_this_building":
            add("what the building says about itself")
        elif tool == "search_documents":
            add("the building's documents")
        elif tool == "find_facility_or_topic":
            add("the facilities and topics the building describes")
    return said


_KIND_FOR_NOTHING = {
    NOTHING_MATCHED: (
        "not_in_model",
        "a direct lookup found the place or register and nothing in it that was asked for",
    ),
    NO_ROWS: ("no_rows_in_window", "a direct lookup found the series and no reading in the window"),
    NOT_FOUND: (
        "not_in_model",
        "a direct lookup did not find what was named in the building model",
    ),
}


def policy_refusal_text(steps: List[Dict[str, Any]]) -> str:
    """The refusal a reader is given when a policy stopped a lookup, with the policy's reason."""
    reason = ""
    for step in steps:
        result = step.get("result") or {}
        if step.get("status") == NOT_PERMITTED and result.get("note"):
            reason = str(result["note"]).split(": ", 1)[-1].strip().rstrip(".")
            break
    text = "I can't give you those readings with your access to this building."
    return f"{text} {reason[:1].upper()}{reason[1:]}." if reason else text


_SAYS_NONE_RE = re.compile(r"\b(no|not|none|never|cannot|without)\b|n['’]t\b", re.IGNORECASE)


def name_not_found(steps: List[Dict[str, Any]], answer: str) -> str:
    """A name the lookups did not find and the answer speaks of all the same, or "".

    Asked when the biomass boiler was last inspected, the model looked for "biomass boiler",
    was told that no record has that name, looked for "boiler" and gave the gas boiler's date
    as the biomass boiler's. A name counts as found when its words are in what any lookup
    returned, and an answer that says there is no such thing is the right answer.
    """
    from orchestrator.services.agent import registers

    held = " ".join(
        json.dumps(s.get("result") or {}, ensure_ascii=False, default=str)
        for s in steps
        if s.get("status") == "ok"
    )
    held_words = set(registers.words(held))
    said, denied = [], []
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", answer):
        (denied if _SAYS_NONE_RE.search(sentence) else said).append(set(registers.words(sentence)))
    for step in steps:
        if step.get("tool") != "find_record" or step.get("status") != "not_found":
            continue
        name = str((step.get("arguments") or {}).get("name") or "")
        wanted = set(registers.words(name))
        if not wanted or wanted <= held_words or any(wanted <= s for s in denied):
            continue
        if any(wanted <= s for s in said):
            return name
    return ""


_UPCOMING_RE = re.compile(r"\b(?:upcoming|still\s+to\s+come|coming\s+up|will\s+be)\b", re.I)


def upcoming_and_gone(answer: str) -> str:
    """A sentence that calls a day behind us still to come, in words, or "".

    "All bins are overdue ... the earliest upcoming collection is on 22 September", in December.
    """
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", answer or ""):
        if _UPCOMING_RE.search(sentence):
            told = question_notes.next_is_gone(f"next {sentence}", _dates_in(sentence), _today())
            if told:
                return told
    return ""


#: "next due 2026-09-19", with whatever stands between the two.
_NEXT_DUE_RE = re.compile(
    r"\bnext[\s\u2010-\u2015-]+(?:due|service|inspection|visit|test|collection|emptying|review|"
    r"scheduled)\b[^.;\n|]{0,40}?\b(?P<day>\d{4}[\u2010-\u2015-]\d{2}[\u2010-\u2015-]\d{2}|"
    r"\d{1,2}\s+[A-Z][a-z]+\s+\d{4})\b(?!\s*\()",
    re.IGNORECASE,
)


def due_dates_gone_by(answer: str) -> str:
    """An answer with "(this date has passed)" put after each 'next due' day behind us.

    A register keeps the last date somebody wrote in it: the bins' "next emptying 19 September"
    was read out in December as though it were still to come.
    """

    def mark(m: "re.Match[str]") -> str:
        after = m.string[m.end() :].split("\n", 1)[0]
        days = _dates_in(re.sub("[\u2010-\u2015]", "-", m.group("day")))
        if not days or max(days) >= _today() or question_notes.said_gone(m.group(0) + after):
            return m.group(0)
        return f"{m.group(0)} (this date has passed)"

    return _NEXT_DUE_RE.sub(mark, answer or "")


def with_the_dates_gone_by(answer: str) -> str:
    """An answer whose dates to come are marked, or followed by a line, when they are behind us.

    Sent back once for it, "they will be emptied on: 19 September" came back as it was.
    """
    marked = due_dates_gone_by(answer)
    if marked != answer:
        return marked
    late = question_notes.next_is_gone(answer, _dates_in(answer), _today())
    if not (late or upcoming_and_gone(answer)):
        return answer
    return (
        f"{answer.rstrip()}\n\nThese dates have passed: today is {_today()}, and the records I read "
        "give no later one."
    )


def kinds_in_words(kinds: Sequence[Tuple[str, str]]) -> str:
    """The kinds of thing a question names that this building holds no word of, as a note."""
    return "\n\n".join(
        f"No record, document or place of this building has the word '{kind}', so it holds no "
        f"'{kind} {thing}'. Say that first. What a lookup gives of another {thing} is not of a "
        f"{kind} {thing}: leave it out, or call it by its own name."
        for kind, thing in kinds
    )


def kind_given_as_held(answer: str, kinds: Sequence[Tuple[str, str]]) -> str:
    """The thing an answer speaks of as held though no word of it is, or "" (BUG-2220)."""
    for kind, thing in kinds:
        both = re.compile(rf"\b{re.escape(kind)}[\s-]+{re.escape(thing)}", re.IGNORECASE)
        for sentence in re.split(r"(?<=[.!?;])\s+|\n", answer or ""):
            if both.search(sentence) and not _SAYS_NONE_RE.search(sentence):
                return f"{kind} {thing}"
    return ""


def a_mention_left_out(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to a denial of a place that the building's own descriptions speak of, or "".

    "The documents contain no reference to a terrace" was told beside the sentence that puts the
    green roof on it.
    """
    from orchestrator.services.agent import registers

    said = set(registers.words(answer or ""))
    for step in steps:
        result = step.get("result") or {}
        mentions = result.get("mentioned_in") if step.get("status") == "not_found" else None
        name = set(registers.words(str(result.get("place") or "")))
        if not mentions or not name <= said or not _SAYS_NONE_RE.search(answer):
            continue
        texts = [str(m.get("says") or "") for m in mentions]
        if any(len((set(registers.words(t)) - name) & said) >= 2 for t in texts):
            continue
        return (
            f"it says that nothing is held of '{result['place']}', and the building's own "
            f"descriptions say: {' / '.join(texts)}. If one of them is the place meant, look it up "
            "by the name it has there and answer about it; else say what they do say of it"
        )
    return ""


#: "I don't have a noise reading for Room 3.08", "the noise level in Room 3.08 is unknown".
_NO_READING_RE = re.compile(
    r"(?:\b(?:no|without|lacks?|not\s+have|unable\s+to\s+find)\b|n['’]t\s+have\b)"
    r"[^.;!?\n]{0,40}\b(?:readings?|values?|data|sensors?|measurements?|figures?)\b"
    r"|\b(?:is|are)\s+(?:unknown|not\s+(?:known|recorded|measured|available))\b",
    re.IGNORECASE,
)
_ROOM_SAID_RE = re.compile(
    r"\b(?:room|zone|lab|office)\s+([A-Za-z]{0,4}-?\d+(?:[.\-]\d+)?[A-Za-z]?)", re.I
)


def absence_not_looked_for(steps: List[Dict[str, Any]], answer: str) -> str:
    """A room the answer says has no reading, when no lookup asked for one, or "".

    "I don't have a noise reading for Room 3.08" was said after reading four other rooms: an
    absence is a finding, and nothing had looked (BUG-1930).
    """
    looked = " ".join(
        json.dumps(
            [s.get("arguments"), s.get("result") if s.get("tool") != "find_places" else None],
            ensure_ascii=False,
            default=str,
        )
        for s in steps
        if "sensor" in str(s.get("arguments")).lower() or s.get("tool") != "find_places"
    ).lower()
    if any(s.get("tool") in ("rank_places", "find_rooms") for s in steps) or "sensor" in looked:
        return ""  # a room missing from a list of all that have one was looked for
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", answer):
        if not _NO_READING_RE.search(sentence):
            continue
        for name in _ROOM_SAID_RE.findall(sentence):
            if not re.search(rf"(?<![\d.]){re.escape(name.lower())}(?!\w|\.\d)", looked):
                return name
    return ""


#: "None of the checks is flagged as due, overdue or incomplete", "there are no overdue tests".
_NONE_LATE_RE = re.compile(
    r"\b(?:no|none|not|nothing|neither|never)\b[^.;!?\n]{0,80}\b(?:overdue|past\s+(?:its|their|the)\s+due|"
    r"late)\b",
    re.IGNORECASE,
)


def late_and_denied(steps: List[Dict[str, Any]], answer: str) -> List[str]:
    """The records past their due date that an answer says do not exist, or [].

    Read over: "none is flagged as overdue" was written below a result that named six (BUG-1944).
    """
    if not _NONE_LATE_RE.search(answer or ""):
        return []
    late: Dict[str, str] = {}
    for step in steps:
        held = step.get("result")
        for row in ((held or {}).get("past_their_due_date") or {}).get("rows") or ():
            late.setdefault(str(row.get("name")), str(list(row.values())[-1]))
    return [f"{name} (due {day})" for name, day in late.items()]


_NUMBER_WORD_RE = re.compile(
    r"\b(?:ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen|twenty|thirty|forty|fifty|"
    r"sixty|seventy|eighty|ninety|hundred|thousand|half)\b",
    re.IGNORECASE,
)


def limit_nobody_gave(
    answer: str, steps: List[Dict[str, Any]], question: str, stated: str = ""
) -> str:
    """A limit the model chose for itself and the answer gives as if it were the person's, or "".

    The arguments of a lookup count as asked, because they are the question's period and place in
    another form. A limit is not: it is the person's, or the building's recommended range.
    """
    if _NUMBER_WORD_RE.search(f"{question} {stated}"):
        return ""  # "above a thousand ppm": the figure was given, in words
    known = _said_before(f"{question}\n{stated}")[0]
    chosen: Set[float] = set()

    def read(value: Any, field: str = "", ranged: bool = False) -> None:
        if isinstance(value, dict):
            for key, held in value.items():
                read(held, str(key), ranged or "range" in str(key))
        elif isinstance(value, list):
            for held in value:
                read(held, field, ranged)
        elif ranged:
            known.update(_said_before(str(value))[0])
        elif field in ("above", "below"):
            chosen.update(_said_before(str(value))[0])

    for step in steps:
        if isinstance(step.get("result"), dict):
            for key, held in step["result"].items():
                if "range" in str(key):
                    read(held, "", True)
        read(step.get("arguments") or {})
    said = _said_before(answer)[0]
    made_up = sorted(v for v in chosen if v > 1 and v not in known and v in said)
    return f"{made_up[0]:g}" if made_up else ""


#: A figure with its unit, and nothing that belongs to another figure between the two compared.
_MEASURED = r"(-?\d[\d,]*(?:\.\d+)?)\s*([^\W\d_]{1,9}|%|°\s?[CF]|[µμ]g/m[³3])"
#: What may stand between a figure and "above": words that keep the figure the subject.
_STILL_IT = (
    r"[\s*_]*(?:[,(\u2013\u2014-][\s*_]*|(?=(?:is|are|was|were|which|that|sits|stays|remains)\b))"
    r"(?:(?:which|that|this|it|is|are|was|were|sits|stays|remains|still|just|only|slightly|"
    r"marginally|well|comfortably|clearly|far|much|a|bit|little|now|currently|already|also|thus|"
    r"therefore|so)[\s*_]+){0,6}"
)
_AGAINST_ONE_RE = re.compile(
    rf"{_MEASURED}{_STILL_IT}(?:(above|over|exceed\w*|(?:higher|greater|more|warmer|louder)\s+than)|"
    rf"(below|under|(?:lower|less|fewer|cooler|quieter)\s+than|"
    rf"within(?=[^.;:\d\n]{{0,40}}\b(?:limit|maximum|threshold|target)\b)))\b"
    rf"([^.;:\d\n]{{0,60}}?){_MEASURED}",
    re.I,
)
#: "Higher on 24 August (22.72 °C) than on 23 August (23.08 °C)".
_THAN_THE_OTHER_RE = re.compile(
    rf"\b(?:(higher|greater|more|warmer|hotter|louder|brighter|busier|wetter)|(lower|less|fewer|cooler|"
    rf"colder|quieter|darker|drier))\b[^.;:\n(]{{0,80}}\([\s*_]*{_MEASURED}[\s*_]*\)"
    rf"[^.;:\n(]{{0,40}}?\bthan\b[^.;:\n(]{{0,80}}\([\s*_]*{_MEASURED}[\s*_]*\)",
    re.I,
)
_AGAINST_TWO_RE = re.compile(
    rf"{_MEASURED}{_STILL_IT}(?:(within|inside|in)|(outside))\b[^.;:\d\n]{{0,60}}?"
    rf"(-?\d+(?:\.\d+)?)\s*(?:[^\W\d_]{{1,9}}|%|°\s?[CF])?\s*(?:to|and)\s*{_MEASURED}",
    re.I,
)
#: "These levels are below the recommended 45 dB", said of the figures listed before it.
_THESE_ARE_RE = re.compile(
    r"\b(?:these|those|they|all|both)\b[^.;:\d\n]{0,40}?\b(?:are|were|sit|stay|remain|fall)\b"
    r"[^.;:\d\n]{0,20}?\b(?:(above|over|(?:higher|greater|more|warmer|louder)\s+than)|"
    r"(below|under|(?:lower|less|fewer|cooler|quieter)\s+than))\b([^.;:\d\n]{0,60}?)" + _MEASURED,
    re.I,
)
_A_LIMIT_BEFORE_RE = re.compile(
    r"\b(?:recommended|limits?|maximum|minimum|threshold|target|usual|average|above|below|over|"
    r"under|than)\b[^.;:\n]*$",
    re.I,
)
_STANDARD_RE = re.compile(r"\b(ASHRAE(?:\s+Standard)?|Standard|ISO|EN|BS|CIBSE\s+\w+)[\s-]*\d+\b")
_LENGTHS_OF_TIME = re.compile(
    r"^(?:h|hours?|hrs?|min\w*|s|seconds?|days?|weeks?|months?|years?)$", re.I
)


def wrong_way_round(answer: str) -> str:
    """A comparison the answer's own figures contradict, as it is put, or "".

    "922 ppm, just above the recommended upper limit of 1000 ppm": both figures were in the
    results, and the advice that followed was about air that is within the limit (BUG-1887).
    Only a figure that is itself the subject is read, and only against one in the same unit.
    """
    said = _ranges_in_words(_THIN_GAP_RE.sub("", answer or ""))
    said = _STANDARD_RE.sub(r"\1", said)  # the 55 of "the ASHRAE 55 range" is a name

    def number(text: str) -> float:
        return float(text.replace(",", ""))

    def same(one: str, other: str) -> bool:
        a, b = (re.sub(r"\s", "", u).lower() for u in (one, other))
        return a == b and not _LENGTHS_OF_TIME.match(a)

    for m in _AGAINST_ONE_RE.finditer(said):
        value, unit, above, _below, between, limit, of = m.groups()
        if not same(unit, of) or re.search(r"\bby\b", between):
            continue
        apart = number(value) - number(limit)
        if (apart < 0) if above else (apart > 0):
            return " ".join(m.group(0).split())
    for m in _THAN_THE_OTHER_RE.finditer(said):
        more, _less, value, unit, limit, of = m.groups()
        apart = number(value) - number(limit)
        if same(unit, of) and ((apart < 0) if more else (apart > 0)):
            return " ".join(m.group(0).split())
    for m in _AGAINST_TWO_RE.finditer(said):
        value, unit, within, _outside, low, high, of = m.groups()
        if not same(unit, of) or number(low) > number(high):
            continue
        if (number(low) <= number(value) <= number(high)) is not bool(within):
            return " ".join(m.group(0).split())
    for m in _THESE_ARE_RE.finditer(said):
        above, _below, between, limit, of = m.groups()
        if re.search(r"\bnot\b|n['\u2019]t\b|\bby\b", m.group(0)):
            continue
        read = [
            number(v.group(1))
            for v in re.finditer(_MEASURED, said[: m.start()])
            if same(v.group(2), of)
            and not _A_LIMIT_BEFORE_RE.search(said[max(0, v.start() - 40) : v.start()])
        ]
        if read and all((x < number(limit)) if above else (x > number(limit)) for x in read):
            return " ".join(m.group(0).split())
    return ""


#: "Need door clearances, lift dimensions. No tool for that. Probably not recorded. I could not ..."
_NOTES_TO_SELF_RE = re.compile(
    r"^\W*(?:(?:need|let'?s|let\s+me|maybe|probably|no\s+tool|so\s+we|"
    r"(?:we|i)\s+(?:need\s+to|should|must|could(?!\s+not|n['\u2019]t)))\b[^.!?\n]*[.!?\n])",
    re.IGNORECASE,
)

#: What only somebody working an answer out says: "We have outage data. Need door? question: "Has
#: anything ..." So answer: no door incidents. Provide that. No door-related incidents were ...".
_WORKING_IT_OUT_RE = re.compile(
    r"\bwe\s+(?:need\s+to|have\s+to|should|must|can)\s+(?:answer|say|provide|give|mention|look|compute|"
    r"state|check|find|use|call|report)\b|\bso\s+(?:the\s+)?answer\s*(?:is\b|:)|\bquestion:\s*[\"\u201c]|"
    r"^\W*(?:provide|mention|say|include|give)\s+(?:that|this|it)\W*$|^\W*need\s+[\w\s-]{1,30}\?|"
    r"\bthe\s+(?:user|question)\s+(?:asks|asked|wants|says|is\s+asking)\b|^\W*(?:let'?s|let\s+me)\b|"
    r"^\W*we\s+have\s+[\w\s-]{1,40}\bdata\W*$|\bfrom\s+(?:the\s+)?(?:tool|search_\w+|result\s+above)\b",
    re.IGNORECASE,
)


def without_the_working(text: str) -> str:
    """An answer without the thinking written in front of it.

    Only when two or more sentences are plainly thinking, and something is left after the last.
    """
    parts = re.split(r"(?<=[.!?:])(?=\s)|(?<=[.!?][\"\u201d])(?=\s)|(?<=\n)", text or "")
    thinking = [i for i, part in enumerate(parts) if _WORKING_IT_OUT_RE.search(part)]
    if len(thinking) < 2 or thinking[0] > 2:
        return text
    rest = "".join(parts[thinking[-1] + 1 :]).strip()
    return rest if len(rest.split()) >= 5 else text


_WHICH_BUILDING_RE = re.compile(
    r"\b(?:which|what)\s+building\b[^.!?\n]*\?|\bname\s+of\s+the\s+building\b[^.!\n]*\?", re.I
)
_WHICH_ONE_RE = re.compile(r"\b(?:which|what)\s+([a-z]{4,})\b[^.!?\n]*\?", re.IGNORECASE)
_MEANT_RE = re.compile(
    r"\b(?:do|did)\s+you\s+mean|\bare\s+you\s+(?:asking|referring|interested|looking)|"
    r"\bwould\s+you\s+like|\bplease\s+(?:tell|specify|confirm|clarify)",
    re.IGNORECASE,
)


_MORE_OR_LESS = (
    r"(?:high|low|great|warm|hott?|cool|cold|loud|quiet|bright|dark|busi|wett?|dri|bigg?|small|larg|"
    r"long|short|bett|wors)(?:er|est|e|t)|more|less|fewer|most|least"
)
_ASKS_WHICH_WAS_MORE_RE = re.compile(
    rf"\bwh(?:ich|en|ere)\b[^.?!\n]{{0,60}}\b(?:{_MORE_OR_LESS})\b", re.IGNORECASE
)
_SAYS_WHICH_RE = re.compile(
    rf"\b(?:{_MORE_OR_LESS}|same|equal|identical|above|below|over|under|exceed\w*|no\s+difference|"
    r"both|neither|not)\b",
    re.IGNORECASE,
)


def which_was_left_unsaid(question: str, answer: str) -> str:
    """That "on which day was it higher?" is answered with two figures and no day, or ""."""
    if not _ASKS_WHICH_WAS_MORE_RE.search(question or "") or _SAYS_WHICH_RE.search(answer or ""):
        return ""
    if len(re.findall(_MEASURED, answer or "")) < 2:
        return ""
    return (
        "it gives the figures and does not say which one it is that was asked for. Begin with that "
        "one, by its name or its day, then the figures of both"
    )


def asks_what_was_asked(question: str, answer: str) -> str:
    """What an answer asks the person that it should have looked up, in words, or "".

    "Which building do you mean?" to somebody who asks how big this one is, and "which entrance
    do you mean?" to somebody who asked which entrance to use.
    """
    if _WHICH_BUILDING_RE.search(answer or ""):
        return (
            "it asks which building is meant. There is one, the one these tools read: look the "
            "answer up (about_this_building has its size, age and use)"
        )
    asked = {w.lower() for w in _WHICH_ONE_RE.findall(question or "")}
    for sentence in re.split(r"(?<=[.!?])\s+|\n", answer or ""):
        back = _WHICH_ONE_RE.search(sentence)
        if back and _MEANT_RE.search(sentence) and back.group(1).lower() in asked:
            word = back.group(1).lower()
            return (
                f"the person asked which {word}, and it asks them the same. Look it up "
                "(find_facility_or_topic with their own words) and name one, or say what is "
                "recorded and what is not"
            )
    return ""


def asks_which_though_each_was_read(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to an answer that asks "which one?" beside a reading of every one, or ""."""
    said = (answer or "").strip()
    if not said.endswith("?") or len(re.findall(r"[.!?](?=\s|$)", said)) > 1:
        return ""
    for step in reversed(steps):
        each = (step.get("result") or {}).get("each") if step.get("status") == "ok" else None
        if each and (step.get("result") or {}).get("name_asked"):
            return (
                f"it asks which '{step['result']['name_asked']}' is meant, and every one was read. "
                "Give the reading of each with its floor, and judge them"
            )
    return ""


#: "There is no plug or screen in Room 1.09": of a thing, and not of a record or a reading.
_THERE_IS_NONE_RE = re.compile(
    r"\bthere\s+(?:is|are)\s+no\s+(?!(?:[\w-]+\s+){0,2}(?:records?|recorded|information|data|"
    r"readings?|sensors?|mention|entry|entries|documents?|documented|figures?|details?|evidence|"
    r"indication|requirement)\b)(?P<what>[^.;:!?\n]{2,60}?)\s+(?:in|on|at|near|inside|within)\b",
    re.IGNORECASE,
)


def none_there_though_unrecorded(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to correct when a thing nothing was recorded about is said not to be there, or "".

    Sockets and screens are in no register of the building, and "is there a plug?" was answered
    "there is no plug in Room 1.09" after a search that found nothing recorded.
    """
    looked = [s for s in steps if s.get("tool") in ("find_facility_or_topic", "find_places")]
    missed = " ".join(
        str((s.get("arguments") or {}).get("text") or "")
        for s in looked
        if (s.get("result") or {}).get("status") in (NOTHING_MATCHED, NOT_FOUND)
    )
    if not missed:
        return ""
    held = by_meaning.stems(
        " ".join(
            json.dumps(s.get("result"), ensure_ascii=False, default=str)
            for s in steps
            if (s.get("result") or {}).get("status") == OK
        )
    )
    for said in _THERE_IS_NONE_RE.finditer(answer or ""):
        nowhere = (by_meaning.stems(said.group("what")) & by_meaning.stems(missed)) - held
        if nowhere:
            return (
                f"it says '{said.group(0)}'. The lookups found nothing recorded about that, which "
                "does not show that there is none: say that it is not recorded, and whom to ask"
            )
    return ""


_NONE_OF_THAT_RE = re.compile(
    r"\b(?:there\s+(?:is|are|was|were)\s+no(?:ne|thing)?|has\s+no|have\s+no|no\s+(?:entry|entries|"
    r"records?|rows?|dates?)\b|(?:not|isn['\u2019]t|aren['\u2019]t)\s+(?:recorded|listed|scheduled|held))\b",
    re.IGNORECASE,
)


def none_here_and_held_there(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to "there is none" from a register that names the others that hold it, or "".

    "When is the comms room next due?" was looked up in the service schedule, which has no such
    row. The result named the register that has one, with its next date, and the answer was that
    nothing is scheduled.
    """
    if not _NONE_OF_THAT_RE.search(answer or ""):
        return ""
    read = [s for s in steps if s.get("tool") == "query_records"]
    if not read or (read[-1].get("result") or {}).get("matched"):
        return ""
    result = read[-1].get("result") or {}
    seen = {str((s.get("result") or {}).get("register")) for s in read}
    others = [
        str(h.get("register"))
        for h in result.get("other_registers_that_hold_it") or []
        if isinstance(h, dict) and str(h.get("register")) not in seen
    ]
    if not others or any(name in answer for name in others):
        return ""
    return (
        f"it says that there is none, and only {result.get('register')} was read. These hold rows "
        f"of what is asked about: {', '.join(others[:5])}. Read the one that fits the question "
        "with query_records and answer from its row"
    )


def an_ended_register_read_as_none(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to "none was recorded" from a register that had stopped by then, or ""."""
    if not _SAYS_NONE_RE.search(answer or ""):
        return ""
    ends: Dict[str, str] = {}
    for step in steps:
        result = step.get("result") or {}
        last = _as_day(str(result.get("nothing_recorded_after") or ""))
        said = last and (
            last.isoformat() in _dates_in(answer)
            or re.search(
                rf"\b{last.day}(?:st|nd|rd|th)?\s+{last:%b}|{last:%b}\w*\s+{last.day}\b", answer
            )
        )
        if last and not said:
            ends[str(result.get("register_title") or result.get("register"))] = last.isoformat()
    if not ends:
        return ""
    listed = "; ".join(f"{name}: {day}" for name, day in ends.items())
    return (
        "it says that nothing was recorded, and what it read had stopped before that period "
        f"(the newest row of each: {listed}). Say when it ends, and that it therefore does not show "
        "whether anything happened since"
    )


_BY_THE_DAY_RE = re.compile(
    r"\b(?:daily|hourly|(?:per|each|every|by(?:\s+the)?)\s+(?:day|hour)|(?P<u>day|hour)[\s-]by[\s-](?P=u))\b",
    re.IGNORECASE,
)


def one_figure_for_many_days(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to "daily averages are not stored" after one average was read, or ""."""
    said = _BY_THE_DAY_RE.search(question or "")
    ran = {s.get("tool") for s in steps if s.get("status") == "ok"}
    if not said or "read_period" not in ran or ran & {"read_over_time", "what_is_usual"}:
        return ""
    if not _SAYS_NONE_RE.search(answer or ""):
        return ""
    every = "hour" if "hour" in said.group(0).lower() else "day"
    return (
        f"a figure for each {every} was asked for, and only the whole period was read. "
        f"read_over_time with every '{every}' gives them: read it and give them all"
    )


#: Lookups of one stretch of time, and how many days of it show what is usual.
_OF_ONE_PERIOD = frozenset({"read_now", "read_period", "rank_places", "find_rooms"})
_DAYS_THAT_SHOW_IT = 14


def _is_of_a_few_days(step: Dict[str, Any]) -> bool:
    """Whether a lookup read a moment or a few days, by the period it was given."""
    if step.get("tool") not in _OF_ONE_PERIOD or step.get("status") != "ok":
        return False
    given = step.get("arguments") or {}
    first, last = (_as_day(str(given.get(k) or "")[:10]) for k in ("start", "end"))
    return not (first and last and (last - first).days >= _DAYS_THAT_SHOW_IT)


def one_period_given_as_usual(
    question: str, answer: str, steps: List[Dict[str, Any]], stated: str = ""
) -> str:
    """An answer to what is usual whose figures are of one night or a few days, or "".

    "Which floor uses the most electricity at night?" was answered with last night, and "on
    a normal Wednesday" with the average of Christmas week, beside the right lookup.
    """
    if not question_notes.asks_what_is_usual(question):
        return ""
    short = [s for s in steps if _is_of_a_few_days(s)]
    rest = [s for s in steps if s not in short]
    # "23 now, and 20 is usual" holds a figure that only the usual days gave.
    if not short or bind(answer, short, question, stated).get("unbound_figures"):
        return ""
    others = any(s.get("status") == "ok" for s in rest)
    if others and not bind(answer, rest, question, stated).get("unbound_figures"):
        return ""
    has_it = any(s.get("tool") == "what_is_usual" and s.get("status") == "ok" for s in rest)
    return (
        "the question asks what is usual, and its figures are of one moment or a few days: "
        + (
            "give those of what_is_usual instead, which you already have"
            if has_it
            else "call what_is_usual, with the kind of day and the hours that are meant"
        )
        + ", and say over which days they were taken"
    )


_LIST_NUMBER_RE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
#: The same line this many times running is a list the model lost its place in.
_AGAIN = 4


def without_repeated_lines(answer: str) -> str:
    """The answer with a line that is written again and again kept once."""
    out: List[str] = []
    runs = [list(g) for _, g in groupby((answer or "").split("\n"), key=_plain_line)]
    for run_of in runs:
        out += run_of[:1] if len(run_of) >= _AGAIN and run_of[0].strip() else run_of
    return "\n".join(out)


def _plain_line(line: str) -> str:
    return _LIST_NUMBER_RE.sub("", line).strip().lower()


def says_a_line_again_and_again(answer: str) -> str:
    """That a list repeats one line over and over, in words, or ""."""
    if without_repeated_lines(answer) == (answer or ""):
        return ""
    return "its list repeats one line over and over. Say each thing once, and how many there are"


def without_the_loose(answer: str, loose: Sequence[str]) -> str:
    """The answer without the later sentences that hold a figure no lookup gave, or "".

    An answer of four sentences was thrown away for the one that added a figure of its own, and
    the lane that answered instead was wrong. The first sentence is the answer: when the loose
    figure is there nothing is kept. A list or a table that would be short says that it is.
    """
    if not loose:
        return ""
    if _LIST_LINE_RE.search(answer or "") or _TABLE_LINE_RE.search(answer or ""):
        return _list_without_the_loose(answer, loose)
    parts = re.split(r"(?<=[.!?])(\s+)(?=[A-Z*])", (answer or "").strip())
    sentences, gaps = parts[0::2], parts[1::2] + [""]
    if len(sentences) > 1 and len(sentences[0].split()) < 4:
        # "Yes." is no answer without the sentence that says why.
        sentences[:2] = [sentences[0] + gaps[0] + sentences[1]]
        gaps = gaps[1:]
    if len(sentences) < 2 or any(raw in sentences[0] for raw in loose):
        return ""
    if not all(any(raw in s for s in sentences) for raw in loose):
        return ""
    kept = [s + g for s, g in zip(sentences, gaps) if not any(raw in s for raw in loose)]
    text = "".join(kept).strip()
    return text if len(kept) < len(sentences) else ""


#: A list keeps its worth without one line in this many.
_ONE_LINE_IN = 4
_ONE_LINE_LEFT_OUT = "One line is left out here, because I could not trace its figure to a record."


def _list_without_the_loose(answer: str, loose: Sequence[str]) -> str:
    """A list or a table without the one line that holds a loose figure, saying so, or ""."""
    lines = (answer or "").strip().split("\n")
    listed = [x for x in lines if _LIST_LINE_RE.match(x) or _TABLE_LINE_RE.match(x)]
    out = [x for x in lines if any(raw in x for raw in loose)]
    if len(out) != 1 or out[0] not in listed or len(listed) < _ONE_LINE_IN:
        return ""
    if out[0] == lines[0] or not all(raw in out[0] for raw in loose):
        return ""
    if _TABLE_LINE_RE.match(out[0]) and out[0] == next(
        x for x in listed if _TABLE_LINE_RE.match(x)
    ):
        return ""  # the head of a table
    kept = [x for x in lines if x is not out[0]]
    return "\n".join(kept).rstrip() + f"\n\n{_ONE_LINE_LEFT_OUT}"


#: The lookups that read sensors.
_READ_SENSORS = frozenset(
    {"read_now", "read_period", "rank_places", "read_over_time", "compare", "compare_with_usual",
     "what_is_usual", "find_rooms", "do_they_move_together", "what_else_changed"}
)  # fmt: skip


_NO_USUAL_RE = re.compile(
    r"\b(?:no|not|n['\u2019]t|without)\b[^.!?\n]{0,70}\b(?:usual|normal|typical|baseline)\b"
    r"[^.!?\n]{0,30}\b(?:figure|value|level|use|usage|data|pattern|range|consumption)\b|"
    r"\b(?:no|not\s+an?y?)\s+baseline\b",
    re.IGNORECASE,
)


def measured_and_not_read(
    answer: str, steps: Sequence[Dict[str, Any]], measured: Dict[str, int]
) -> str:
    """That something is called not recorded which sensors here measure and nobody read, or ""."""
    if _NO_USUAL_RE.search(answer or "") and not any(
        s.get("tool") in ("what_is_usual", "compare_with_usual") for s in steps
    ):
        # "No 'usual' weekend figure is held": nothing holds it, and the readings give it.
        return (
            "it says that no usual or normal figure is held, and what_is_usual works that out from "
            "the readings, for one place, for the rooms or for the floors. Look it up"
        )
    if not measured or any(s.get("tool") in _READ_SENSORS for s in steps):
        return ""
    if not agent_loop._says_not_recorded(answer):
        return ""
    what = " and ".join(f"{name} ({n} sensors)" for name, n in measured.items())
    return (
        f"it says that this is not recorded, and the building measures {what}, which no lookup "
        "above has read. If the question is about how it is, was or usually is, read it "
        "(what_is_usual, rank_places, read_now or read_period) and answer from the readings. If it "
        "is about something else, say again what is not recorded"
    )


_OFFERS_A_CAUSE_RE = re.compile(
    r"[^.!?\n]*\b(?:could|may|might|possibly|perhaps|probably|likely)\b[^.!?\n]{0,60}?\b(?:affect\w*|"
    r"caus\w*|due\s+to|because|related|result\w*|contribut\w*|explain\w*|behind|linked|"
    r"responsible)\b[^.!?\n]*",
    re.IGNORECASE,
)


def a_cause_nobody_recorded(question: str, answer: str) -> str:
    """A cause offered for a flicker, a smell or a leak that no record links to it, or "".

    "Why is the light flickering?" was answered with an open plumbing job in another room that
    "could be affecting the corridor lighting" (BUG-2013).
    """
    if not question_notes.nothing_measures_it(question):
        return ""
    found = _OFFERS_A_CAUSE_RE.search(answer or "")
    if not found:
        return ""
    return (
        f"it offers a cause that no record gives: '{' '.join(found.group(0).split())[:160]}'. Say "
        "that nothing recorded explains it. An open job or alarm there may be named as open, with "
        "the words that the record does not say whether it is about this. Then say whom to tell"
    )


def objection_to(
    answer: str,
    steps: List[Dict[str, Any]],
    question: str,
    stated: str = "",
    measured: Optional[Dict[str, int]] = None,
    kinds: Sequence[Tuple[str, str]] = (),
    full: str = "",
) -> str:
    """What ``decide`` would refuse this answer for, in words the model can act on, or "".

    Only what the model can put right: a figure no lookup returned, a name no lookup found, a
    reading it did not make. ``measured`` is what ``held.measured`` found for the question.
    """
    loose = bind(answer, steps, question, stated).get("unbound") or []
    limit = limit_nobody_gave(answer, steps, question, stated)
    turned = wrong_way_round(answer)
    loose = [x for x in loose if x not in (limit, turned)]
    if loose:
        why = "a difference comes from compare; a limit only from a result's recommended_range"
        if _part_totals([s.get("result") for s in steps]):
            why = (
                "one of the totals covers only a part of its period, so they cannot be subtracted: "
                "call compare, which gives both per day, and say that readings are missing"
            )
        for figure in loose[:3]:  # how it was written is what a false alarm is found by
            alone = re.search(rf"(?<![\d.:]){re.escape(str(figure))}(?![\d:]|\.\d)", answer)
            at = alone.start() if alone else answer.find(str(figure))
            logger.info(
                f"[second_attempt] no lookup gave {figure!r}: {answer[max(0, at-30):at+20]!a}"
            )
        return f"it states {', '.join(loose)}, which no result above gives ({why})"
    if turned:
        return (
            f"it says '{turned}', and those two figures stand the other way round. Put the "
            "comparison right, and leave out any advice that rested on it"
        )
    if limit:
        return (
            f"it gives {limit} as a limit, which the person did not say and no recommended range "
            "states. Look again without it: to choose the quietest or the warmest, ask for the best"
        )
    absent = name_not_found(steps, answer) or kind_given_as_held(answer, kinds)
    if absent:
        return (
            f"no lookup found '{absent}', and the answer speaks of it as if one had. Say first that "
            "nothing is recorded under that name, then what your figures are of, by its own name"
        )
    unread = absence_not_looked_for(steps, answer)
    if unread:
        return (
            f"it says there is no reading for {unread}, which no lookup above asked for: read it, "
            "and then say what was found"
        )
    late = late_and_denied(steps, answer)
    if late:
        return (
            f"it says none is overdue, and these are past their due date: {'; '.join(late[:12])}. "
            "Name them as overdue, whatever word their status holds"
        )
    unsaid = (
        asks_what_was_asked(question, answer)
        or asks_which_though_each_was_read(answer, steps)
        or a_mention_left_out(answer, steps)
        or one_figure_for_many_days(question, answer, steps)
        or an_ended_register_read_as_none(answer, steps)
        or none_here_and_held_there(answer, steps)
        or none_there_though_unrecorded(answer, steps)
        or none_without_reading(answer, steps)
        or measured_and_not_read(answer, steps, measured or {})
        or a_cause_nobody_recorded(question, answer)
        or question_notes.left_out(question, answer)
        or one_period_given_as_usual(question, answer, steps, stated)
        or rows_left_out(question, answer, steps)
        or only_how_many(question, answer, steps)
        or nearest_given_as_all(question, answer, steps)
        or which_was_left_unsaid(question, answer)
        or ground_floor_taken_for_another(answer, steps)
        or late_left_out(question, answer, steps)
        or state_left_out(question, answer, steps)
        or usual_left_out(answer, steps)
        or amount_given_as_a_load(answer, steps)
        or current_though_old(answer, steps)
        or called_well_or_ill_wrongly(answer, steps)
        or said_to_be_free(answer, steps)
        or a_record_of_another(full or question, answer, steps)
        or says_a_line_again_and_again(answer)
        or part_given_as_whole(answer, steps)
        or another_period.given_as_asked(answer, steps)
        # Of another question, the passed dates are marked in the answer afterwards: sent back
        # for them, a list of tasks came back as two sentences about dates, without the tasks.
        or (
            question_notes.asks_what_comes(full or question)
            and (
                question_notes.next_is_gone(answer, _dates_in(answer), _today())
                or upcoming_and_gone(answer)
            )
        )
        or question_notes.not_in_the_form(question, answer)
    )
    if unsaid:
        return unsaid
    notes = _NOTES_TO_SELF_RE.match(answer or "")
    if notes:
        return (
            f"it begins with a note to yourself ('{notes.group(0).strip()}'): leave such notes out"
        )
    return ""


#: Asked when the model's own wording cannot be used.
WHICH_PLACE = "Which room do you mean? Give me its name or number and I will look it up."
WHICH_THING = "Which one do you mean? Give me its name or number, or the room it is in, and I will look it up."


def _asks_only(text: str) -> bool:
    """Whether a reply is a question and nothing else: short, and with no figure in it."""
    return len(text) <= 300 and text.rstrip().endswith("?") and not re.search(r"\d", text)


def _declined_with(
    out: Dict[str, Any], verdict: Dict[str, Any], binding: Dict[str, Any], steps: Sequence[Any]
) -> str:
    """What the loop wrote when it looked, found the records and not the answer; else "".

    Not an answer, so the lane is asked. When the lane has none either, this says what was
    looked for: "I couldn't tie that question to a reading" was sent in its place (BUG-1942).
    """
    text = str(out.get("answer") or "").strip()
    if verdict["accepted"] or not (out.get("established") or {}).get("lookups_ran"):
        return ""
    if out.get("outcome") != agent_loop.ANSWERED or not agent_loop._reads_as_a_refusal(text):
        return ""
    if not binding.get("checked") or binding.get("unbound_figures"):
        return ""
    return "" if name_not_found(steps, text) else text


def decide(
    out: Dict[str, Any],
    binding: Dict[str, Any],
    place_unsaid: bool = False,
    thing_unsaid: bool = False,
) -> Dict[str, Any]:
    """Whether the loop's answer replaces the first, the kind it then is, and the reason.

    ``place_unsaid``: the question is about a place it does not name and nobody has named.
    ``thing_unsaid``: it points at some other thing, "this opening", that nobody has named.
    """
    outcome = out.get("outcome")
    found = (out.get("established") or {}).get("found")
    nothing = (out.get("established") or {}).get("nothing")
    ran = int((out.get("established") or {}).get("lookups_ran") or 0)
    if (out.get("established") or {}).get("refused"):
        # A POLICY REFUSED A LOOKUP. Whatever the model then wrote is set aside, including an
        # answer reached through the lookups the policy allowed: a model told "not permitted"
        # that then answers from another register has gone round the policy. The turn's
        # answer becomes the refusal, in words written here, never the model's.
        why = "an access policy refused a direct lookup"
        return {
            "accepted": True,
            "tally": "refused_by_policy",
            "reason": why,
            "kind": {"kind": "not_permitted", "established": True, "why": why},
            "text": policy_refusal_text(out.get("steps") or []),
        }
    if outcome != agent_loop.ANSWERED:
        tally = {
            agent_loop.PROVIDER_FAILED: "provider_failed",
            agent_loop.TIME_LIMIT: "time_limit",
        }.get(str(outcome), "no_answer")
        return {"accepted": False, "tally": tally, "reason": f"the direct lookups ended {outcome}"}
    if (out.get("established") or {}).get("asks_which") and "?" in str(out.get("answer") or ""):
        why = "the name fits several places and the answer asks which"
        return {
            "accepted": True,
            "tally": "accepted_asks_which",
            "reason": why,
            "kind": {"kind": "needs_a_choice", "established": True, "why": why},
        }
    if not ran and (place_unsaid or thing_unsaid) and "?" in str(out.get("answer") or ""):
        # Asked back without a lookup, which is right here and only here: "is my office too
        # warm?" from someone whose office nobody knows has nothing to look up. Handed to the
        # lane, it was answered for the whole building after 88 seconds.
        what = "place" if place_unsaid else "thing"
        why = f"the question is about a {what} nobody has named, and the answer asks which"
        said = str(out.get("answer") or "").strip()
        return {
            "accepted": True,
            "tally": "accepted_asks_which",
            "reason": why,
            "kind": {"kind": "needs_a_choice", "established": True, "why": why},
            **({} if _asks_only(said) else {"text": WHICH_PLACE if place_unsaid else WHICH_THING}),
        }
    if not ran and out.get("told_to_look") and _asks_only(str(out.get("answer") or "")):
        # "Which study do you mean?", after it was told to look first and still had nothing to
        # look for: "the study" was never named, and the lane answered about sound levels.
        why = "the question is about a thing nobody has named, and the answer asks which"
        return {
            "accepted": True,
            "tally": "accepted_asks_which",
            "reason": why,
            "kind": {"kind": "needs_a_choice", "established": True, "why": why},
        }
    if not ran:
        return {
            "accepted": False,
            "tally": "no_answer",
            "reason": "it answered without a lookup that ran",
        }
    if not binding.get("checked"):
        # FAILS CLOSED, unlike every other guard on this path. They protect an answer the
        # pipeline already stands behind; this one decides whether to REPLACE that answer with
        # a model's, and an unchecked replacement is the measured risk (7 wrong in 50).
        return {
            "accepted": False,
            "tally": "error",
            "reason": "its figures could not be checked against its lookups",
        }
    if binding.get("unbound_figures"):
        return {
            "accepted": False,
            "tally": "rejected_unbound_figure",
            "reason": "it stated a figure no lookup returned: "
            + ", ".join(binding.get("unbound") or []),
        }
    absent = name_not_found(out.get("steps") or [], str(out.get("answer") or "")) if found else ""
    if absent:
        return {
            "accepted": False,
            "tally": "rejected_name_not_found",
            "reason": f"it speaks of '{absent}', which no lookup found",
        }
    if found and _asks_only(str(out.get("answer") or "")):
        # "Which floor are you on?" after the toilets were looked up is a question back. Called
        # an answer, it left nothing waiting for the reply.
        why = "the answer asks for what the question left out"
        return {
            "accepted": True,
            "tally": "accepted_asks_which",
            "reason": why,
            "kind": {"kind": "needs_a_choice", "established": True, "why": why},
        }
    if found:
        return {
            "accepted": True,
            "tally": "accepted_found",
            "reason": "found by direct lookup",
            "kind": {
                "kind": "answered",
                "established": True,
                "why": f"found by direct lookup ({ran} lookups ran)",
            },
        }
    if nothing in _KIND_FOR_NOTHING:
        name, why = _KIND_FOR_NOTHING[nothing]
        return {
            "accepted": True,
            "tally": "accepted_typed_nothing",
            "reason": why,
            "kind": {"kind": name, "established": True, "why": why},
        }
    return {
        "accepted": False,
        "tally": "kept_first_nothing_found",
        "reason": "its lookups matched nothing",
    }


async def _what_is_measured(toolbox: Any, question: str) -> Dict[str, int]:
    """What sensors here measure of the question's words; an extra that costs no answer."""
    try:
        return await measured_here(toolbox, question) if hasattr(toolbox, "_specs") else {}
    except Exception as exc:
        logger.debug(f"[second_attempt] measured unknown: {type(exc).__name__}: {exc}")
        return {}


async def _what_is_held(toolbox: Any, question: str) -> str:
    """The registers and topics a question's words fit, or ""; an extra that costs no answer."""
    try:
        return await held_in_words(toolbox, question)
    except Exception as exc:
        logger.debug(f"[second_attempt] no hint of what is held: {type(exc).__name__}: {exc}")
        return ""


async def run(
    question: str,
    bus: Dict[str, Any],
    why: str = "",
    *,
    toolbox: Optional[Toolbox] = None,
    generate: Optional[Callable[..., Awaitable[Dict[str, Any]]]] = None,
    deadline_s: Optional[float] = None,
    now_local: Optional[str] = None,
    spent_in_this_step_s: float = 0.0,
    history: Sequence[Dict[str, Any]] = (),
    earlier_focus: Sequence[Dict[str, Any]] = (),
    context: str = "",
    stated: str = "",
    place_unsaid: bool = False,
    thing_unsaid: bool = False,
    time_limit_s: float = agent_loop.TIME_LIMIT_S,
    begin_with: Sequence[Tuple[str, Dict[str, Any]]] = (),
    full: str = "",
) -> Dict[str, Any]:
    """Make the attempt and judge it. Never raises; returns a record for the bus.

    ``history`` and ``earlier_focus`` are the conversation as the loop reads it
    (``loop.answer``): the turns before this one, and what the last of them had looked up.
    ``context`` is what else is known: who is asking, and the turns before those. ``stated`` is
    the part of it the answer may repeat figures from: the ranges the person has saved.
    ``begin_with`` is the lookups the question is known to need (``loop.answer``).
    ``full`` is a follow-up said in full (``in_full``): what is searched for in its place.

    ``spent_in_this_step_s`` is the time the calling step has already used: a step's duration is
    recorded when it ends, so the stage times on the bus do not yet include it.

    ``accepted`` says whether ``text`` should replace the first answer. When it is False,
    ``also_looked_at`` holds what the lookups covered, for one sentence after the first answer.
    """
    _COUNTS["wanted"] += 1
    record: Dict[str, Any] = {"ran": False, "accepted": False, "why_wanted": why}
    try:
        if deadline_s is None:
            from shared.config import settings

            deadline_s = float(settings.REQUEST_TIMEOUT_SECS)
        left = seconds_left(bus, deadline_s) - max(0.0, float(spent_in_this_step_s or 0.0))
        if left < _MIN_USEFUL_S:
            _COUNTS["skipped_no_time"] += 1
            record["reason"] = f"only {left:.0f}s of the request's deadline was left"
            logger.info(f"[second_attempt] not made: {record['reason']}")
            return record
        cap = min(time_limit_s, left)
        if toolbox is None:
            # The reader's role and id, from the RBAC session, as every lane passes them.
            toolbox = await Toolbox.live(
                role=bus.get("user_role"), user_id=bus.get("user_id"), question=question
            )
        toolbox.alone = not (history or earlier_focus)
        toolbox.asked_before = " ".join(
            str(t.get("content") or "") for t in history if t.get("role") == "user"
        )
        toolbox.in_full = full
        with_before = full or _with_what_it_goes_on_from(question, history)
        if hasattr(toolbox, "places_in"):
            named = [await toolbox.places_in(question)]
            if not any(
                re.search(r"\d", str((f.get("arguments") or {}).get("place") or ""))
                for f in earlier_focus
            ):
                # With no lookup of one room just before, "there" is a room said some turns ago.
                named.append(await toolbox.places_said_before(question, history))
            if hasattr(toolbox, "rooms_beside"):
                places = [str((f.get("arguments") or {}).get("place") or "") for f in earlier_focus]
                turns = [str(t.get("content") or "") for t in reversed(list(history))]
                named.append(await toolbox.rooms_beside(question, [*places, context, *turns]))
            if hasattr(toolbox, "_book"):
                named.append(await _what_is_held(toolbox, full or question))
            named.append(await _solved_before(toolbox, question, earlier_focus, begin_with))
            if by_meaning_on() and all(tool == _ABILITIES for tool, _ in begin_with):
                # What the assistant can do is one half of "can the lights dim by themselves?";
                # what a record says the building does by itself is the other.
                begin_with = [
                    *begin_with,
                    *await _found_by_meaning(
                        toolbox, with_before, bool(history or earlier_focus) and not full
                    ),
                ]
            named.append(question_notes.form_asked(question))
            context = "\n\n".join(x for x in (context, *named) if x)
        kinds = by_meaning.kinds_held_nowhere(toolbox, full or question) if by_meaning_on() else []
        context = "\n\n".join(x for x in (context, kinds_in_words(kinds)) if x)
        closed = (
            await closures.said(toolbox, question=full or question)
            if closures.change_the_answer(full or question, () if full else history)
            else ""
        )
        # A record of the building like any other: its dates may be repeated without a lookup.
        context, stated = ("\n\n".join(x for x in (closed, y) if x) for y in (context, stated))
        if generate is None:
            from orchestrator.llm_manager import llm_manager

            generate = llm_manager.generate_with_tools
        if now_local is None:
            from orchestrator.services.requested_interval import building_local_now

            now_local = building_local_now().strftime("%Y-%m-%d %H:%M (%A)")
        # The time it is, which the model was given: "23 people at 00:27" was sent back as a
        # figure no lookup returned, and came again as "23 people work here" (BUG-1975).
        stated = f"{stated}\n{now_local}\n{full}"
        _COUNTS["ran"] += 1
        record["ran"] = True
        about_itself = any(tool == _ABILITIES for tool, _ in begin_with)
        # "No, nobody is warned when the CO2 is high" needs no reading of the CO2.
        counted = await _what_is_measured(toolbox, question)
        measured = {} if about_itself else counted
        # How many sensors measure it stands in the notes the model is given, so it is known here:
        # "234 sensors measure the noise" was refused as a figure no lookup returned (BUG-2052).
        stated = "\n".join([stated, *(f"{n} {name} sensors" for name, n in counted.items())])
        try:
            out = await asyncio.wait_for(
                agent_loop.answer(
                    question,
                    toolbox,
                    generate,
                    now_local,
                    history=history,
                    earlier_focus=earlier_focus,
                    context=context,
                    time_limit_s=cap,
                    check=lambda text, done: objection_to(
                        text, done, question, stated, measured, kinds, full
                    ),
                    begin_with=begin_with,
                    may_ask=bool(place_unsaid or thing_unsaid or history or earlier_focus),
                    last_look=(
                        *(((SEARCH, {"text": with_before}),) if by_meaning_on() else ()),
                        ("find_facility_or_topic", {"text": with_before}),
                        ("search_documents", {"query": with_before}),
                    ),
                    reread=(
                        (lambda text: reread.read(question, text, history, full))
                        if reread.on()
                        else None
                    ),
                ),
                timeout=cap,
            )
        except asyncio.TimeoutError:
            out = {"outcome": agent_loop.TIME_LIMIT, "answer": "", "steps": [], "established": {}}
        steps = out.get("steps") or []
        out["answer"] = in_plain_words(str(out.get("answer") or ""), steps)
        binding = bind(str(out.get("answer") or ""), steps, question, stated)
        verdict = decide(out, binding, place_unsaid, thing_unsaid)
        if verdict["tally"] == "rejected_unbound_figure":
            shorter = without_the_loose(out["answer"], binding.get("unbound") or [])
            checked = bind(shorter, steps, question, stated) if shorter else {}
            if checked.get("checked") and not checked.get("unbound_figures"):
                again = decide({**out, "answer": shorter}, checked, place_unsaid, thing_unsaid)
                if again["accepted"]:
                    record["left_out"] = binding.get("unbound")
                    out["answer"], binding, verdict = shorter, checked, again
                    _COUNTS["sentence_left_out"] += 1
        unheld = kind_given_as_held(out["answer"], kinds) if verdict["accepted"] else ""
        if unheld and not verdict.get("text"):
            # Told once and said again: the sentence is written here.
            why = f"nothing the building holds has a word of a {unheld}"
            verdict = {
                "accepted": True,
                "tally": "kind_not_held",
                "reason": why,
                "kind": {"kind": "not_in_model", "established": True, "why": why},
                "text": f"This building's records, documents and places say nothing of a {unheld}, "
                "so I have nothing to tell you about one.",
            }
        _COUNTS[verdict["tally"]] = _COUNTS.get(verdict["tally"], 0) + 1
        if out.get("told_to_correct"):
            _COUNTS["told_to_correct"] += 1
            _COUNTS["corrected"] += int(bool(verdict["accepted"]))
            record["told_to_correct"] = out["told_to_correct"]
        if out.get("another_thing"):
            record["another_thing"] = out["another_thing"]
            _COUNTS["read_again"] += 1
            _COUNTS["answered_after_that"] += int(bool(verdict["accepted"]))
        _uses_the_models_text = bool(verdict["accepted"]) and not verdict.get("text")
        if _uses_the_models_text:
            form = question_notes.form_asked(question)
            rooms = "" if form else rooms_left_out(question, out["answer"], steps)
            more = await closures.last_word(toolbox, question, out["answer"], steps)
            text = without_the_question(without_repeated_lines(out["answer"]), question)
            text = in_its_currency(in_the_right_half(text, question, steps), question, steps)
            text = with_the_dates_gone_by(abilities.said_that_nothing_changed(question, text))
            text = without_a_verdict_in_law(full or question, with_the_right_weekday(text))
            said = [moments_in_words(text), rooms, more]
            out["answer"] = (" " if form else "\n\n").join(x for x in said if x)
        record.update(
            {
                "accepted": bool(verdict["accepted"]),
                "reason": verdict["reason"],
                "text": (
                    str(verdict.get("text") or out.get("answer") or "")
                    if verdict["accepted"]
                    else ""
                ),
                "declined_with": _declined_with(out, verdict, binding, steps),
                "kind": verdict.get("kind"),
                "outcome": out.get("outcome"),
                "model_calls": out.get("model_calls"),
                "tool_calls": out.get("tool_calls"),
                "seconds": out.get("seconds"),
                "searched": out.get("searched") or [],
                "also_looked_at": looked_at(steps),
                "focus": out.get("focus") or [],
                "established": out.get("established") or {},
                "binding": {k: v for k, v in binding.items() if k != "report"},
                "claim_binding": binding.get("report") if _uses_the_models_text else None,
                "error": out.get("error") or "",
                # The tool results themselves, for the evidence record and the claim binder of
                # the response step. Only when the MODEL's answer was accepted: an unaccepted
                # attempt's rows, and the rows gathered before a policy refused, are not
                # evidence for the answer that is sent.
                "steps": steps if _uses_the_models_text else [],
            }
        )
        logger.info(
            f"[second_attempt] {'ACCEPTED' if record['accepted'] else 'not accepted'}: "
            f"{record['reason']} ({out.get('tool_calls')} lookups, {out.get('seconds')}s; "
            f"since start {counts()})"
        )
    except Exception as exc:  # the first answer must survive anything that happens here
        _COUNTS["error"] += 1
        record["reason"] = f"direct lookups failed: {type(exc).__name__}: {str(exc)[:200]}"
        logger.warning(f"[second_attempt] {record['reason']}", exc_info=True)
    return record


#: The lookup of what the assistant itself can do (``abilities``).
_ABILITIES = "what_can_be_done"

#: What a person is told in place of a tool's name.
_TOOLS_IN_WORDS = {
    "read_now": "the readings", "read_period": "the readings", "read_over_time": "the readings",
    "rank_places": "the readings", "compare_with_usual": "the readings",
    "what_else_changed": "the readings", "do_they_move_together": "the readings",
    "find_rooms": "the building's records",
    "find_places": "the building model", "find_record": "the building's records",
    "query_records": "the building's records", "query_events": "the building's log",
    "query_tables": "the building's records",
    "what_is_wrong_now": "the building's records", "what_is_due": "the building's records",
    "what_changed": "the building's records",
    "what_is_measured": "the list of sensors", "what_is_usual": "the readings",
    "what_can_be_done": "the assistant's own settings",
    "about_this_building": "the building model",
    "find_facility_or_topic": "the building's description",
    "search_documents": "the building's documents",
    "search_everything": "the building's records",
}  # fmt: skip
_TOOL_SAID_RE = re.compile(
    r"(?:\b(?:the|a)\s+)?[`*]*\b(" + "|".join(_TOOLS_IN_WORDS) + r")\b[`*]*(?:\(\))?"
    r"(?:\s+(?:results?|tool|lookup|output|call|data)\b)?"
)
#: "...which can be retrieved with read_now for the current value, read_period for a range":
#: a sentence that lists tools says how the assistant works, and nothing of the building.
_SENTENCE_RE = re.compile(r"[^.!?\n]+(?:[.!?](?!\s|$)[^.!?\n]*)*(?:[.!?]+|(?=\n)|$)[ \t]*")


def _without_lists_of_tools(text: str) -> str:
    kept = _SENTENCE_RE.sub(
        lambda m: "" if len(set(_TOOL_SAID_RE.findall(m.group(0)))) > 1 else m.group(0), text
    )
    return kept.rstrip() if len(kept.split()) >= 5 else text


#: "The tool returned the following examples": the person asked the building, not a tool.
_THE_TOOL_RE = re.compile(
    r"\bthe\s+tool(?=(?:['’]s)?\s+(?:result|output|return|show|says|gave|gives|did|does|list|found)\w*)",
    re.IGNORECASE,
)
_FIELD_SAID_RE = re.compile(r"[`*]*\b[a-z]+(?:_[a-z0-9]+)+\b[`*]*")
#: "There are no about_hours_above values": told where the result had no such field. Three or more
#: small words joined are a field's name; "pump_a" and "ahu_3_status" may be somebody's own.
_SURELY_A_FIELD_RE = re.compile(r"^[`*]*[a-z]+(?:_[a-z]+){2,}[`*]*$")


#: "...the requested details.I'm sorry": two messages of one reply, joined without a space.
_RUN_ON_RE = re.compile(r"(?<=[a-z][.!?])(?=(?:I|The|There|No|It|This|These|You|If|In)\b)")


#: How near the best find must be when the question is about readings, which are not in the
#: index, or leans on the turn before and does not say itself what it is about.
_NEAR_ALL_THE_SAME = 0.80


def _with_what_it_goes_on_from(question: str, history: Sequence[Dict[str, Any]]) -> str:
    """The question; one of few telling words after another, with the questions before it.

    "Do we have a certificate for that?", after "how green is this building?", found the
    certificates of the fire alarm and was answered yes. "Were there any problems?", two turns
    after "when was the last fire drill?", was answered with every fault of the building.
    """
    said = question
    if len(by_meaning.stems(question)) > 1:
        return said
    asked = [str(t.get("content") or "") for t in history if t.get("role") == "user"]
    for before in reversed(asked[-3:]):
        said = f"{before} {said}".strip()
        if len(by_meaning.stems(before)) > 0:
            break
    return said


async def _found_by_meaning(
    toolbox: Any, question: str, follows: bool
) -> List[Tuple[str, Dict[str, Any]]]:
    """The search made before the model is asked, or [] when nothing held is near the question."""
    if follows and len(by_meaning.stems(question)) < 2:
        return []  # "which door most", with nothing said before it
    try:
        least = _NEAR_ALL_THE_SAME if follows or await _what_is_measured(toolbox, question) else 0.0
        if least and not await by_meaning.nearest(toolbox, question, least):
            return []
        found = await toolbox.search_everything(question)
    except Exception as exc:  # a help, never a reason to fail a turn
        logger.warning(f"[second_attempt] no search by meaning: {type(exc).__name__}: {exc}")
        return []
    return [(SEARCH, {"text": question})] if found.get("status") == OK else []


async def _solved_before(
    toolbox: Any, question: str, earlier: Sequence[Any], known: Sequence[Any]
) -> str:
    """How questions like this one are looked up, unless the lookup is settled already."""
    from shared.config import settings

    if earlier or known or not getattr(settings, "AGENT_EXAMPLES_ENABLED", False):
        return ""
    return await examples.in_words(question, getattr(toolbox, "embed_many", None))


def in_plain_words(text: str, steps: Sequence[Dict[str, Any]]) -> str:
    """An answer without the names of tools and of the fields in their results.

    "This time is taken from the read_period result", and "the alarms_most_urgent_first list
    returned by what_is_wrong_now", were told to people (BUG-1914). A field's name is taken
    only when a result has it: an asset may be called Lift_Main.
    """
    text = without_the_working(text)
    text = _THE_TOOL_RE.sub(lambda m: "The lookup" if m.group(0)[0] == "T" else "the lookup", text)
    text = _RUN_ON_RE.sub(" ", text)
    if "_" not in text:
        return text
    fields: Set[str] = set()

    def _collect(value: Any) -> None:
        if isinstance(value, dict):
            fields.update(str(k) for k in value)
            for v in value.values():
                _collect(v)
        elif isinstance(value, list):
            for v in value:
                _collect(v)

    for step in steps:
        _collect(step.get("result"))
    text = _without_lists_of_tools(text)
    text = _TOOL_SAID_RE.sub(lambda m: _TOOLS_IN_WORDS[m.group(1)], text)
    return _FIELD_SAID_RE.sub(
        lambda m: (
            m.group(0).strip("`*").replace("_", " ")
            if m.group(0).strip("`*") in fields or _SURELY_A_FIELD_RE.match(m.group(0))
            else m.group(0)
        ),
        text,
    )


def also_looked_sentence(record: Dict[str, Any]) -> str:
    """One sentence for the end of a first answer that stands, or "" when there is nothing to say."""
    things = [t for t in (record.get("also_looked_at") or []) if t]
    if not record.get("ran") or record.get("accepted") or not things:
        return ""
    listed = "; ".join(things[:4])
    return f"\n\n_I also looked directly at {listed}, and that did not give an answer either._"


def with_sentence(text: str, sentence: str) -> str:
    """``sentence`` placed at the end of the ANSWER: before the suggestions and sources footers."""
    if not sentence:
        return text
    cut = text.find("\n\n---\n")
    if cut <= 0:
        return text + sentence
    return text[:cut] + sentence + text[cut:]


def summary(record: Dict[str, Any]) -> Dict[str, Any]:
    """The attempt as it is returned with the answer: what happened, never the rows."""
    keep = (
        "ran",
        "accepted",
        "reason",
        "why_wanted",
        "started_early",
        "outcome",
        "model_calls",
        "tool_calls",
        "seconds",
        "searched",
        "established",
        "binding",
        "told_to_correct",
        "error",
    )
    return {key: record[key] for key in keep if key in record}


def sources_from(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Evidence-record sources for the lookups that returned something, each store once."""
    seen: Dict[str, Dict[str, Any]] = {}

    def add(source_id: str, label: str, kind: str) -> None:
        seen.setdefault(
            source_id,
            {
                "source_id": source_id,
                "label": label,
                "kind": kind,
                "store": source_id,
                "simulated": None,
                "observed_at": None,
                "effective_at": None,
                "owner": "",
                "authority": "",
                "record_version": "",
                "calibration_state": "unknown",
                "spatial_adequacy": "ungraded",
            },
        )

    for step in steps:
        if step.get("status") != OK:
            continue
        tool, result = step.get("tool"), step.get("result") or {}
        for store in result.get("_series") or []:
            add(f"store:{store}", str(store).replace("_", " ").title(), "sensor")
        if tool == "search_documents":
            for passage in result.get("passages") or []:
                name = str(passage.get("document") or "")
                if name:
                    add(f"document:{name}", name, "document")
        elif tool in (
            "find_places", "find_rooms", "find_record", "query_records", "find_facility_or_topic",
            "what_is_wrong_now", "what_is_due", "what_is_measured", "about_this_building",
            "what_changed", "query_tables", "search_everything",
        ):  # fmt: skip
            add("ontology", "Building model", "building_model")
    return list(seen.values())


def amend_evidence_record(
    record: Optional[Dict[str, Any]],
    attempt: Dict[str, Any],
    retrieved_at: Optional[datetime] = None,
    first: bool = False,
) -> Dict[str, Any]:
    """The turn's evidence record, restated for an ACCEPTED attempt (``first``: no lane ran).

    The first attempt's record describes a turn that did not answer. Left as it was, the panel
    under the new answer would say "the evidence could not support an answer" above a figure.
    Only what the lookups establish is restated: the kind of claim, the sources that returned
    something, and how the answer was reached. Everything the first record held about scope,
    access and gates is kept.
    """
    out = dict(record or {})
    steps = attempt.get("steps") or []
    kind = (attempt.get("kind") or {}).get("kind")
    if kind == "answered":
        used_statistic = any(
            s.get("tool")
            in (
                "read_period",
                "compare",
                "compare_with_usual",
                "rank_places",
                "read_over_time",
                "what_is_usual",
            )
            and s.get("status") == OK
            for s in steps
        )
        out["status"] = "calculated" if used_statistic else "observed"
        out["operation"] = "calculation" if used_statistic else "observation"
        out["not_assessable_reason"] = ""
    else:
        out["status"], out["operation"] = "not_assessable", ""
        out["not_assessable_reason"] = str(attempt.get("reason") or "")
    sources = sources_from(steps)
    if sources:
        out["sources"] = sources
    out["source_tier"] = "measurement" if any(s["kind"] == "sensor" for s in sources) else ""
    out["analysis_method"] = (
        f"direct lookups{'' if first else ', made after the first attempt did not answer'} "
        f"({attempt.get('tool_calls') or 0} lookups)"
    )
    stamp = (retrieved_at or datetime.utcnow()).replace(microsecond=0)
    out["retrieved_at"] = stamp.isoformat() + "Z"
    return out
