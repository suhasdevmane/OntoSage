# -*- coding: utf-8 -*-
"""A chart or a file made from what the lookups of an answer returned (S6 of the 24 December plan).

The loop looks things up and writes words. Asked for a picture it was not asked at all: the turn
went to an older lane, which chose its own sensors. "Show me that as a chart", after a question
about electricity, drew one room's readings of something else in 29 seconds, and "can I download
last week's CO2 for one of them?" gave a file of head counts.

Here the loop answers as it does any question, and the program then draws the figures its last
lookups returned, or writes the readings of the same place, quantity and period to a file. No
model chooses, computes or copies a figure of either: the picture and the words cannot disagree.
What a lookup cannot give (a forecast, a floor plan, a PDF report) still goes to its own lane.
"""

from __future__ import annotations

import base64
import json
import re
import textwrap
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from shared.utils import get_logger

from . import catalogue as cat

logger = get_logger(__name__)

CHART, FILE = "chart", "file"

_CHART_RE = re.compile(
    r"\b(?:charts?|graphs?|plot|plots|plotted|histogram|visuali[sz]e|visuali[sz]ation)\b|"
    # Not "which pumps draw the most power?".
    r"\bdraw\s+(?:me|it|that|this|them|an?(?!\s+lot)|the(?!\s+(?:most|least|highest|lowest|power)))\b",
    re.IGNORECASE,
)
_FILE_RE = re.compile(
    r"\b(?:export|download|spreadsheet|csv|excel)\b|"
    r"\b(?:as|in|into|to)\s+(?:an?\s+)?(?:\w+\s+)?file\b|\bfile\s+(?:of|with|containing)\b|"
    # "Send me a list I can print" was answered with where the printers are.
    r"\b(?:list|copy|version|table|sheet|something|that|this|them|it|these|those)\s+(?:that\s+|which\s+)?"
    r"(?:(?:i|we)\s+can|to)\s+(?:print|save|keep|share|forward|hand\s+(?:out|over))\b|"
    r"\bprint(?:able|\s?-?friendly)\b|\bprint\s+(?:me\s+)?(?:it|that|this|them|these|those)\b",
    re.IGNORECASE,
)
#: Made by another lane, or not of what is recorded.
_OF_ANOTHER_LANE_RE = re.compile(
    r"\b(?:forecast\w*|predict\w*|projection|pdf|word|docx|floor\s?plans?|maps?|heat\s?maps?|dashboards?|"
    r"reports?|diagrams?|tomorrow|next\s+(?:week|month|day|year)|manuals?|documents?|preferences?|"
    r"settings?)\b",
    re.IGNORECASE,
)

TO_BE_INSTALLED_RE = re.compile(
    r"\bdownload\s+(?:something|anything|(?:an?|the|your|any|some)\s+(?:\w+\s+)?(?:app|application|"
    r"software|program(?:me)?|client)s?)\b|"
    r"\b(?:do|does|will|would|must|should)\s+(?:i|we|you|they|people|visitors|students|staff)\s+"
    r"(?:(?:need|have)\s+to\s+)?(?:install\s+or\s+)?download(?:\s+it)?\s*[?.!]*$",
    re.IGNORECASE,
)

#: What a picture is drawn from, and what a file of readings is written from.
_OVER_TIME = "read_over_time"
_READS_A_PLACE = ("read_period", "read_now", "compare_with_usual", "compare")
_MOST_LINES = 4
_MOST_BARS = 20
_MOST_ROWS = 50_000
#: A file has one row for each sensor and slice, the finest of these that keeps every reading.
_SLICES = (60, 300, 600, 900, 1800, 3600, 86400)

NOTE = {
    CHART: (
        "THE PERSON WANTS A CHART. The program draws it from what your lookups return and puts it "
        "under your answer, so never say that you cannot make one; write no table and no drawing in text. Look "
        "up what the chart is to show: read_over_time for a quantity of a place over time (every "
        "'hour' for up to four days, else 'day'; call it once for each place to be compared), "
        "rank_places for rooms or floors beside each other, query_events or query_records with "
        "count_by for how many of each kind. Then say in one or two sentences what it shows: the "
        "highest, the lowest and any change."
    ),
    FILE: (
        "THE PERSON WANTS A FILE TO DOWNLOAD. The program writes it from what you look up and puts "
        "the link under your answer, so never say that you cannot make one; write no link and do not list "
        "the readings. For readings call read_over_time or read_period with the place, the quantity "
        "and the period; for a list of records or events call query_records or query_events. Then "
        "say in one sentence what the file holds."
    ),
}
_NOTHING_TO_DRAW = (
    "I have not drawn a chart: one needs a measured quantity over a period, or a figure for each "
    "of several rooms or floors. Name the quantity, the place and the period, for example "
    "*chart the CO₂ on floor 2 yesterday*."
)
_NOTHING_TO_WRITE = (
    "I have not made a file: name what it should hold, for example *download last week's CO₂ for* "
    "and a room, or *download the open work orders*."
)
_NOT_MADE = "The chart could not be drawn just now; the figures above are what it would show."


