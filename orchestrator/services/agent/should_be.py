# -*- coding: utf-8 -*-
"""What the building's own documents say a reading should be, set beside the reading.

"Is the server room at a safe temperature?" was judged by the comfort range for people, 68 to
78.8 °F, and 61.4 °F was called too cold. The crew's notes say "Server room: keep between 60 and
75 F". Those notes were never opened, because the reading came with a range of its own (BUG-2305).

A person who asks whether a reading is right is given the sentences that name the room or the
machine and state a figure in the unit that was read. Nothing is worked out from them here.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from shared.utils import get_logger

from . import catalogue as cat
from . import closures, opening, passages

logger = get_logger(__name__)

#: The lookups that read one place, and whose reading may be judged.
READS = frozenset(
    {"read_now", "read_period", "read_over_time", "compare_with_usual", "what_is_usual"}
)
#: A question that wants a reading judged, and not only told.
_JUDGES_RE = re.compile(
    r"\b(?:should|supposed|safe(?:ly)?|normal(?:ly)?|unusual(?:ly)?|too|ok(?:ay)?|all\s?right|right|"
    r"acceptable|allowed|within|limits?|range|set\s?points?|target|enough|fine|good|bad|wrong|"
    r"problem|issues?|faults?|faulty|healthy|stable|unstable|(?:in)?efficien\w+|"
    r"worr(?:y|ied|ying)|overheat\w*|(?:hott|warm|cold|cool|high|low|dri|damp|loud)i?er|why|"
    r"running\s+(?:hot|cold|high|low|warm))\b",
    re.IGNORECASE,
)
#: A sentence that says what something should be, and not only what it was.
_RULES_RE = re.compile(
    r"\b(?:keep|kept|hold|held|maintain\w*|between|should|must|normal\w*|usual\w*|above|below|over|under|"
    r"exceed\w*|max(?:imum)?|min(?:imum)?|limits?|set\s?points?|target|range|at\s+least|(?:no|not)\s+more|"
    r"up\s+to|alarms?)\b",
    re.IGNORECASE,
)
_DEGREES = (
    r"\d\s*(?:\u00b0|deg(?:rees?)?\.?)?\s*(?:[cf]\b|celsius|fahrenheit)|\d\s*(?:\u00b0|degrees?\b)"
)
#: How a unit that is read is written in a document.
_WRITTEN = (
    (re.compile(r"(?:\u00b0|deg)[\s_]*[cf]|^[cf]$|celsius|fahrenheit|kelvin", re.I), _DEGREES),
    (re.compile(r"%|percent", re.I), r"\d\s*(?:%|per\s?cent)"),
    (re.compile(r"ppm|parts", re.I), r"\d\s*(?:ppm|parts\s+per)"),
    (re.compile(r"^db|decib", re.I), r"\d\s*(?:db|decibel)"),
    (re.compile(r"lux|lx", re.I), r"\d\s*(?:lux|lx)\b"),
    (re.compile(r"^v$|volt", re.I), r"\d\s*(?:v|volts?)\b"),
    (re.compile(r"^a$|amp", re.I), r"\d\s*(?:a|amps?|amperes?)\b"),
    (re.compile(r"hz|hertz", re.I), r"\d\s*(?:hz|hertz)\b"),
    (re.compile(r"ppb", re.I), r"\d\s*(?:ppb|parts\s+per\s+billion)"),
    (
        re.compile(r"[\u00b5\u03bcu]g/m", re.I),
        r"\d\s*(?:[\u00b5\u03bcu]g\s*/\s*m|micrograms?\s+per)",
    ),
)
_MOST = 3
_LONG = 500

_Seen = Tuple[Tuple[str, float, int], ...]
_KEPT: Dict[str, Tuple[_Seen, List[passages.Passage]]] = {}


def judges(question: str) -> bool:
    """Whether a question asks if a reading is as it should be."""
    return bool(_JUDGES_RE.search(question or ""))


def _folder(building_id: str) -> Optional[Path]:
    from shared.building_paths import resolve_building_dir

    found = resolve_building_dir(building_id, "documents")
    return Path(found) if found and Path(found).is_dir() else None


def _read(building_id: str) -> List[passages.Passage]:
    """The passages of the building's documents, read again only when a file has changed."""
    folder = _folder(building_id)
    if folder is None:
        return []
    files = [(f, f.stat()) for f in sorted(folder.iterdir()) if f.is_file()]
    seen = tuple((f.name, s.st_mtime, s.st_size) for f, s in files)
    held = _KEPT.get(building_id)
    if held is None or held[0] != seen:
        held = _KEPT[building_id] = (seen, passages.of_building(building_id, folder))
    return held[1]


