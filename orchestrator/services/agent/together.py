# -*- coding: utf-8 -*-
"""Whether two quantities rise and fall together in a place, worked out here and not by eye.

"Is there a relationship between occupancy and CO2 in room 5.01?" went to the weighing lane,
which was still planning when the five minutes ran out (BUG-1919). The loop had read both series
in eleven seconds and had nothing to work the relation out with. The arithmetic is the weighing
lane's own (``deliberation.operations.pearson``), so both paths give one figure.

It says how closely the hours agree. It never says that one is the reason of the other.
"""

from __future__ import annotations

import asyncio
import re
import statistics
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: Fewer hours with both than this and a figure says more about the hours than the place.
MIN_HOURS = 12
#: |r| from which a relation is called by the word; below the last there is none to speak of.
_STRENGTHS = ((0.7, "strongly"), (0.4, "moderately"), (0.2, "weakly"))


#: "Does our electricity use follow the weather?" was worked out with the rooms' temperature, which
#: follows the plant's hours: 0.99, where the outside's gives 0.56 (BUG-2303).
_THE_WEATHER_RE = re.compile(r"\b(?:weather|outside|outdoors?|out\s+there)\b", re.IGNORECASE)
_OF_THE_WEATHER_RE = re.compile(
    r"\s*(?:the\s+)?(?:air\s+)?(?P<q>temperature|(?:relative\s+)?humidity|weather)\s*$",
    re.IGNORECASE,
)


def _the_outsides(question: str, quantity: str, other: str) -> Tuple[str, str]:
    """The two quantities, with the weather's read outside when the question is about it."""
    both = f"{quantity} {other}"
    if not _THE_WEATHER_RE.search(question or "") or re.search(r"outside|outdoor", both, re.I):
        return quantity, other
    for said, first in ((other, False), (quantity, True)):
        held = _OF_THE_WEATHER_RE.match(said)
        if held:
            q = held.group("q").lower()
            outside = f"outside {'temperature' if q == 'weather' else q}"
            return (outside, other) if first else (quantity, outside)
    return quantity, other


def in_words(r: float) -> str:
    """What a correlation says, in the words a person would use."""
    strength = next((word for least, word in _STRENGTHS if abs(r) >= least), "")
    if not strength:
        return "no clear relation: they do not rise and fall together"
    way = (
        "they rise and fall together"
        if r > 0
        else "they go opposite ways: one falls when the other rises"
    )
    return f"{way}, {strength}"


def _by_the_other(pairs: List[Tuple[float, float]]) -> Optional[Dict[str, float]]:
    """The first quantity's average in the hours the second was lowest and highest."""
    ordered = sorted(pairs, key=lambda p: p[1])
    third = len(ordered) // 3
    low, high = ordered[:third], ordered[-third:]
    if not third or low[-1][1] >= high[0][1]:
        return None  # the second hardly moves, so there are no low hours and high hours
    return {
        "low_up_to": low[-1][1],
        "average_then": statistics.fmean(p[0] for p in low),
        "high_from": high[0][1],
        "average_at_the_high": statistics.fmean(p[0] for p in high),
    }


_LESS = r"(?:lower|less|fewer|falls?|drops?|decreas\w+|reduc\w+|smaller)"
_MORE = r"(?:higher|more|rises?|increas\w+|greater|larger|climbs?|peaks?)"
_WARM = r"(?:warm\w*|hot\w*|mild\w*)"
_COLD = r"(?:cold\w*|cool\w*|chill\w*|freez\w*)"
_LESS_IN_THE_WARM_RE = re.compile(
    rf"\b{_LESS}\b[^.;,]{{0,60}}\b{_WARM}\b|\b{_MORE}\b[^.;,]{{0,60}}\b{_COLD}\b", re.IGNORECASE
)
_MORE_IN_THE_WARM_RE = re.compile(
    rf"\b{_MORE}\b[^.;,]{{0,60}}\b{_WARM}\b|\b{_LESS}\b[^.;,]{{0,60}}\b{_COLD}\b", re.IGNORECASE
)
#: What a saving or a heating record says of the weather is about another amount than the metered.
_OF_ANOTHER_AMOUNT_RE = re.compile(
    r"\b(?:gas|boilers?|heating|cooling|flow|water|sav\w+)\b", re.IGNORECASE
)