#: A table of three lines and more, and bars drawn out of characters.
_TABLE_RE = re.compile(r"(?:^[ \t]*\|[^\n]*(?:\n|\Z)){3,}|^```[\s\S]*?^```[ \t]*$", re.MULTILINE)
#: "**Chart of CO2 on floor 2**" and "*(The chart is generated from ...)*", above the picture.
_ITS_HEADING_RE = re.compile(
    r"^[ \t]*(?:#+[ \t].*|\*\*[^*\n]+\*\*:?|\*?\([^\n]*\)\*?)[ \t]*$", re.MULTILINE
)
_PICTURE_RE = re.compile(r"!\[([^\]\n]*)\]\([^)\n]*\)")
_FILE_LINK_RE = re.compile(r"\*{0,2}\[Download ([^\]\n]*)\]\([^)\n]*\)\*{0,2}")
_NOT_YET_RE = re.compile(
    r"\b((?:chart|graph|plot)s?)\s+(?:would|will|should)\s+show\b", re.IGNORECASE
)
_ALL_THE_TIME_RE = re.compile(
    r"\b(?:consistently|always|throughout|at\s+all\s+times|every\s+hour|the\s+whole\s+(?:day|time))\b",
    re.IGNORECASE,
)


def as_it_was_told(text: str) -> str:
    """An earlier answer without the addresses of its pictures and files.

    A model that reads them writes one of its own: the next chart came twice, the first time from
    an address with one figure changed, where nothing is.
    """
    text = _PICTURE_RE.sub(lambda m: f"(a chart was shown: {m[1]})", text or "")
    return _FILE_LINK_RE.sub(lambda m: f"(a file was given: {m[1]})", text)


_OF_THE_FILE_RE = re.compile(
    r"\]\(|https?:|\.csv\b|\bfiles?\b|\bcsv\b|\bdownload\w*", re.IGNORECASE
)


_WHAT_IT_HOLDS_RE = re.compile(
    r"^[ \t]*(?:it|this(?:\s+(?:list|table))?|the\s+(?:list|table))\s+(?:includes?|contains?|lists?|covers?|shows?|"
    r"has|gives?)\b[^\n]*?(?:[.!:](?=\s|$)|$)[ \t]*",
    re.IGNORECASE | re.MULTILINE,
)


#: The shape of a line, told by a model that saw some figures and not the line. "A steady plateau
#: around 24-25 °C in the middle of the week" stood over a chart that rises and falls every day.
_A_SHAPE_RE = re.compile(
    r"\b(?:plateau\w*|gradual(?:ly)?|stead(?:y|ily)|smooth(?:ly)?|level(?:s|l?ed|l?ing)?\s+(?:off|out)|"
    r"(?:chart|graph|plot|line)\s+(?:would|will|should|might)\b|"
    r"(?:clear|sharp|steep|slow|slight|consistent|strong|general|overall|marked|noticeable|"
    r"downward|upward)\s+(?:downward\s+|upward\s+)?"
    r"(?:decline|rise|fall|climb|trend|pattern|dip)s?)\b",
    re.IGNORECASE,
)


def _without_a_shape(text: str) -> str:
    """The lines without the sentences that tell the shape: the picture shows it as it is."""
    return "\n".join(
        " ".join(s for s in re.split(r"(?<=[.!?])\s+", line) if not _A_SHAPE_RE.search(s))
        for line in text.split("\n")
    )


def words_beside(text: str, made: Dict[str, Any]) -> str:
    """The answer without what the picture or the file already gives.

    The model wrote the 24 figures of the chart as a table, bars out of blocks, and beside the
    real link one of its own to a site that does not exist.
    """
    text = _PICTURE_RE.sub("", text)
    if made.get("media"):
        kept = _NOT_YET_RE.sub(r"\1 shows", _ITS_HEADING_RE.sub("", _TABLE_RE.sub("", text)))
        if re.search(r"[a-z]{3}", kept):
            kept = _without_a_shape(kept)
            kept = kept if re.search(r"[a-z]{3}", kept) else "Here is the chart."
        if made.get("beside"):
            # "RM333 was consistently higher", of two lines that cross.
            kept = "\n".join(
                " ".join(
                    s for s in re.split(r"(?<=[.!?])\s+", line) if not _ALL_THE_TIME_RE.search(s)
                )
                for line in kept.split("\n")
            )
            kept = f"{kept.strip()}\n\n{made['beside']}"
    elif made.get("url"):
        kept = "\n".join(
            " ".join(s for s in re.split(r"(?<=[.!?:])\s+", line) if not _OF_THE_FILE_RE.search(s))
            for line in text.split("\n")
        )
        kept = kept if re.search(r"[a-z]{3}", kept) else "Here it is."
        # "It contains the count of work orders per trade", beside a file of the 68 orders: what is
        # in the file is said by the line that links it.
        kept = _WHAT_IT_HOLDS_RE.sub("", kept).strip()
        if not kept or re.match(r"\W*(?:it|this|these|they)\b", kept, re.IGNORECASE):
            kept = f"Here is the list. {kept}".strip()
    elif "file" in str(made.get("text") or ""):
        # None was made: "here is the record as a file", with a link the model wrote itself.
        said = re.split(r"(?<=[.!?:])\s+", text)
        kept = " ".join(s for s in said if not _OF_THE_FILE_RE.search(s)).strip()
        return kept or "There was nothing to put in it."
    else:
        return text
    kept = re.sub(r"\n{3,}", "\n\n", kept).strip()
    return kept if re.search(r"[a-z]{3}", kept) else text


