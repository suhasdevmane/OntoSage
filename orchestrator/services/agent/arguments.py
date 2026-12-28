# -*- coding: utf-8 -*-
"""Arguments given under another name, or that a lookup does not take.

``search_documents`` takes ``query`` and ``search_everything`` takes ``text``. A model that wrote
the one name for the other had its lookup refused, read the refusal and wrote it again: a model
call of 5 to 10 seconds, and in four turns of 140 the answer was given up instead. Over three sets
of conversations 24 of 382 lookups were refused for their arguments, most of them for a name or
a word whose meaning was plain.

So an argument is read under the name the lookup gives it when that is plain, a condition written
beside ``where`` is put in it, and what is left is not used and SAID not to be used: dropped in
silence, a limit the person gave would be missing from the figure without a word.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Tuple

from . import catalogue as cat

#: Names that mean one thing. The first that the lookup takes is the one filled.
_SAME_NAME: Tuple[Tuple[str, ...], ...] = (
    ("text", "query", "name", "about", "question", "search", "words", "term", "terms", "keyword",
     "keywords", "phrase", "topic", "q",
     # "Which conference rooms are on floor 3?": the kind was dropped, and all 51 rooms came back.
     "kind", "type", "room_type", "kind_of_room", "place_type", "category"),
    ("place", "room", "location", "space", "zone", "area", "floor", "level"),
    ("floor", "level", "storey", "story", "place"),
    ("quantity", "measurement", "metric", "measure", "reading", "sensor_type", "sensor",
     "variable", "parameter"),
    ("start", "from", "date_from", "from_date", "start_time", "start_date", "begin", "since",
     "free_from"),
    ("end", "to", "date_to", "to_date", "end_time", "end_date", "until", "till", "free_to"),
    ("date_from", "start", "from", "from_date", "start_date", "since", "after"),
    ("date_to", "end", "to", "to_date", "end_date", "until", "before"),
    ("free_from", "start", "from", "start_time"),
    ("free_to", "end", "to", "end_time"),
    ("since", "start", "from", "date_from", "start_date"),
    ("until", "end", "to", "date_to", "end_date"),
    ("register", "record", "record_type", "class", "table", "kind", "type", "name"),
    ("kind", "type", "event", "event_type", "category", "register"),
    ("count_by", "group_by", "by", "grouped_by"),
    ("sort_by", "order_by", "sort"),
    ("where", "filter", "filters", "conditions", "condition"),
    ("seats", "capacity", "people", "min_seats", "number_of_people"),
    ("features", "feature", "with", "equipment", "has"),
    ("top", "limit", "n", "number", "how_many", "max_results"),
    ("statistic", "aggregate", "aggregation", "stat", "function"),
    ("every", "interval", "granularity", "step", "bucket", "resolution"),
    ("days_ahead", "days", "within_days", "ahead"),
)  # fmt: skip

#: What a lookup's own result holds, written back as if it had been asked for.
_OF_A_RESULT = frozenset(
    {"matched", "rows", "rows_shown", "rows_not_shown", "note", "limit", "offset",
     "register_title", "fields", "counts", "unit", "building", "timezone", "newest_first"}
)  # fmt: skip


_WHOLE_RE = re.compile(r"\s*(?:the\s+)?(?:whole\s+|entire\s+)?building\b", re.IGNORECASE)


def under_its_name(
    given: Dict[str, Any], takes: Iterable[str]
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(the arguments under the lookup's own names, those it cannot use)."""
    takes = set(takes)
    out = {k: v for k, v in given.items() if k in takes}
    left: Dict[str, Any] = {}
    for name, value in given.items():
        if name in takes:
            continue
        plain = str(name).strip().lower().replace("-", "_").replace(" ", "_")
        own = _own_name(plain, takes - set(out))
        if own == "floor":
            floor = _floor_in(value)
            if floor:
                out[own] = floor
            elif not _WHOLE_RE.match(str(value)):
                left[name] = value  # a room is no floor; all of the building is no limit
        elif own:
            of_a_floor = own == "place" and plain in ("floor", "level") and _floor_in(value)
            out[own] = of_a_floor or value
        elif "where" in takes and _is_a_condition(plain, value):
            held = out.get("where")
            if held is None or isinstance(held, dict):
                out["where"] = {**(held or {}), name: value}
            else:
                left[name] = value
        elif plain not in _OF_A_RESULT:
            left[name] = value
    return out, left


def _own_name(name: str, free: set) -> str:
    """The lookup's name for an argument, or "" when none of those not given yet means it."""
    if name in free:
        return name
    for same in _SAME_NAME:
        if same[0] in free and name in same[1:]:
            return same[0]
    # The other way round: "text" for a lookup whose only words are its "query" or its "name".
    for same in _SAME_NAME[:1]:
        if name in same:
            return next((n for n in ("query", "name", "about") if n in free), "")
    return ""


def _floor_in(value: Any) -> str:
    """ "floor 2" for 2, "2" or "the second floor"; "" for what names no floor."""
    said = str(value).strip()
    if re.fullmatch(r"-?\d+", said):
        return f"floor {said}"
    number = cat.floor_number(said)
    return "" if number is None else f"floor {number}"


def _is_a_condition(name: str, value: Any) -> bool:
    if name == "status" and value in ("ok", "nothing_matched", "no_rows"):
        return False  # the result's own, and no state a register holds
    return name not in _OF_A_RESULT and isinstance(value, (str, int, float, bool))


def not_used(left: Dict[str, Any], takes: Iterable[str]) -> Dict[str, Any]:
    """What the result says of arguments the lookup does not take."""
    if not left:
        return {}
    named: List[str] = [f"{k}={v!r}"[:80] for k, v in left.items()]
    return {
        "not_applied": f"{', '.join(named)}: this lookup takes only {', '.join(sorted(takes))}, so "
        "the result is not limited by that. If the question needs it, say so or look elsewhere"
    }