def told_the_other_way(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """That an answer turns round what a comparison with the temperature gave, or "".

    "Lower daily totals on warmer days" stood above 100.88 kWh in the coldest third of the hours and
    107.38 kWh in the warmest (30 December 2026).
    """
    for step in steps:
        result = step.get("result") or {}
        if step.get("tool") != "do_they_move_together" or "correlation_r" not in result:
            continue
        quantity, other = (str(q) for q in (result.get("quantities") or ["", ""])[:2])
        averages = [
            v
            for k, found in result.items()
            if k.startswith("average_") and isinstance(found, dict)
            for v in found.values()
            if isinstance(v, (int, float))
        ]
        if "temperature" not in other.lower() or len(averages) != 2:
            continue
        cold, warm = averages
        named = [
            w for w in re.findall(r"[a-z]{4,}", quantity.lower()) if w not in ("total", "main")
        ]
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", answer or ""):
            if not any(w in sentence.lower() for w in named):
                continue
            if _OF_ANOTHER_AMOUNT_RE.search(sentence) and not _OF_ANOTHER_AMOUNT_RE.search(
                quantity
            ):
                continue
            less, more = (r.search(sentence) for r in (_LESS_IN_THE_WARM_RE, _MORE_IN_THE_WARM_RE))
            if bool(less) == bool(more):
                continue
            if (less and warm > cold) or (more and warm < cold):
                return (
                    f"it says that the {quantity} is {'lower' if less else 'higher'} when it is "
                    f"warmer, and the comparison gave the other way: {cold} in the coldest third of "
                    f"the hours and {warm} in the warmest ({result.get('in_words')}). Say what was "
                    "measured, and that it does not follow what the plant is set to do, if so"
                )
    return ""


async def look(
    tools: Any, place: str, quantity: str, other_quantity: str, start: str, end: str
) -> Dict[str, Any]:
    """Two quantities of one place, hour by hour, and how closely they move together."""
    from orchestrator.services.agent import toolbox as tb
    from orchestrator.services.deliberation.operations import pearson

    quantity, other_quantity = _the_outsides(
        getattr(tools, "question", ""), quantity, other_quantity
    )
    if " ".join(quantity.lower().split()) == " ".join(other_quantity.lower().split()):
        return {"status": tb.BAD_ARGUMENTS, "error": "give two different quantities"}
    one, other = await asyncio.gather(
        tools.call(
            "read_over_time",
            {"place": place, "quantity": quantity, "start": start, "end": end, "every": "hour"},
        ),
        tools.call(
            "read_over_time",
            {
                "place": place,
                "quantity": other_quantity,
                "start": start,
                "end": end,
                "every": "hour",
            },
        ),
    )
    for read in (one, other):
        if read.get("status") != tb.OK:
            return read
    a, b = one.get("_every_slice") or {}, other.get("_every_slice") or {}
    pairs = [(a[i], b[i]) for i in sorted(set(a) & set(b))]
    base = {
        "place": one.get("place"),
        "quantities": [quantity, other_quantity],
        "from": start,
        "to": end,
        "hours_with_both": len(pairs),
        "hours_in_the_period": max(
            [len(pairs), *(r.get("_slices_possible") or 0 for r in (one, other))]
        ),
        "_series": sorted({*(one.get("_series") or []), *(other.get("_series") or [])}),
    }
    r = pearson([p[0] for p in pairs], [p[1] for p in pairs]) if len(pairs) >= MIN_HOURS else None
    if r is None:
        few = len(pairs) < MIN_HOURS
        why = (
            f"only {len(pairs)} hours hold both, which is too few to say"
            if few
            else "one of them did not change in this period, so no relation can be worked out"
        )
        return {**base, "status": tb.NO_ROWS, "note": why}
    result: Dict[str, Any] = {
        "status": tb.OK,
        **base,
        "correlation_r": round(r, 2),
        "in_words": in_words(r),
    }
    if len(pairs) < 0.8 * base["hours_in_the_period"]:
        # Said where the relation is said: "a correlation of 1.0 over last week" left out that it
        # came from 31 of its 168 hours.
        result["in_words"] += (
            f"; worked out from {len(pairs)} of the {base['hours_in_the_period']} hours, the "
            "only ones with readings of both, which the answer must say"
        )
    split = _by_the_other(pairs)
    if split:
        unit, its = str(one.get("unit") or ""), str(other.get("unit") or "")
        result[f"average_{quantity}".replace(" ", "_")] = {
            f"in the third of hours with the lowest {other_quantity} "
            f"(up to {tb._figure(split['low_up_to'])} {its})".strip(): tb._figure(
                split["average_then"]
            ),
            f"in the third of hours with the highest {other_quantity} "
            f"(from {tb._figure(split['high_from'])} {its})".strip(): tb._figure(
                split["average_at_the_high"]
            ),
            "unit": unit,
        }
    if "one sensor each" in str(one.get("basis")) or "one sensor each" in str(other.get("basis")):
        # Not told how many, "how sure are you?" was answered with "the two rooms that supply it".
        read_from = "; ".join(
            f"{name}: {read.get('basis')}"
            for name, read in ((quantity, one), (other_quantity, other))
            if read.get("basis")
        )
        result["basis"] = (
            f"the average of the rooms there, hour by hour ({read_from}); one room can differ"
        )
    result["note"] = (
        "hourly averages. Moving together does not show that one is the reason of the other: say so"
    )
    return result