def enabled() -> bool:
    """Whether the loop is asked for charts and files too."""
    from shared.config import settings

    return bool(getattr(settings, "AGENT_DRAWS", False))


def asked(question: str) -> str:
    """CHART, FILE, or "" for a question that asks for neither, or for one of another lane."""
    from . import abilities

    text = question or ""
    if not enabled() or _OF_ANOTHER_LANE_RE.search(text) or abilities.asked(text):
        return ""
    if re.search(r"\b(?:where|how)\b[^.?!]*\bprint", text, re.IGNORECASE):
        return ""  # "where can I print this?" wants a printer
    if TO_BE_INSTALLED_RE.search(text):
        return ""  # "do I need to download something?" asks how the assistant is opened
    if _CHART_RE.search(text):
        return CHART
    return FILE if _FILE_RE.search(text) else ""


async def make(tools: Any, form: str, question: str, steps: Sequence[Dict[str, Any]]) -> Dict:
    """What was made: ``text`` to put after the answer, and ``media`` of a picture. Never raises."""
    try:
        if form == CHART:
            return await _a_chart(tools, question, steps)
        return await _a_file(tools, question, steps)
    except Exception as exc:  # the words stand without it
        logger.warning(f"[agent.drawn] {type(exc).__name__}: {exc}", exc_info=True)
        return {"text": _NOT_MADE if form == CHART else "The file could not be written just now."}


# ------------------------------------------------------------------------------- the picture


def _good(steps: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        s
        for s in steps
        if s.get("status") == "ok" and isinstance(s.get("result"), dict)  # toolbox.OK
    ]