def _names(place: cat.Place, book: cat.Catalogue) -> List["re.Pattern[str]"]:
    """How a text may name a place or a machine: by its label, or by its kind when it is the one."""
    said = {n for n in (place.label, place.said) if n}
    if place.kind == "equipment":
        bare = {" ".join(re.findall(r"[a-z]{3,}", n.lower())) for n in said}
        for name in bare - {""}:
            others = [
                p
                for p in book.places.values()
                if p.kind == "equipment" and name in cat.class_words(p.label or p.said)
            ]
            if len(others) == 1:
                said.add(name)
    out = []
    for name in said:
        words = re.findall(r"[a-z0-9]+(?:\.[a-z0-9]+)*", cat.class_words(name))
        if words:
            body = r"[\s_\-]*".join(map(re.escape, words))
            out.append(re.compile(rf"(?<![\w.]){body}s?(?![\w]|[.\-]\d)", re.IGNORECASE))
    return out


def _unit_as_written(unit: str) -> "re.Pattern[str]":
    for of_unit, written in _WRITTEN:
        if of_unit.search(unit):
            return re.compile(written, re.IGNORECASE)
    return re.compile(rf"\d\s*{re.escape(unit)}(?!\w)", re.IGNORECASE)


def _from_the_name(block: str, names: Sequence["re.Pattern[str]"], figure: Any) -> str:
    """The sentences of a paragraph that name the thing and say a figure of it, or ""."""
    sentences = re.split(r"(?<=[.!?;])\s+", block)
    kept: List[str] = []
    ours = False
    for sentence in sentences:
        if any(n.search(sentence) for n in names):
            ours = True
        elif re.match(r"[A-Z][\w ()\-]{1,60}:\s", sentence):
            ours = False  # "Boiler 2: ..." begins another thing
        if ours:
            kept.append(sentence)
    text = " ".join(kept)
    if not any(figure.search(s) and _RULES_RE.search(s) for s in kept):
        return ""
    return text if len(text) <= _LONG else " ".join(s for s in kept if figure.search(s))[:_LONG]


def said_of(
    place: cat.Place, book: cat.Catalogue, unit: str, found: Sequence[passages.Passage]
) -> List[Dict[str, str]]:
    """The sentences of the documents that say what a reading of a place should be."""
    names = _names(place, book)
    if not names or not unit:
        return []
    figure = _unit_as_written(unit)
    out: List[Dict[str, str]] = []
    for passage in found:
        headed = any(n.search(passage.heading) for n in names)
        for block in passage.blocks:
            here = [*names, re.compile(r"^")] if headed else names
            text = _from_the_name(block, here, figure)
            if text and all(text != r["says"] for r in out):
                out.append({"document": passage.document, "says": text})
    return out[:_MOST]


_THE_OUTSIDE_RE = re.compile(r"\b(?:outdoors?|outside)\b", re.IGNORECASE)


def said_of_what_is_measured(
    quantity: str, unit: str, outside: bool, found: Sequence[passages.Passage]
) -> List[Dict[str, str]]:
    """The sentences that say what a quantity should be here, whatever place it is read at.

    "The supply voltage is held between 216.2 V and 253.0 V" names no room and no machine. It is
    used for a quantity that no standard here has a range for, and only when the sentence has all
    of the quantity's words, so that a boiler's temperature says nothing of a room's.
    """
    words = [w for w in re.findall(r"[a-z0-9.]{2,}", quantity.lower()) if w not in _NO_WORDS]
    if not words:
        return []
    names = [re.compile(rf"(?<![\w.]){re.escape(w)}s?(?![\w])", re.IGNORECASE) for w in words]
    figure = _unit_as_written(unit) if unit else re.compile(r"\d")
    out: List[Dict[str, str]] = []
    for passage in found:
        for block in passage.blocks:
            for item in re.split(r"\n\s*[-*]\s+|^\s*[-*]\s+", block):
                sentences = re.split(r"(?<=[.!?;])\s+", item.strip())
                for sentence in sentences:
                    here = bool(_THE_OUTSIDE_RE.search(f"{passage.heading} {sentence}"))
                    if here == outside and figure.search(sentence) and _RULES_RE.search(sentence):
                        if all(n.search(sentence) for n in names):
                            text = " ".join(item.split())[:_LONG]
                            if all(text != r["says"] for r in out):
                                out.append({"document": passage.document, "says": text})
                            break
    return out[:_MOST]


