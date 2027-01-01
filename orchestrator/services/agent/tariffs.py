# -*- coding: utf-8 -*-
"""What a supply costs: the rate on record, and what a period came to at it.

"What is the current electricity tariff?" was answered with the names of two tariffs and no rate,
and "what has the water cost this week?" was read from a flow sensor that stood at 0 (1 January
2027). The rate is a row of the building's own register, and the amount is on its meter.

The tariffs of a year end with it, and the next ones are often entered weeks later. The newest one
goes on until then (``utility_cost.pick_tariff``), and is said to be the last on record.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import one_sentence

#: The class of the register, as the vocabulary names it.
REGISTER = "Tariff"

_KINDS = {
    "electricity": "Electricity", "electric": "Electricity", "power": "Electricity",
    "gas": "Gas", "water": "Water",
}  # fmt: skip
_SUPPLY_RE = re.compile(r"\b(?:electricity|electric|energy|power|gas|water)\b", re.IGNORECASE)
_RATE_RE = one_sentence.compiled(
    r"\btariffs?\b|\bunit\s+(?:rates?|prices?|costs?)\b|\bstanding\s+charges?\b"
    r"|\b(?:prices?|costs?|rates?|pay(?:ing)?|charged?)\b[^.?!]{0,40}?"
    r"\b(?:per|for\s+(?:a|each|one|every)|an?|each)\s+"
    r"(?:kwh|kilowatt[\s-]?hours?|units?|cubic\s+met(?:er|re)|m3|m³)(?!\w)"
    r"|\b(?:an?|one|each)\s+(?:kwh|kilowatt[\s-]?hour|unit|cubic\s+met(?:er|re)|m3|m³)\s+of\s+"
    r"(?:electricity|energy|power|gas|water)\b[^.?!]{0,20}\bcosts?\b",
    re.IGNORECASE,
)
#: Hours of a day, other things that are charged for, and sums of one's own are other questions.
_NOT_THE_RATE_RE = re.compile(
    r"\b(?:peak|off[\s-]?peak|cheap\w*|hours?\s+of|time\s+of|park\w*|vehicles?|cars?|ev|chargers?|"
    r"charging|batter\w+|if|should|would|could|sav\w+|shift\w*|forecast\w*|tomorrow|next|dispatch|"
    r"compar\w+|versus|vs|chart|plot|graph)\b",
    re.IGNORECASE,
)
_COST_RE = re.compile(r"\b(?:costs?|costing|bills?|pay|paid|charged)\b", re.IGNORECASE)
#: A part of the building, a sum of one's own, or another thing with a price.
_NOT_THE_BILL_RE = re.compile(
    r"\b(?:rooms?|suites?|floors?|levels?|labs?|kitchens?|zones?|tenants?|lifts?|elevators?|lights?|"
    r"lighting|heaters?|coolers?|bottles?|stations?|leaks?|damage|if|would|could|should|"
    r"sav\w+|reduc\w+|cut|lower|why|compar\w+|versus|vs|than|maint\w+|repair\w*|servic\w+|"
    r"contracts?|budget\w*|projects?|upgrad\w+|replac\w+|install\w*|per|each|every|averag\w*|"
    r"typical\w*|usual\w*|most|highest|lowest|least|trend\w*|chart|plot|graph|breakdown|carbon|"
    r"emissions?|supplier|provider)\b|\d\.\d",
    re.IGNORECASE,
)
_AHEAD_RE = re.compile(r"\b(?:will|next|tomorrow|going\s+to|upcoming|coming)\b", re.IGNORECASE)
_NEXT_RE = re.compile(r"\bnext\s+(week|month|quarter|year)\b", re.IGNORECASE)
_SPEND_RE = re.compile(r"\b(?:spend|spending)\b", re.IGNORECASE)
#: A longer message tells a story, and asks something of its own at the end of it.
_LONG = 120
#: From here on the cost register may hold a line of its own for the period.
_A_MONTH = 27


def asks_the_rate(question: str) -> bool:
    """Whether a question asks what a unit of a supply costs, and nothing more."""
    said = question or ""
    return bool(len(said) <= _LONG and _RATE_RE.search(said) and not _NOT_THE_RATE_RE.search(said))


def _months_on(first: date, months: int) -> date:
    at = first.year * 12 + first.month - 1 + months
    return date(at // 12, at % 12 + 1, 1)


def coming(question: str, now: datetime) -> Optional[Tuple[str, date, date]]:
    """The next week, month, quarter or year a question names: its name, first and last day."""
    found = _NEXT_RE.search(question or "")
    if not found:
        return None
    unit, today = found.group(1).lower(), now.date()
    if unit == "week":
        first = today + timedelta(days=7 - today.weekday())
        return "next week", first, first + timedelta(days=6)
    length = {"month": 1, "quarter": 3, "year": 12}[unit]
    begun = date(today.year, (today.month - 1) // length * length + 1, 1)
    first = _months_on(begun, length)
    return f"next {unit}", first, _months_on(first, length) - timedelta(days=1)


def lookups(question: str, now: datetime) -> List[Tuple[str, Dict[str, Any]]]:
    """The register for a rate, the meter for a period's cost, or nothing."""
    from . import why_so

    said = question or ""
    named = [w.lower() for w in _SUPPLY_RE.findall(said)]
    if asks_the_rate(said):
        kinds = sorted({_KINDS[w] for w in named if w in _KINDS})
        where = {"where": {"utilityKind": kinds[0]}} if len(kinds) == 1 else {}
        return [("query_records", {"register": REGISTER, **where})]
    if len(said) > _LONG or _NOT_THE_BILL_RE.search(said):
        return []
    quantities = {"electricity" if w in ("electric", "energy", "power") else w for w in named}
    ahead = coming(said, now)
    if ahead and len(quantities) == 1 and (_COST_RE.search(said) or _SPEND_RE.search(said)):
        # The four weeks it is estimated from; ``metered.for_a_coming_period`` does the sum.
        weeks = {
            "start": f"{now - timedelta(days=28):%Y-%m-%d}",
            "end": f"{now - timedelta(days=1):%Y-%m-%d}",
        }
        asked = {"place": "the building", "quantity": quantities.pop(), **weeks}
        return [("read_period", asked)]
    if not _COST_RE.search(said) or _AHEAD_RE.search(said):
        return []
    when = why_so.period_of(said, now) if len(quantities) == 1 else {}
    if not when:
        return []
    quantity = quantities.pop()
    read = [("read_period", {"place": "the building", "quantity": quantity, **when})]
    days = (
        datetime.fromisoformat(when["end"][:10]) - datetime.fromisoformat(when["start"][:10])
    ).days
    if days >= _A_MONTH:
        read.append(("query_records", {"register": "Cost line", "where": {"name": quantity}}))
    return read


def _day(text: Any) -> str:
    found = re.match(r"\d{4}-\d\d-\d\d", str(text or ""))
    return found.group(0) if found else ""


def still_in_use(register: str, rows: Sequence[Any], today: str) -> Dict[str, Any]:
    """Beside rows of the tariffs: the newest of each supply whose end has gone by; else {}.

    Without it the model read the end of the last tariff and said that no rate is known.
    """
    if register != REGISTER:
        return {}
    newest: Dict[str, Any] = {}
    for row in rows:
        kind, begins = str(row.fields.get("utilityKind") or ""), _day(
            row.fields.get("effectiveFrom")
        )
        if kind and begins and begins <= today:
            if kind not in newest or begins > _day(newest[kind].fields.get("effectiveFrom")):
                newest[kind] = row
    past = {
        kind: f"{row.id}, ended {_day(row.fields.get('effectiveTo'))}"
        for kind, row in sorted(newest.items())
        if "" < _day(row.fields.get("effectiveTo")) < today
    }
    if not past:
        return {}
    return {
        "still_in_use": past,
        "say_of_them": "the newest tariff of a supply is used until the next one is entered here. "
        "Give its rate and its standing charge, work out costs with it, and say in a few words that "
        "it is the last one on record and when it ended",
    }