async def _a_chart(tools: Any, question: str, steps: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    good = _good(steps)
    spec = (
        picture_of(await _counted_as_asked(tools, question, good))
        or picture_of(good)
        or picture_of(await _over_time_instead(tools, good))
    )
    if not spec:
        # The words already say that nothing was measured then, or there.
        looked = any(s.get("tool") in (_OVER_TIME, *_READS_A_PLACE) for s in steps)
        return {"text": "" if looked else _NOTHING_TO_DRAW}
    png = await _drawn(spec)
    if not png:
        return {"text": _NOT_MADE}
    from orchestrator.workflow._orchestrator import _save_chart_png

    url = _save_chart_png(png, "chart")
    said = f"{spec['title']}, {spec['under']}".replace("[", "(").replace("]", ")")
    return {
        "text": f"![{said}]({url})" if url else "",
        "media": {"type": "image", "format": "png", "data": png},
        "url": url,
        "form": spec["form"],
        "beside": spec.get("beside", ""),
    }


#: "by priority", "per floor", "for each trade".
_COUNT_BY_RE = re.compile(
    r"\b(?:by|per|for\s+each|in\s+each)\s+([a-z]+(?:[ _][a-z]+)?)", re.IGNORECASE
)


async def _counted_as_asked(
    tools: Any, question: str, good: Sequence[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """The last list looked up, counted by what the question names, when it was not counted."""
    asks = _COUNT_BY_RE.search(question or "")
    step = good[-1] if good else {}
    if not asks or step.get("tool") not in ("query_events", "query_records"):
        return []
    if step["result"].get("counts"):
        return []
    words = asks[1].split()
    for by in dict.fromkeys(("_".join(words), words[0])):
        given = {**(step.get("arguments") or {}), "count_by": by}
        read = await tools.call(step["tool"], given)
        if read.get("counts"):
            return _good(
                [
                    {
                        "tool": step["tool"],
                        "status": read.get("status"),
                        "arguments": given,
                        "result": read,
                    }
                ]
            )
    return []


async def _over_time_instead(tools: Any, good: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The same place and quantity read over time, when only one figure of it was looked up."""
    out: List[Dict[str, Any]] = []
    for step in good:
        if step.get("tool") not in _READS_A_PLACE:
            continue
        given = step.get("arguments") or {}
        sides = given.get("sides") if step["tool"] == "compare" else [given]
        for side in sides if isinstance(sides, list) else []:
            start, end = _period(tools, side)
            if not (isinstance(side, dict) and side.get("place") and start):
                continue
            asks = {
                "place": side["place"],
                "quantity": given.get("quantity"),
                "start": start,
                "end": end,
                "every": "hour" if _days(start, end) <= 4 else "day",
            }
            read = await tools.call(_OVER_TIME, asks)
            out.append(
                {
                    "tool": _OVER_TIME,
                    "status": read.get("status"),
                    "arguments": asks,
                    "result": read,
                }
            )
            if len(out) >= _MOST_LINES:
                return _good(out)
    return _good(out)


def _period(tools: Any, given: Any) -> Tuple[str, str]:
    """The period a lookup was asked for, in the building's time; the last day for "now"."""
    if not isinstance(given, dict):
        return "", ""
    start, end = str(given.get("start") or "").strip(), str(given.get("end") or "").strip()
    if start:
        return start, end or start
    now = tools._now()
    return tools._to_local(now - timedelta(hours=24))[:16], tools._to_local(now)[:16]


def _days(start: str, end: str) -> float:
    try:
        first, last = (datetime.fromisoformat(t.replace(" ", "T")[:16]) for t in (start, end))
    except ValueError:
        return 99.0
    return (last - first).total_seconds() / 86400


def picture_of(good: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """What to draw of the last lookup that has something to draw, or {}."""
    for step in reversed(good):
        result = step["result"]
        if result.get("_to_draw"):
            return _lines(good, result["_to_draw"])
        rows = result.get("floors") or result.get("rooms")
        if step.get("tool") == "rank_places" and isinstance(rows, list) and len(rows) > 1:
            return _bars_of_places(result, rows)
        for key, by in (("counts", ""), ("by_status", "status")):
            counts = result.get(key)
            if isinstance(counts, dict) and len(counts) > 1:
                return _bars_of_counts({"count_by": by, **result} if by else result, counts)
    return {}


def _lines(good: Sequence[Dict[str, Any]], last: Dict[str, Any]) -> Dict[str, Any]:
    """One line for each lookup of the same quantity over the same slices as the last one."""
    alike = []
    for step in good:
        one = step["result"].get("_to_draw")
        if one and one not in alike and _same(one, last):
            alike.append(one)
    alike = alike[-_MOST_LINES:]
    if sum(y is not None for y in last["y"]) < 2:
        return {}
    several = len(alike) > 1
    same_time = all(a["at"] == last["at"] for a in alike)
    names = [a["place"] for a in alike]
    if several and len(set(names)) == 1:
        names = [_span(a["at"], a["every"]) for a in alike]
    amount = _named(last["quantity"])
    where = " and ".join(dict.fromkeys(a["place"] for a in alike))
    under = _span(last["at"], last["every"]) if same_time else "the periods laid over each other"
    of_several = re.match(r"the (?:average|sum) of", str(last.get("basis") or ""))
    basis = f"; {last['basis']}" if of_several and not several else ""
    # A total of a day is a length from zero; an average is a course, read by its shape.
    form = "columns" if last["shown"] == "total" and not several else "line"
    in_part = _said_in_part(last, form) if same_time else ""
    return {
        "form": form,
        "title": f"{amount} {_in_or_on(where)}",
        "under": f"{last['shown']} for each {last['every']}, {under}{basis}{in_part}",
        "axis": f"{amount} ({last['unit']})" if last.get("unit") else amount,
        "ticks": _ticks(last["at"], last["every"], same_time),
        "series": [{"name": n, "y": a["y"]} for n, a in zip(names, alike)],
        "in_part": last.get("in_part") or [],
        "beside": _which_is_higher(names, alike) if len(alike) == 2 and same_time else "",
    }


def _said_in_part(last: Dict[str, Any], form: str) -> str:
    """Which of the slices drawn are not whole ones, in the words of what is drawn.

    A line of seven days was said to have a lighter column.
    """
    part = last.get("in_part") or []
    if not part:
        return ""
    if form == "columns":
        return "; the lighter column" + (
            " is not a whole one" if len(part) == 1 else "s are in part"
        )
    if len(part) > 3:
        return f"; {len(part)} of the {last['every']}s are read in part"
    when = [_at(last["at"][i]) for i in part]
    hourly = last["every"] == "hour"
    names = [f"{t:%H:%M}" if hourly else f"{t:%a} {t.day} {t:%b}" for t in when]
    return f"; {' and '.join(names)} in part only"


def _which_is_higher(names: Sequence[str], alike: Sequence[Dict[str, Any]]) -> str:
    """How often the first of two lines stands above the second, counted."""
    both = [(a, b) for a, b in zip(alike[0]["y"], alike[1]["y"]) if a is not None and b is not None]
    over = sum(a > b for a, b in both)
    under = sum(a < b for a, b in both)
    if len(both) < 3 or over == under:
        return ""
    top, n = (names[0], over) if over > under else (names[1], under)
    slot = alike[0]["every"]
    if n == len(both):
        return f"{top} was the higher of the two in every one of the {n} {slot}s."
    return f"{top} was the higher of the two in {n} of the {len(both)} {slot}s."


def _same(one: Dict[str, Any], other: Dict[str, Any]) -> bool:
    return all(one.get(k) == other.get(k) for k in ("unit", "every", "shown", "quantity")) and (
        abs(len(one["at"]) - len(other["at"])) <= 1
    )


def _bars_of_places(result: Dict[str, Any], rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    held = [
        (str(r.get("room") or r.get("floor") or ""), r.get("value"))
        for r in rows
        if isinstance(r.get("value"), (int, float))
    ]
    if len(held) < 2:
        return {}
    amount = _named(result.get("quantity"))
    period = _between(result) or "the newest reading of each"
    of = result.get("rooms_compared")
    some = f"; the first {len(held)} of {of} rooms" if of and of > len(held) else ""
    within = str(result.get("within") or "the building")
    unit = str(result.get("unit") or "")
    return {
        "form": "bars",
        "title": f"{amount} by {'floor' if result.get('floors') else 'room'}"
        + ("" if within == "the building" else f", {within}"),
        "under": f"{_statistic(result.get('statistic'))}{period}, {result.get('order')}{some}",
        "axis": f"{amount} ({unit})" if unit else amount,
        "names": [n for n, _ in held[:_MOST_BARS]],
        "values": [v for _, v in held[:_MOST_BARS]],
    }


def _bars_of_counts(result: Dict[str, Any], counts: Dict[str, Any]) -> Dict[str, Any]:
    held = [(str(k), v) for k, v in counts.items() if isinstance(v, (int, float))]
    if len(held) < 2:
        return {}
    by = str(result.get("count_by") or "kind").strip("_").replace("_", " ")
    what = str(
        result.get("kind")
        or result.get("event")
        or result.get("register_title")
        or result.get("register")
        or "records"
    ).replace("_", " ")
    what = what if what.endswith("s") else f"{what}s"
    in_order = all(re.match(r"\d", k) for k, _ in held)  # days and hours keep their order
    held = sorted(held) if in_order else held
    whenever = "whenever they began" in str(result.get("counts_are_of") or "")
    period = f"{result['counts_are_of']}" if whenever else _between(result)
    of = len(held) + int(result.get("counts_not_shown") or 0)
    some = f"; the first {_MOST_BARS} of {of}" if of > _MOST_BARS else ""
    return {
        "form": "bars",
        "title": f"{what[:1].upper() + what[1:]} by {by}",
        "under": (period or "as recorded") + _with_what(result) + some,
        "axis": "how many",
        "names": [k for k, _ in held[:_MOST_BARS]],
        "values": [v for _, v in held[:_MOST_BARS]],
    }


def _with_what(result: Dict[str, Any]) -> str:
    """What the counted ones were chosen by: "; status open"."""
    only = result.get("only_those_with")
    if not isinstance(only, dict) or not only:
        return ""
    return "; " + ", ".join(f"{str(k).replace('_', ' ')} {v}" for k, v in only.items())


def _between(result: Dict[str, Any]) -> str:
    """The period of a result, whole days without their clock times; "" when it has none."""
    try:
        first, last = _at(str(result["from"])[:16]), _at(str(result["to"])[:16])
    except (KeyError, ValueError):
        return ""
    if (first.hour, first.minute, last.hour, last.minute) != (0, 0, 0, 0) or last <= first:
        return f"{_day(first)} {first:%H:%M} to {_day(last)} {last:%H:%M}"
    last -= timedelta(days=1)  # until midnight is the day before
    return _day(first) if last <= first else f"{_day(first)} to {_day(last)}"


def _day(at: datetime) -> str:
    return f"{at.day} {at:%b %Y}"


def _in_or_on(place: str) -> str:
    return f"{'on' if re.match(r'(?:the )?(?:floor|level|roof)', place, re.I) else 'in'} {place}"


def _statistic(said: Any) -> str:
    word = str(said or "").split(":")[0].strip()
    return "" if word in ("", "latest") else f"{word} of "


#: As a reader writes them.
_WRITTEN = {
    "co2": "CO₂",
    "co": "CO",
    "tvoc": "TVOC",
    "voc": "VOC",
    "pm2.5": "PM2.5",
    "pm10": "PM10",
}


def _named(quantity: Any) -> str:
    text = " ".join(str(quantity or "value").replace("_", " ").split())
    return _WRITTEN.get(text.lower()) or text[:1].upper() + text[1:]


def _at(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def _span(at: Sequence[str], every: str) -> str:
    first, last = _at(at[0]), _at(at[-1])
    if every == "hour" and first.date() == last.date():
        return f"{first:%a} {first.day} {first:%b %Y}, {first:%H:%M} to {last:%H:%M}"
    if first.date() == last.date():
        return f"{first:%a} {_day(first)}"
    return f"{_day(first)} to {_day(last)}"


def _ticks(at: Sequence[str], every: str, same_time: bool) -> List[Tuple[int, str]]:
    """Where the axis is labelled: at most nine labels, on whole days when there are several."""
    when = [_at(t) for t in at]
    if every == "hour" and when[0].date() != when[-1].date():
        marks = [i for i, t in enumerate(when) if t.hour == 0]
        said = [f"{t:%a} {t.day} {t:%b}" for t in when]
        if len(marks) < 2:
            marks, said = list(range(0, len(when), 6)), [f"{t:%a %H:%M}" for t in when]
    elif every == "hour":
        marks, said = list(range(len(when))), [f"{t:%H:%M}" for t in when]
    else:
        marks = list(range(len(when)))
        said = [f"{t:%a}" if not same_time else f"{t:%a} {t.day} {t:%b}" for t in when]
    step = -(-len(marks) // 9) or 1
    return [(i, said[i]) for i in marks[::step]]


#: Drawn in the code executor, as the other charts are, from a specification and no code of a
#: model's. Colours and marks: one hue for one series, fixed order for more, a light grid, no box.
_CODE = r"""
import base64, io, json
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
spec = json.loads(base64.b64decode("@SPEC@").decode())
HUES = ["#257de0", "#f47230", "#00b894", "#f2a600"]
INK, SOFT, GRID = "#191919", "#666666", "#e6e6e6"
bars = spec["form"] == "bars"
n = len(spec["names"]) if bars else len(spec["series"][0]["y"])
size = (8.6, max(2.8, 1.5 + 0.34 * n)) if bars else (9.2, 4.6)
fig, ax = plt.subplots(figsize=size, facecolor="white")
def shown_with(values):
    # As many decimals as tell the values apart, and no more than they have.
    low, high = min(values), max(values)
    if all(float(v).is_integer() for v in values):
        digits = 0
    else:
        digits = 2 if high - low < 1 else 1 if high - low < 100 else 0
    return lambda v: f"{v:,.{digits}f}"
def room_for(low, high):
    # An axis no shorter than a twentieth of the level: 23.73 and 23.77 are not far apart.
    level = 0.05 * max(abs(low), abs(high))
    more = max(0, level - (high - low)) / 2
    return low - more, high + more
if bars:
    names, values = spec["names"][::-1], spec["values"][::-1]
    low, high = min(values), max(values)
    at = range(len(names))
    if low > 0 and low > 0.6 * high:
        # Bars start at zero, where 21.2 and 21.9 look alike: near values are read as places.
        first, last = room_for(low, high)
        pad = (last - first) * 0.12 or 1
        ax.hlines(at, first - pad, values, color=GRID, linewidth=2)
        ax.plot(values, at, "o", color=HUES[0], markersize=9)
        ax.set_xlim(first - pad, last + pad)
    else:
        ax.barh(at, values, color=HUES[0], height=0.62)
        ax.set_xlim(min(0, low * 1.12), high * 1.12 if high > 0 else 1)
    plain = shown_with(values)
    for i, v in zip(at, values):
        ax.annotate(plain(v), (v, i), xytext=(8, 0), textcoords="offset points", va="center",
                    fontsize=9, color=INK)
    ax.set_yticks(list(at), names, fontsize=9, color=INK)
    ax.set_xlabel(spec["axis"], fontsize=9, color=SOFT)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
else:
    nan = float("nan")
    for k, s in enumerate(spec["series"]):
        y = [nan if v is None else v for v in s["y"]]
        x = list(range(len(y)))
        if spec["form"] == "columns":
            shade = ["#a8cbf3" if i in spec["in_part"] else HUES[0] for i in x]
            ax.bar(x, [0 if v != v else v for v in y], color=shade, width=0.72)
            continue
        ax.plot(x, y, color=HUES[k], linewidth=2, label=s["name"],
                marker="o" if sum(v == v for v in y) <= 31 else None, markersize=5)
        # A slice between two gaps has no line to either side.
        alone = [i for i in x if y[i] == y[i] and (i == 0 or y[i-1] != y[i-1])
                 and (i == len(y) - 1 or y[i+1] != y[i+1])]
        if alone:
            ax.plot(alone, [y[i] for i in alone], "o", color=HUES[k], markersize=4)
    ax.set_xticks([i for i, _ in spec["ticks"]], [t for _, t in spec["ticks"]], fontsize=9,
                  color=INK)
    ax.set_ylabel(spec["axis"], fontsize=9, color=SOFT)
    if spec["form"] == "line":
        all_y = [v for s in spec["series"] for v in s["y"] if v is not None]
        first, last = room_for(min(all_y), max(all_y))
        pad = (last - first) * 0.06 or 1
        ax.set_ylim(first - pad, last + pad)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    if len(spec["series"]) > 1:
        ax.legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(0, -0.1), ncols=2)
ax.set_axisbelow(True)
ax.tick_params(length=0, labelcolor=INK)
for side in ("top", "right", "left", "bottom"):
    ax.spines[side].set_visible(side == ("left" if bars else "bottom"))
    ax.spines[side].set_color("#bdbdbd")
ax.tick_params(labelsize=9)
under, title = spec["under"], spec["title"]
above = dict(xycoords="axes fraction", textcoords="offset points", ha="left", va="bottom")
ax.annotate("\n".join(under), (0, 1), xytext=(0, 9), fontsize=9, color=SOFT, **above)
ax.annotate("\n".join(title), (0, 1), xytext=(0, 14 + 13 * len(under)), fontsize=12.5,
            color=INK, **above)
buf = io.BytesIO()
fig.savefig(buf, format="png", dpi=120, bbox_inches="tight")
print("PLOT_BASE64: " + base64.b64encode(buf.getvalue()).decode())
"""


def code_of(spec: Dict[str, Any]) -> str:
    """The drawing program with its figures in it.

    As data that cannot be read as code: the sandbox turns away a program in whose text "open ("
    stands, and a room may be called so. It also allows few imports, so lines are broken here.
    """
    lines = {"under": textwrap.wrap(spec["under"], 105)[:2]}
    lines["title"] = textwrap.wrap(spec["title"], 80)[:2]
    held = json.dumps({**spec, **lines}).encode()
    return _CODE.replace("@SPEC@", base64.b64encode(held).decode())


async def _drawn(spec: Dict[str, Any]) -> str:
    """The picture as base64 PNG, or ""."""
    import httpx

    from shared.config import settings

    url = f"http://{settings.CODE_EXECUTOR_HOST}:{settings.CODE_EXECUTOR_PORT}/execute"
    async with httpx.AsyncClient(timeout=45) as client:
        reply = (await client.post(url, json={"code": code_of(spec)})).json()
    out = str(reply.get("stdout") or reply.get("output") or "")
    mark = "PLOT_BASE64: "
    png = next((ln[len(mark) :] for ln in out.split("\n") if ln.startswith(mark)), "")
    if not png:
        why = str(reply.get("stderr") or reply.get("error") or "")[-300:]
        logger.warning(f"[agent.drawn] nothing drawn: {why}")
    return png.strip()


# ---------------------------------------------------------------------------------- the file


async def _a_file(tools: Any, question: str, steps: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    good = _good(steps)
    rows, what = await _readings(tools, good)
    if not (rows or what):
        rows, what = _every_row(good)
    if not rows:
        return {"text": what or _NOTHING_TO_WRITE}
    from orchestrator.agents.data_export_agent import DataExportAgent
    from orchestrator.workflow._orchestrator import _export_format_named

    kind = _export_format_named(question) or "csv"
    # The quantity, the place and the days: "co2_on_floor_3_2026_12_26_2026_12_27".
    named = re.sub(r"[ T]\d\d:\d\d", "", what.split(",")[0].replace("₂", "2"))
    named = re.sub(r"\b(\S+) to \1$", r"\1", named).replace(" from ", " ")
    label = re.sub(r"[^A-Za-z0-9]+", "_", named).strip("_").lower()[:60] or "export"
    made = await DataExportAgent().export(
        data=rows, label=label, fmt=kind if kind in ("csv", "json", "html") else "csv", title=what
    )
    if not (made.get("success") and made.get("download_url")):
        return {"text": "The file could not be written just now."}
    return {
        "text": f"**[Download {made['filename']}]({made['download_url']})**: "
        f"{made.get('row_count', len(rows)):,} rows, {what}.",
        "url": made["download_url"],
        "form": kind,
    }


def _several(kind: Any) -> str:
    """ "work order" of many, or ""."""
    kind = " ".join(str(kind or "").replace("_", " ").split())
    return kind if not kind or kind.endswith("s") else f"{kind}s"


def _every_row(good: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
    """The rows of the last list that was looked up, all of them, and what they are."""
    for step in reversed(good):
        result = step["result"]
        rows = result.get("_every_row")
        if rows:
            keys = list(dict.fromkeys(k for r in rows for k in r if not str(k).startswith("_")))
            what = str(
                result.get("quantity")
                or result.get("event")
                or result.get("register_title")
                or result.get("register")
                or (step.get("arguments") or {}).get("register")
                or _several((step.get("arguments") or {}).get("kind"))
                or "records"
            )
            return [
                {k: r.get(k, "") for k in keys} for r in rows
            ], f"{_named(what)}, every one found"
    return [], ""


async def _readings(tools: Any, good: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
    """Every reading of what the lookups read: (rows, what they are or why there are none)."""
    wanted: List[Tuple[str, str, str, str]] = []
    for step in good:
        given = step.get("arguments") or {}
        if step.get("tool") not in (_OVER_TIME, *_READS_A_PLACE):
            continue
        sides = given.get("sides") if step["tool"] == "compare" else [given]
        for side in sides if isinstance(sides, list) else []:
            start, end = _period(tools, side)
            if isinstance(side, dict) and side.get("place") and start:
                one = (str(side["place"]), str(given.get("quantity") or ""), start, end)
                if one not in wanted:
                    wanted.append(one)
    rows: List[Dict[str, Any]] = []
    said: List[str] = []
    for place, quantity, start, end in wanted[:6]:
        window = tools._window(start, end)
        if isinstance(window, dict):
            continue
        book, match, stop = await tools._place(place)
        if stop:
            continue
        points = await _points(tools, book, match, quantity)
        if not points:
            continue
        age = max(0.0, (tools._now() - window[0]).total_seconds() / 60.0)
        refused = await tools._refused_by_policy([p for _, p in points], age)
        finest = float((refused or {}).get("one_value_each_s") or 0)
        if refused and not 0 < finest <= _SLICES[-1]:
            return [], "You may not be given these readings as a file."
        some, each = await _slices(tools, points, window, _MOST_ROWS // min(6, len(wanted)), finest)
        unit_of = tools._unit(points[0][1], await tools._specs(quantity))
        for row in some:
            row.update(quantity=_named(quantity).replace("₂", "2"), unit=unit_of or "")
        rows += some
        if some:
            said.append(
                f"{_named(quantity)} {_in_or_on(match.said)} from {tools._to_local(window[0])[:16]} to "
                f"{tools._to_local(window[1] + timedelta(seconds=1))[:16]}, {each}"
            )
    return rows, "; ".join(said)


async def _points(
    tools: Any, book: cat.Catalogue, match: cat.Match, quantity: str
) -> List[Tuple[str, cat.Point]]:
    """(place, point) for every sensor of a quantity in a place, once each."""
    specs = await tools._specs(quantity)
    out: Dict[str, Tuple[str, cat.Point]] = {}
    for chosen in book.choose(match, specs) or []:
        out.setdefault(chosen.point.uuid, (match.said, chosen.point))
    for room in tools._rooms_of(book, match):
        for chosen in book.choose(cat.Match(cat.FOUND, room.said, [room]), specs) or []:
            out.setdefault(chosen.point.uuid, (room.said, chosen.point))
    if not out:
        for chosen in book.choose_attached(match, specs) or []:
            out.setdefault(chosen.point.uuid, (match.said, chosen.point))
    return list(out.values())


async def _slices(
    tools: Any,
    points: Sequence[Tuple[str, cat.Point]],
    window: Tuple[datetime, datetime],
    most: int,
    finest: float = 0.0,
) -> Tuple[List[Dict[str, Any]], str]:
    """(a row for each sensor and slice of the window, what a row is).

    The slice is as long as the sensors' own step, so a row is a reading; it is longer, and a row
    an average, only when the file would be longer than ``most``, or when the reader's access
    gives no value for less than ``finest`` seconds.
    """
    alone = [p for _, p in points]
    stats, _failed = await tools._reader.stats(alone, *window)
    busiest = max((s.n for s in stats.values()), default=0)
    if not busiest:
        return [], ""
    span = max(1.0, (window[1] - window[0]).total_seconds())
    first = min((s.first for s in stats.values() if s.first), default=window[0])
    last = max((s.last for s in stats.values() if s.last), default=window[1])
    step = max(1.0, (last - first).total_seconds()) / max(1, busiest - 1)
    seconds = next(
        (s for s in _SLICES if s >= max(0.95 * step, finest) and len(stats) * span / s <= most),
        _SLICES[-1],
    )
    found, _failed = await tools._reader.buckets(alone, *window, seconds)
    single = all(b.n <= 1 for held in found.values() for b in held)
    column = "value" if single else "average"
    where = {p.uuid: (place, p) for place, p in points}
    rows = [
        {
            "time": tools._to_local(window[0] + timedelta(seconds=b.index * seconds))[:16],
            "place": where[uuid][0],
            "sensor": where[uuid][1].label or where[uuid][1].local,
            column: round(b.mean, 4),
        }
        for uuid, held in found.items()
        for b in held
    ]
    rows.sort(key=lambda r: (r["place"], r["sensor"], r["time"]))
    minutes = seconds // 60
    length = "day" if seconds == 86400 else "hour" if minutes == 60 else f"{minutes} min"
    each = (
        "one row a reading" if single else f"each row the average of one sensor over one {length}"
    )
    return rows, f"{each}, {len(found)} sensor{'s' if len(found) > 1 else ''}"


def said(form: str, extra: Optional[str] = None) -> str:
    """What the model is told when a chart or a file is wanted."""
    return "\n".join(x for x in (NOTE.get(form, ""), extra) if x)
