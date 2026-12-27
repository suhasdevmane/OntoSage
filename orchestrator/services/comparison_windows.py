# -*- coding: utf-8 -*-
"""Two periods named in one question, resolved as two windows (W1-04).

WHAT WAS MISSING, MEASURED 2026-09-23
--------------------------------------
    "Compare the average CO2 in room 5.01 this week against last week."
    -> "The data set only contains hourly averages for a 14-hour window, not weekly totals ...
        the available data does not allow a comparison of this week's average CO2 to last
        week's."

    "How does energy use yesterday compare with the same day last week?"
    -> "I couldn't answer that from Abacws Building's records."

The first answer is honest and the second is a decline, and both have the same cause: ONE
window is resolved per turn, so the baseline period is never fetched and there is nothing to
compare against. The arithmetic was never the gap.

WHAT ALREADY EXISTED, AND IS NOT REBUILT HERE
----------------------------------------------
`evidence/matched_comparison.py` (V6-T41) already compares two series like with like: it pairs
samples on hour-of-day and weekday so a Tuesday afternoon meets Tuesday afternoons, DISCARDS
what it cannot pair and says how many, reports the effect with a confidence interval, and names
the confounders it could not adjust for. It had exactly one caller. This module's whole job is
to produce the second series for it.

`aggregate_lane.resolve_window` already turns "this week", "last week", a calendar day or
"the last N hours" into a store-clock window, timezone-correctly. It is reused verbatim for
each half rather than reimplemented -- a second reading of "this week" would be a second answer
to a question that already has one owner, which is the defect shape this repo keeps paying for.

HOW A BASELINE IS RESOLVED, AND WHY THE SHIFT IS THE FALLBACK AND NOT THE RULE
------------------------------------------------------------------------------
A baseline phrase that names a period outright ("last week", "March") is resolved by the same
function as the current window. Only when that fails does this fall back to SHIFTING the
current window back by the span the phrase names -- which is what "the same day last week"
means and what no calendar parser would get from those four words. The shift preserves the
current window's length and its position within the period, so "yesterday vs the same day last
week" compares one day against one day, not one day against seven.

BUILDING-AGNOSTIC. No building, zone, sensor or timezone is named here; the timezone is the
caller's and the clock is `requested_interval`'s.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional, Tuple

from shared.utils import get_logger

logger = get_logger(__name__)

#: The connectives people put between two periods. The question is split at the FIRST one, so
#: everything before it describes the current period and everything after it the baseline.
#:
#: "than" earns its place from "is it warmer than last month"; "from" does NOT, because
#: "readings from last week" names one period, not two.
_SPLIT_RE = re.compile(
    # "compare(d|s) with/to/against" covers both "energy use yesterday COMPARED WITH last week"
    # and "how does energy use yesterday COMPARE WITH the same day last week" -- the second is
    # the commoner spoken form and matching only the past participle missed it entirely.
    r"\s+(?:compares?d?\s+(?:with|to|against)|as\s+compared\s+to|versus|vs\.?|against|"
    r"than|relative\s+to|but\s+for)\s+",
    re.IGNORECASE,
)

#: "compare X with Y" / "compare X and Y" -- the verb-first shape, where the connective is a
#: bare "with"/"and" that would be far too common to split on unconditionally.
_COMPARE_LEAD_RE = re.compile(r"^\s*compare\b", re.IGNORECASE)
_LEAD_SPLIT_RE = re.compile(r"\s+(?:with|and|to)\s+", re.IGNORECASE)

#: A baseline phrase that names no period of its own but names a SPAN to step back by. The
#: number is optional: "last week" is one week.
_SHIFT_RE = re.compile(
    r"\b(?:the\s+)?(?:same\s+\w+\s+)?"
    r"(?:last|previous|prior|preceding)\s+(?:(\d+)\s+)?"
    r"(day|days|week|weeks|month|months|quarter|quarters|year|years)\b",
    re.IGNORECASE,
)

#: A whole-period word on its own ("a year ago", "12 months ago").
_AGO_RE = re.compile(
    r"\b(?:(\d+)\s+)?(day|days|week|weeks|month|months|quarter|quarters|year|years)\s+(?:ago|earlier|before)\b",
    re.IGNORECASE,
)

#: "the day before" / "the week before" (BUG-1547): one unit back. "Was yesterday warmer than the
#: day before on floor 4?" resolved no baseline and answered that the day before had no reading.
_BEFORE_RE = re.compile(
    r"\b(?:the\s+)?(day|week|month|quarter|year)\s+before\b(?!\s+(?:yesterday|last))",
    re.IGNORECASE,
)

_DAYS = {"day": 1, "week": 7, "month": 30, "quarter": 91, "year": 365}

#: How close in length two periods must be to be compared as given. A calendar month
#: against a calendar month varies by up to 10%, and a day against a week does not come
#: close, which is the case this exists to reject.
LENGTH_TOLERANCE = 0.8


@dataclass
class WindowPair:
    """The two periods an answer must state. ``shifted`` records how the baseline was found."""

    current: object  # aggregate_lane.Window
    baseline: object  # aggregate_lane.Window
    #: True when the baseline was derived by stepping the current window back rather than by
    #: reading a period out of the words. Worth saying in the answer: a derived baseline is an
    #: interpretation of the question, and a reader who meant something else should be able to see
    #: that it was interpreted.
    shifted: bool = False
    shift_phrase: str = ""
    #: The question each period is asked as, when the reader's own words would make the
    #: aggregate lane refuse it ("has it GONE UP since..." is, correctly, not a summary).
    lane_question: str = ""
    #: True when the reader WROTE OUT both periods (`clock_pair`). Neither is "now" and neither
    #: is a baseline, so the answer names each by the reader's own words and never says
    #: "now against before". ``part_names`` holds the short name of each, in the order written.
    named_parts: bool = False
    part_names: Tuple[str, str] = ("", "")


def split_question(question: str) -> Optional[Tuple[str, str]]:
    """``(current_phrase, baseline_phrase)``, or None when the question names one period."""
    q = " ".join(str(question or "").split())
    if not q:
        return None
    parts = _SPLIT_RE.split(q, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    if _COMPARE_LEAD_RE.search(q):
        # "Compare the average CO2 this week with last week" -- only split on a bare with/and
        # when the sentence opens with the verb, so "the rooms with no sensor and the ones
        # without data" is never torn in half.
        parts = _LEAD_SPLIT_RE.split(q, maxsplit=1)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            return parts[0].strip(), parts[1].strip()
    # "Is floor 3 warmer THIS WEEK OR LAST WEEK?" (BUG-1598): a choice between two periods. Split
    # on "or" only when what follows it opens with a period word, so "CO2 or temperature" and
    # "room 1.06 or 1.07" are never torn into periods.
    parts = _OR_PERIOD_RE.split(q, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    return None


_OR_PERIOD_RE = re.compile(
    r"\s+or\s+(?=(?:last|previous|the\s+previous|the\s+week\s+before|the\s+day\s+before|"
    r"yesterday|the\s+same\s+(?:day|week|month))\b)",
    re.IGNORECASE,
)


def shift_for(phrase: str) -> Optional[Tuple[timedelta, str]]:
    """How far back a baseline phrase steps, and the words it was read from."""
    text = str(phrase or "")
    for rx in (_SHIFT_RE, _AGO_RE, _BEFORE_RE):
        m = rx.search(text)
        if not m:
            continue
        if rx is _BEFORE_RE:
            n, unit = 1, m.group(1).lower()
        else:
            n = int(m.group(1)) if m.group(1) else 1
            unit = m.group(2).rstrip("s")
        days = _DAYS.get(unit)
        if not days:
            continue
        return timedelta(days=n * days), m.group(0).strip()
    return None


def _span_words(delta: timedelta) -> str:
    """ "7 days" / "24 hours" — the length of a period, for a label a reader can check."""
    days = delta.days
    if days >= 1:
        return f"{days} day" + ("s" if days != 1 else "")
    hours = max(1, round(delta.total_seconds() / 3600))
    return f"{hours} hour" + ("s" if hours != 1 else "")


def _span(window) -> Optional[Tuple[datetime, datetime]]:
    from orchestrator.services.aggregate_lane import _stamp

    a, b = _stamp(getattr(window, "start", None)), _stamp(getattr(window, "end", None))
    return (a, b) if a and b else None


_THIS_PART_RE = re.compile(
    r"\b(?:this|tonight'?s?)\s+(morning|afternoon|evening)\b|\btonight\b", re.I
)


def _part_day_pair(
    current_text: str, baseline_text: str, tz_name: Optional[str], now: Optional[datetime]
) -> Optional[WindowPair]:
    """Two PARTS of days compared like for like ("this morning vs yesterday morning"), or None.

    BUG-1529: "Compare CO2 in room 1.06 this morning with yesterday morning" fetched this morning
    only and said yesterday morning had no data -- `resolve_window` reads whole days, so "this
    morning" resolved to nothing and "yesterday morning" to all of yesterday. A part of a day has
    no undisputed boundary, which is why the single-period resolver refuses it; a COMPARISON does
    not need one, only the SAME one on both sides. The hours are the events lane's own definition
    (one definition, `event_query_service._PARTS`), stated in each label, and when the current part
    is still in progress both sides are cut at the same time of day.
    """
    from orchestrator.services.aggregate_lane import STAMP, Window, resolve_window
    from orchestrator.services.event_query_service import _part_of_day

    part_cur = _part_of_day(current_text.lower())
    part_base = _part_of_day(baseline_text.lower())
    if not (part_cur or part_base):
        return None
    if part_cur and part_base and part_cur[:2] != part_base[:2]:
        return None  # "this morning vs yesterday evening" compares different hours on purpose
    part = part_cur or part_base

    def _day(text: str):
        day_text = _THIS_PART_RE.sub(" today ", text)
        return resolve_window(day_text, None, None, tz_name, now=now)

    cur_day, base_day = _day(current_text), _day(baseline_text)
    if not cur_day or not base_day or cur_day.latest or base_day.latest:
        return None
    cur_span, base_span = _span(cur_day), _span(base_day)
    if not cur_span or not base_span or cur_span[0] == base_span[0]:
        return None
    if (cur_span[1] - cur_span[0]) > timedelta(hours=25):
        return None  # a part of a WEEK is not a part of a day
    h0, h1, label = part
    cur_start = cur_span[0] + timedelta(hours=h0)
    cur_end = cur_span[0] + timedelta(hours=h1) - timedelta(seconds=1)
    base_start = base_span[0] + timedelta(hours=h0)
    base_end = base_span[0] + timedelta(hours=h1) - timedelta(seconds=1)
    from orchestrator.services.requested_interval import store_now

    at = now or store_now()
    so_far = ""
    if cur_start <= at < cur_end:
        elapsed = at - cur_start
        cur_end, base_end = at, base_start + elapsed
        so_far = " so far"
    elif at < cur_start:
        return None  # the current part has not started; there is nothing to compare yet

    def _label(start: datetime, end: datetime) -> str:
        from orchestrator.services.requested_interval import to_local

        try:
            ls, le = to_local(start, tz_name), to_local(end, tz_name)
        except Exception:  # pragma: no cover - a label in store time is still a true label
            ls, le = start, end
        return f"{label}{so_far}, {ls:%a %d %b %H:%M}–{le:%H:%M} (building time)"

    return WindowPair(
        current=Window(
            cur_start.strftime(STAMP), cur_end.strftime(STAMP), _label(cur_start, cur_end)
        ),
        baseline=Window(
            base_start.strftime(STAMP), base_end.strftime(STAMP), _label(base_start, base_end)
        ),
    )


#: "Has the CO2 in lab 2.05 GONE UP SINCE THIS MORNING?" (BUG-1593): a change from this morning to
#: now. The trend lane read a stale sample and said no morning reading existed.
_CHANGE_WORDS = (
    r"(?:gone|went|go|goes)\s+(?:up|down)|risen|rose|fallen|fell|dropped|climbed|"
    r"increased|decreased|changed|got\s+(?:higher|lower|warmer|colder|worse|better)"
)
_SINCE_MORNING_RE = re.compile(
    rf"\b(?:{_CHANGE_WORDS})\b.{{0,40}}\bsince\s+(?:this\s+morning|first\s+thing"
    r"(?:\s+this\s+morning)?)\b",
    re.IGNORECASE,
)
#: The MORNING's hours, from the one definition the events lane uses.
_MORNING_HOURS = (6, 12)


def since_morning_pair(
    question: str, tz_name: Optional[str] = None, now: Optional[datetime] = None
) -> Optional[WindowPair]:
    """The last hour against this morning so far, or None when the question is not that shape.

    "Has it gone up since this morning?" compares where the quantity is NOW with where it was
    this morning. Now is the last hour (one reading is a snapshot, and the lane refuses to
    subtract snapshots); this morning is 06:00 until the last hour began, so the two never
    overlap. Before 07:00 there is no morning to compare with yet, and None is returned.
    """
    if not _SINCE_MORNING_RE.search(question or ""):
        return None
    from orchestrator.services.aggregate_lane import STAMP, Window
    from orchestrator.services.requested_interval import store_now, to_local, to_store

    at = now or store_now()
    local_now = to_local(at, tz_name)
    m0 = local_now.replace(hour=_MORNING_HOURS[0], minute=0, second=0, microsecond=0)
    m1 = local_now.replace(hour=_MORNING_HOURS[1], minute=0, second=0, microsecond=0)
    cur_local = local_now - timedelta(hours=1)
    if cur_local <= m0:
        return None
    base_end_local = min(m1, cur_local)
    core = re.sub(rf"\b(?:{_CHANGE_WORDS})\b", " ", question or "", flags=re.IGNORECASE)
    core = re.sub(
        r"\bsince\s+(?:this\s+morning|first\s+thing(?:\s+this\s+morning)?)\b",
        " ",
        core,
        flags=re.IGNORECASE,
    )
    core = re.sub(r"^\s*(?:has|have|did|is|are|was)\s+", "", core, flags=re.IGNORECASE)
    core = " ".join(core.replace("?", " ").split())
    return WindowPair(
        current=Window(
            to_store(cur_local, tz_name).strftime(STAMP),
            at.strftime(STAMP),
            f"the last hour, {cur_local:%H:%M}–{local_now:%H:%M} (building time)",
        ),
        baseline=Window(
            to_store(m0, tz_name).strftime(STAMP),
            to_store(base_end_local, tz_name).strftime(STAMP),
            f"this morning, {m0:%H:%M}–{base_end_local:%H:%M} (building time)",
        ),
        lane_question=f"What was the average of {core}?",
    )


#: "yesterday at the same time", "this time yesterday", "the same time last week" (2026-11-07):
#: a follow-up "how does that compare with yesterday at the same time?" fetched the whole of
#: yesterday and then said "the data set does not include a reading from yesterday at the same
#: time", over readings every five minutes.
_SAME_TIME_RE = re.compile(
    r"\b(?:(?:at\s+)?(?:the\s+)?same\s+time|this\s+time)\s+(yesterday|last\s+week)\b"
    r"|\b(yesterday|last\s+week)\s+at\s+(?:the\s+)?same\s+time\b",
    re.IGNORECASE,
)
_COMPARE_FRAME_RE = re.compile(
    r"\bhow\s+(?:does|do|did|is|was)\b|\bcompare[sd]?(?:\s+(?:with|to|against))?\b|"
    r"^\s*(?:is|was|are|were|has|have)\b|"
    r"\b(?:higher|lower|warmer|colder|cooler|hotter|noisier|quieter|busier|more|less)\s+than\b|"
    r"\b(?:with|to|against|than)\s*$",
    re.IGNORECASE,
)


def same_time_pair(
    question: str, tz_name: Optional[str] = None, now: Optional[datetime] = None
) -> Optional[WindowPair]:
    """The last hour against the same hour a day (or a week) earlier, or None."""
    m = _SAME_TIME_RE.search(question or "")
    if not m:
        return None
    from orchestrator.services.aggregate_lane import STAMP, Window
    from orchestrator.services.requested_interval import store_now, to_local, to_store

    back = (
        timedelta(days=7)
        if "week" in (m.group(1) or m.group(2) or "").lower()
        else timedelta(days=1)
    )
    at = now or store_now()
    local_now = to_local(at, tz_name)
    cur_local = local_now - timedelta(hours=1)
    base0, base1 = cur_local - back, local_now - back
    core = _SAME_TIME_RE.sub(" ", question or "")
    core = _COMPARE_FRAME_RE.sub(" ", core)
    core = " ".join(core.replace("?", " ").split()).strip(" ,.")
    when = "the same hour a week earlier" if back.days == 7 else "the same hour yesterday"
    return WindowPair(
        current=Window(
            to_store(cur_local, tz_name).strftime(STAMP),
            at.strftime(STAMP),
            f"the last hour, {cur_local:%H:%M}–{local_now:%H:%M} (building time)",
        ),
        baseline=Window(
            to_store(base0, tz_name).strftime(STAMP),
            to_store(base1, tz_name).strftime(STAMP),
            f"{when}, {base0:%a %d %b %H:%M}–{base1:%H:%M} (building time)",
        ),
        lane_question=f"What was the average of {core}?" if core else "",
    )


# ── TWO CLOCK WINDOWS WRITTEN OUT ON ONE DAY (plan of 24 December 2026, W1) ─────────────────
#
#   "On 4 August 2026, was the average temperature in Room 0.06 higher in the morning (09:00 to
#    12:00) or in the afternoon (13:00 to 17:00)?"
#   -> "The available data provides only a single average temperature of 23.88 °C for the day;
#       separate morning and afternoon averages are not available."
#
# Keyed benchmark, bldg1, three runs: 0 of 9. The log shows why. The SQL stage read the FIRST
# clock span as the window, this module found no pair (none of its connectives sits between two
# clock spans), and a narration was handed one window's mean, which it then called the day's.
# Every part needed was already here: the lane that fetches a window, the hook that runs it
# twice. What was missing was reading two windows out of one sentence.
#
# The periods are the reader's own, so nothing is shifted, interpreted or made the same length:
# they asked about 09:00 to 12:00 and 13:00 to 17:00, and each figure is stated beside its period.

#: How often `clock_pair` paired two written-out windows, so its reach can be read off a run.
_CLOCK_PAIR_COUNTS = {"paired": 0, "no_lane_question": 0}

_PART_WORD_RE = re.compile(r"\b(morning|afternoon|evening|night)\b", re.IGNORECASE)
_PART_PHRASE_RE = re.compile(
    r"\b(?:(?:in|during|for)\s+)?(?:the\s+)?(?:morning|afternoon|evening|night)\b", re.IGNORECASE
)
#: The choice between the two periods. A question asked of ONE period does not hold it.
_CHOICE_WORDS_RE = re.compile(
    r"\bcompare[sd]?\b|\bwhen\s+(?:was|were|is|did)\b|"
    r"\b(?:higher|lower|warmer|cooler|colder|hotter|louder|noisier|quieter|brighter|darker|"
    r"busier|greater|bigger|smaller|worse|better)\b",
    re.IGNORECASE,
)
#: "... Which period was higher?": a closing sentence that only restates the choice.
_WHICH_TAIL_RE = re.compile(r"(?:^|(?<=[.?!:;,]))\s*which\b[^.?!]*[.?!]?\s*$", re.IGNORECASE)
_ORPHAN = r"(?:from|between|or|with|and|versus|vs\.?|against|than|to)"
#: A connective left with nothing on one side of it once the periods are taken out.
_ORPHAN_RE = re.compile(
    rf"\b{_ORPHAN}\b\s*(?=[,.:;?!]|$)|(?:^|(?<=[,.:;?!]))\s*{_ORPHAN}\b", re.IGNORECASE
)
_LEAD_AUX_RE = re.compile(
    r"^[\s,.:;]*(?:(?:was|were|is|are|did|does|do|has|have|had)\b\s*)?", re.IGNORECASE
)


def clock_pair_counts() -> dict:
    """How often two written-out clock windows were paired, and how often no question was built."""
    return dict(_CLOCK_PAIR_COUNTS)


def _clock_windows_enabled() -> bool:
    """Whether two clock windows on one day are compared (``COMPARISON_CLOCK_WINDOWS_ENABLED``)."""
    try:
        from shared.config import settings

        return bool(getattr(settings, "COMPARISON_CLOCK_WINDOWS_ENABLED", False))
    except Exception:  # pragma: no cover - a module loaded without the settings keeps it off
        return False


def _one_period_question(text: str, spans) -> str:
    """The question as it would be asked of ONE of its periods, or "" when none can be built.

    The reader's sentence holds a choice ("higher in the morning or the afternoon", "compare ...
    with ...", "when was ..."), and each of those words makes the aggregate lane read it as
    something other than a statistic over a window. Taken out, what is left is the statistic,
    the quantity, the place and the day. Checked against the lane's own parser, so a sentence
    this cannot reduce is left to the lane as the reader wrote it.
    """
    from orchestrator.services.aggregate_lane import parse_intent

    core = text
    for m in sorted(spans, key=lambda s: s.start(), reverse=True):
        core = core[: m.start()] + " " + core[m.end() :]
    core = re.sub(r"\(\s*\)", " ", core)
    core = _WHICH_TAIL_RE.sub(" ", core)
    core = _PART_PHRASE_RE.sub(" ", core)
    core = _CHOICE_WORDS_RE.sub(" ", core)
    for _ in range(4):  # "from ... with ..." leaves two, the second only once the first has gone
        tidied = _ORPHAN_RE.sub(" ", " ".join(core.split()))
        tidied = re.sub(r"\s+([,.:;?!])", r"\1", tidied)
        if tidied == core:
            break
        core = tidied
    core = _LEAD_AUX_RE.sub("", core).strip(" ,.:;?!")
    core = " ".join(core.split())
    if not core:
        return ""
    for candidate in (f"What was {core}?", f"What was the average of {core}?"):
        if parse_intent(candidate) is not None:
            return candidate
    return ""


def clock_pair(
    question: str, tz_name: Optional[str] = None, now: Optional[datetime] = None
) -> Optional[WindowPair]:
    """Two clock windows the reader wrote out on one day, as two periods, or None.

    ``now`` is on the stores' clock, as everywhere in this module. The first window written is
    ``current`` and the second ``baseline``; with ``named_parts`` set the answer treats them as
    two named periods and uses neither word.
    """
    if not _clock_windows_enabled():
        return None
    from orchestrator.services.aggregate_lane import STAMP, Window
    from orchestrator.services.requested_interval import (
        _TIME_SPAN,
        clock_windows_of_one_day,
        to_local,
    )

    text = str(question or "")
    low = text.lower()
    try:
        windows = clock_windows_of_one_day(
            text, tz_name, now=to_local(now, tz_name) if now is not None else None
        )
    except Exception as exc:  # a reading that fails names no pair; the lane stays as it was
        logger.debug(f"[comparison_windows] clock windows not read: {exc}")
        return None
    if not windows:
        return None
    spans = list(_TIME_SPAN.finditer(low))
    source = text if len(text) == len(low) else low

    # The reader's own name for each window, when each has one of its own just before it.
    words, previous = [], 0
    for m in spans:
        found = _PART_WORD_RE.findall(low[previous : m.start()])
        words.append(found[-1] if found else "")
        previous = m.end()
    if not all(words) or words[0] == words[1]:
        words = ["", ""]

    def _clock(minutes: int) -> str:
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    built, names = [], []
    for (start, end, t0, t1), word in zip(windows, words):
        day = to_local(datetime.strptime(start, STAMP), tz_name)
        hours = f"{_clock(t0)}–{_clock(t1)}"
        names.append(f"the {word}" if word else hours)
        head = f"the {word}, " if word else ""
        built.append(Window(start, end, f"{head}{day:%a %d %b} {hours} (building time)"))

    lane_question = _one_period_question(source, spans)
    _CLOCK_PAIR_COUNTS["paired"] += 1
    if not lane_question:
        _CLOCK_PAIR_COUNTS["no_lane_question"] += 1
    logger.info(
        f"[comparison_windows] two clock windows on one day: {built[0].label} | {built[1].label} "
        f"(paired {_CLOCK_PAIR_COUNTS['paired']} time(s) since start)"
    )
    return WindowPair(
        current=built[0],
        baseline=built[1],
        lane_question=lane_question,
        named_parts=True,
        part_names=(names[0], names[1]),
    )


def resolve_pair(
    question: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    tz_name: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Optional[WindowPair]:
    """Both periods a comparison question names, or None when it names only one.

    None is the normal answer for most questions and leaves the lane exactly as it was.
    """
    from orchestrator.services.aggregate_lane import STAMP, Window, resolve_window

    clocks = clock_pair(question, tz_name, now)
    if clocks is not None:
        return clocks
    since = since_morning_pair(question, tz_name, now)
    if since is not None:
        return since
    same = same_time_pair(question, tz_name, now)
    if same is not None:
        return same

    halves = split_question(question)
    if not halves:
        return None
    current_text, baseline_text = halves

    part_pair = _part_day_pair(current_text, baseline_text, tz_name, now)
    if part_pair is not None:
        return part_pair

    shift = shift_for(baseline_text)

    # The current half's OWN words win over the pipeline's bounds (BUG-1598): for "this week or
    # last week" the SQL stage read the whole question as one three-week span, and that span
    # became the current period while the baseline was a shifted copy overlapping it.
    own = resolve_window(current_text, None, None, tz_name, now=now)
    current = (
        own
        if own is not None and not own.latest
        else resolve_window(current_text, start_date, end_date, tz_name, now=now)
    )
    if current is None and (start_date or end_date):
        # The pipeline's bounds describe the CURRENT period; without words of its own the
        # current half still has them. Only consulted when bounds exist -- re-reading the WHOLE
        # question here would find the BASELINE's words ("warmer than last month") and set the
        # current period to the baseline, comparing a period against itself.
        current = resolve_window(current_text or question, start_date, end_date, tz_name, now=now)
    if current is None and shift:
        # "Is the office warmer than last month?" names one period and implies the other: the
        # comparison is against the recent past of the SAME LENGTH, which is the only reading
        # that keeps the two sides comparable. Stated in `describe`, because it is a reading of
        # the question and not something the question said.
        from orchestrator.services.requested_interval import store_now

        end_dt = now or store_now()
        current = Window(
            (end_dt - shift[0]).strftime(STAMP),
            end_dt.strftime(STAMP),
            f"the last {_span_words(shift[0])} (building time)",
        )
    if current is None or current.latest:
        # A "latest reading" window is a snapshot, not a period, and subtracting two snapshots
        # is the confidently-wrong arithmetic this lane exists to avoid.
        return None
    cur_span = _span(current)
    if not cur_span:
        return None

    # 1. the baseline names its own period -- but only if it is the SAME LENGTH.
    #
    # "How does energy use yesterday compare with the same day last week?" resolved its baseline
    # to the whole of last week, because "last week" is in those words: one DAY against seven.
    # Matched comparison would still pair by hour and weekday, but the periods named in the
    # answer would be a day and a week, and the reader has no way to see that the denominators
    # differ. Comparing like with like is the entire point, so a baseline that is not the same
    # size as the current period loses to the shift below, which is the same size by
    # construction. `LENGTH_TOLERANCE` leaves room for a month against a month.
    baseline = resolve_window(baseline_text, None, None, tz_name, now=now)
    base_span = _span(baseline) if baseline is not None else None
    if baseline is not None and not baseline.latest and base_span and base_span != cur_span:
        cur_len = (cur_span[1] - cur_span[0]).total_seconds()
        base_len = (base_span[1] - base_span[0]).total_seconds()
        comparable = (
            cur_len > 0
            and base_len > 0
            and (min(cur_len, base_len) / max(cur_len, base_len) >= LENGTH_TOLERANCE)
        )
        if comparable or not shift:
            if not comparable:
                logger.info(
                    "[comparison_windows] periods differ in length "
                    f"({cur_len / 3600:.1f}h vs {base_len / 3600:.1f}h) and the words name no "
                    "shift — comparing them as given"
                )
            return WindowPair(current=current, baseline=baseline)

    # 2. otherwise step the current window back by the span the words name
    if not shift:
        return None
    delta, phrase = shift
    start, end = cur_span[0] - delta, cur_span[1] - delta
    label = f"{phrase} — the same period shifted back"
    return WindowPair(
        current=current,
        baseline=Window(start.strftime(STAMP), end.strftime(STAMP), label),
        shifted=True,
        shift_phrase=phrase,
    )


def describe(pair: WindowPair) -> str:
    """One sentence naming BOTH periods.

    An answer that reports a difference without saying which two periods it is between cannot be
    checked by the person reading it, and this comparison has an interpretation in it whenever
    `shifted` is true.
    """
    line = f"Comparing {pair.current.label} against {pair.baseline.label}."
    if pair.shifted:
        line += (
            f" I read “{pair.shift_phrase}” as the same length of time one step earlier,"
            " so the two periods are the same size."
        )
    return line
