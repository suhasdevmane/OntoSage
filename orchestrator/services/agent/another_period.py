# -*- coding: utf-8 -*-
"""A record of one month is not the figure of another.

"How much did we spend on electricity in November?" was answered with 38,150.40: the only
electricity line of the register of costs, which is of August. The row says so in a field, the
question names its month, and a small model read the amount and not the field. So the two are
compared here: a row of another month is handed over as one, and an answer that gives its amount
without its month is sent back.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Sequence

_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
)  # fmt: skip
_ANY = "|".join(_MONTHS)
#: "May I" and "to march" name no month: one stands after a word that dates, or has a year.
_NAMED_RE = re.compile(
    rf"\b(?:in|of|during|for|since|throughout|last|this|and|until|from|than|versus|vs|with|against)\s+(?P<m>{_ANY})\b"
    rf"(?!\s+(?:i|we|he|she|they|you)\b)(?:\s+(?P<y>20\d\d))?|\b(?P<m2>{_ANY})\s+(?P<y2>20\d\d)\b"
    r"|\b(?P<iso>20\d\d-(?:0[1-9]|1[0-2]))\b",
    re.IGNORECASE,
)
_A_MONTH_RE = re.compile(r"^(20\d\d-(?:0[1-9]|1[0-2]))$")
_PERIOD_FIELD_RE = re.compile(r"period$", re.IGNORECASE)
SET_ASIDE = "rows_of_another_period"


def months_asked(question: str, now: datetime) -> List[str]:
    """The calendar months a question is about ("2026-11"), oldest first; [] when it names none.

    A month without a year is the last one that has begun.
    """
    from orchestrator.services import requested_interval as ri

    out = set()
    for found in _NAMED_RE.finditer(question or ""):
        if found.group("iso"):
            out.add(found.group("iso"))
            continue
        month = _MONTHS.index((found.group("m") or found.group("m2")).lower()) + 1
        year = found.group("y") or found.group("y2")
        out.add(f"{int(year) if year else now.year - (month > now.month)}-{month:02d}")
    named = None if out else ri.named_period(question or "")
    if named and named[0] in ("month", "quarter", "year"):
        for back in named[1]:
            day = ri._unit_start(now.date(), named[0], back)
            last = min(ri._unit_end(day, named[0]), now.date())
            while day <= last:
                out.add(f"{day:%Y-%m}")
                day = day.replace(year=day.year + day.month // 12, month=day.month % 12 + 1)
    return sorted(out)


def _month_of(row: Dict[str, Any]) -> str:
    """The month a row says it is of, or ""."""
    for key, value in row.items():
        found = _A_MONTH_RE.match(str(value)) if _PERIOD_FIELD_RE.search(str(key)) else None
        if found:
            return found.group(1)
    return ""


def held_instead(rows: Sequence[Any], key: str, value: Any, now: datetime) -> List[str]:
    """The months some records are of, when a condition asks for one that none of them is of."""
    if not _PERIOD_FIELD_RE.search(str(key)):
        return []
    said = str(value).strip()
    asked = [said] if _A_MONTH_RE.match(said) else months_asked(f"in {said}", now)
    held = {_month_of(r.fields) for r in rows}
    return sorted(held) if asked and held and "" not in held and not held & set(asked) else []


def held_outside(rows: Sequence[Any], first: str, last: str) -> List[str]:
    """The months some records are of, when a span of days has no part of any of them."""
    held = {_month_of(r.fields) for r in rows}
    begins, ends = (first or "0000")[:7], (last or "9999")[:7]
    if not held or "" in held or any(begins <= m <= ends for m in held):
        return []
    return sorted(held)


def held_inside(rows: Sequence[Any], first: str, last: str) -> List[Any]:
    """The records of the months a span of days takes in, for a register that dates none by day."""
    begins, ends = (first or "0000")[:7], (last or "9999")[:7]
    return [r for r in rows if begins <= (_month_of(r.fields) or "9999-99") <= ends]


def of_other_months(result: Dict[str, Any], value: Any, held: List[str], nothing: str) -> Dict:
    """What a register holds of other months, handed over as that (BUG-2361).

    "What did the building cost to run last month?" was told that the register's 24 rows are "all
    for other periods", and not that they are August's and come to 209,840.80.
    """
    if result.get("status") != nothing:
        result = {k: v for k, v in result.items() if k != "rows"} | {
            SET_ASIDE: result.get("rows") or []
        }
    return {
        **result,
        "status": nothing,
        "note": (
            f"no row is of {value}: the ones held are of {', '.join(held)}. Say so, and then give "
            f"what is asked for as it was in {held[-1]}, with that month beside each amount"
        ),
    }


def set_aside(
    result: Dict[str, Any], key: str, question: str, now: datetime, nothing: str
) -> Dict[str, Any]:
    """A result whose rows are all of other months than the ones asked about, marked as such."""
    rows = result.get(key)
    asked = months_asked(question, now) if rows else []
    held = {_month_of(r) for r in rows or []}
    if not asked or "" in held or held & set(asked):
        return result
    kept = {k: v for k, v in result.items() if k not in (key, "totals", "totals_say")}
    kept["status"] = nothing
    kept["note"] = (
        f"no row is of {', '.join(asked)}: the ones held are of {', '.join(sorted(held))}. Their "
        f"amounts are not those of {', '.join(asked)}. Say so, answer from any other lookup that is "
        "of the period (a meter's reading with its cost), and give an older amount only with its month"
    )
    kept[SET_ASIDE] = rows
    return kept


_NOTHING_WAS_FOUND_RE = re.compile(
    r"(?:\b(?:no|not|without|cannot)|n['\u2019]t)\b[^.!?\n]{0,80}\b(?:data|readings?|recorded|figures?|"
    r"measurements?|records?|compare\w*|say)\b",
    re.IGNORECASE,
)

#: The figures of one reading of a stretch of time, any one of which is enough to have given it.
_FIGURES = ("total", "average", "highest", "lowest", "total_per_day_with_readings")


def read_and_left_out(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to "nothing is recorded" of one period when another one was read, or "".

    "Same comparison for the week before": 8,524 kWh were read of 7 to 13 December and nothing of
    the week before that, and the answer was the nothing (BUG-2368).
    """
    reads = [s for s in steps if s.get("tool") == "read_period"]
    empty = {
        (s.get("arguments") or {}).get("quantity")
        for s in reads
        if (s.get("result") or {}).get("status") == "no_rows_in_window"
    }
    if not empty or not _NOTHING_WAS_FOUND_RE.search(answer or ""):
        return ""
    said = (answer or "").replace(",", "").replace("\u202f", "").replace("\u00a0", "")
    for step in reads:
        result = step.get("result") or {}
        what = (step.get("arguments") or {}).get("quantity")
        if result.get("status") != "ok" or what not in empty:
            continue
        figures = [result[k] for k in _FIGURES if isinstance(result.get(k), (int, float))]
        for part in ("used_while_closed", "used_while_open"):
            amount = (result.get(part) or {}).get("amount")
            figures += [amount] if isinstance(amount, (int, float)) else []
        if not figures or any(
            re.search(rf"(?<![\d.]){re.escape(form)}(?!\d)", said)
            for f in figures
            for form in (f"{f:g}", str(f), f"{f:.0f}", f"{f:.1f}")
        ):
            continue
        return (
            f"it says only what was not found, and the {what} of {str(result.get('from'))[:10]} to "
            f"{str(result.get('to'))[:10]} was read. Give what was read of that period first, then "
            "say of which period there is no reading"
        )
    return ""


def given_as_asked(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """An amount of another month that the answer gives without that month, in words, or ""."""
    plain = re.sub(r"(?<=\d)[,\s\u00a0\u202f](?=\d{3})", "", answer or "")
    said = {round(float(n), 1) for n in re.findall(r"\d+(?:\.\d+)?", plain)}
    low = re.sub(r"[\u2010-\u2014]", "-", answer or "").lower()
    for step in steps:
        for row in (step.get("result") or {}).get(SET_ASIDE) or []:
            month = _month_of(row)
            if month in low or _MONTHS[int(month[5:]) - 1] in low:
                continue
            for key, value in row.items():
                try:
                    amount = round(float(str(value)), 1)
                except ValueError:
                    continue
                if amount and amount in said:
                    return (
                        f"it gives {value}, which is of {month} and not of the period asked about. "
                        "Say that nothing is recorded for that period, then what is known of it, "
                        f"and give {value} only as the figure of {month}"
                    )
    return ""