#: Words of a quantity that a document leaves out or says otherwise.
_NO_WORDS = frozenset("the of in at supply mains grid level reading current_reading".split())


def _of_the_quantity(result: Dict[str, Any], found: Sequence[passages.Passage]) -> Dict[str, Any]:
    """The same for a lookup's result, or for each reading it is made of."""
    outside = cat.is_outside(result.get("place")) or bool(
        _THE_OUTSIDE_RE.search(f"{result.get('place')} {result.get('sensor')}")
    )
    said: List[Dict[str, str]] = []
    for part in result.get("made_of") or [result]:
        if "recommended_range" in part or part.get("status", "ok") != "ok":
            continue
        rules = said_of_what_is_measured(
            str(part.get("quantity") or ""), str(part.get("unit") or ""), outside, found
        )
        said += [r for r in rules if all(r["says"] != s["says"] for s in said)]
    if not said:
        return {}
    by = "what the document says it should be, and name the document"
    return {"the_buildings_documents_say": said[: 2 * _MOST], "judge_the_reading_by": by}


#: A figure that holds while the building works: "150 to 165 F on working days".
_WHILE_OPEN_RE = re.compile(
    r"\b(?:working\s+(?:days?|hours)|week\s?days?|occupied|(?:opening|office|business)\s+hours|"
    r"during\s+the\s+day|(?:when|while)\s+(?:\w+\s+){0,3}(?:open|in\s+use))\b",
    re.IGNORECASE,
)


async def _while_open(tools: Any, given: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    """The reading in the last opening hours, when the one that was read is of a closed building.

    The boiler's 119.8 F of a Saturday at midnight was called below its normal range, which its
    note gives for working days (BUG-2340).
    """
    week = (await opening.of_the_building(tools)).week
    if not week or not result.get("time"):
        return {}
    at = datetime.fromisoformat(str(result["time"]).replace(" ", "T")[:16])
    if opening.open_then(week, at, at):
        return {}
    since = at - timedelta(days=10)
    shut = await closures.between(tools, f"{since:%Y-%m-%d %H:%M}", f"{at:%Y-%m-%d %H:%M}")
    spans = [
        (f"{a:%Y-%m-%d %H:%M}", f"{b:%Y-%m-%d %H:%M}")
        for a, b in opening.open_then(week, since, at)
        if a.weekday() < 5
    ]
    spans = [
        s
        for s in spans
        if not any(c["_whole"] and c["from"] < s[1] and s[0] < c["to"] for c in shut)
    ]
    if not spans:
        return {}
    read = await tools.read_period(given["place"], given.get("quantity", ""), *spans[-1])
    if read.get("average") is None:
        return {}
    kept = {k: read[k] for k in ("from", "to", "average", "lowest", "highest", "unit") if k in read}
    return {
        "the_newest_reading_is_of": "a time when the building is closed, and the document's figure "
        "is for when it is open",
        "in_the_last_opening_hours": kept,
    }


async def beside(tools: Any, name: str, given: Dict[str, Any], result: Dict[str, Any]) -> Dict:
    """What a document says of the place that was read, when the question judges the reading."""
    if name not in READS or not judges(tools.in_full or tools.question):
        return {}
    unit = str(result.get("unit") or "")
    if not getattr(tools, "building_id", ""):
        return {}
    try:
        loop = asyncio.get_running_loop()
        found = await loop.run_in_executor(None, _read, tools.building_id)
        said: List[Dict[str, str]] = []
        if unit and given.get("place"):
            book, match, _ = await tools._place(str(given["place"]))
            main = match.main if match is not None else None
            if main is not None and main.kind in ("room", "zone", "equipment"):
                said = said_of(main, book, unit, found)
        if not said:
            return _of_the_quantity(result, found)
    except Exception as exc:  # an extra: the reading stands without it
        logger.warning(f"[agent.should_be] not read: {type(exc).__name__}: {exc}")
        return {}
    by = "what the document says it should be, and name the document"
    then: Dict[str, Any] = {}
    if name == "read_now" and any(_WHILE_OPEN_RE.search(s["says"]) for s in said):
        try:
            then = await _while_open(tools, given, result)
        except Exception as exc:  # an extra, as above
            logger.warning(f"[agent.should_be] not read while open: {type(exc).__name__}: {exc}")
    if then:
        by += ". Judge in_the_last_opening_hours by it, and give the newest reading beside that"
    return {"the_buildings_documents_say": said, **then, "judge_the_reading_by": by}
