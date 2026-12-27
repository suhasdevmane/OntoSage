# -*- coding: utf-8 -*-
"""What the CO2 would be with more or fewer people, worked out and not left to a model.

"If twice as many people came in next week, would the CO2 still be acceptable?" was answered with
"probably, no reading exceeds the limit": the figure of today judged against the limit of today.
People add CO2 to what the outdoor air brings. With the ventilation as it is, the part above the
outdoor level goes with their number, so 800 ppm becomes about 1,180 ppm and not 800 or 1,600.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

#: The CO2 of outdoor air, in ppm, where the building has no sensor of its own for it.
OUTDOORS_PPM = 420.0
_WHAT_IF_RE = re.compile(r"\b(?:if|would|suppose|imagine|assum\w+|could|with)\b", re.IGNORECASE)
_PEOPLE = r"(?:people|persons?|occupants?|occupancy|students?|staff|visitors?|attendees?|heads?)"
_TIMES = {"twice": 2.0, "double": 2.0, "doubles": 2.0, "doubled": 2.0, "doubling": 2.0,
          "three times": 3.0, "triple": 3.0, "tripled": 3.0, "four times": 4.0, "half": 0.5,
          "halved": 0.5}  # fmt: skip
_TIMES_RE = re.compile(
    r"\b(" + "|".join(sorted(_TIMES, key=len, reverse=True)) + r")\b", re.IGNORECASE
)
_SHARE_RE = re.compile(
    r"\b(\d{1,3})\s*(?:%|per\s?cent)\s+(more|extra|higher|fewer|less|lower)\b", re.IGNORECASE
)


def times_the_people(question: str) -> Optional[float]:
    """How many times as many people a question supposes, or None when it supposes none."""
    text = question or ""
    if not _WHAT_IF_RE.search(text) or not re.search(rf"\b{_PEOPLE}\b", text, re.IGNORECASE):
        return None
    share = _SHARE_RE.search(text)
    if share:
        part = int(share.group(1)) / 100.0
        more = share.group(2).lower() in ("more", "extra", "higher")
        return round(1.0 + part if more else 1.0 - part, 2) if more or part < 1 else None
    times = _TIMES_RE.search(text)
    return _TIMES[times.group(1).lower()] if times else None


def beside(question: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """The CO2 a question's supposed number of people would give, beside the figure read."""
    times = times_the_people(question)
    if times is None or not re.search(r"ppm", str(result.get("unit") or "")):
        return {}
    if not re.search(r"co2|co\u2082|carbon\s*dioxide", str(result.get("quantity") or ""), re.I):
        return {}
    now = next((result[k] for k in ("value", "average_of_rooms", "average") if k in result), None)
    try:
        above = float(now) - OUTDOORS_PPM
    except (TypeError, ValueError):
        return {}
    if above <= 0:
        return {}
    return {
        "with_the_people_supposed": {
            "times_as_many_people": times,
            "estimated_co2_ppm": round(OUTDOORS_PPM + above * times),
            "how": f"outdoor air holds about {OUTDOORS_PPM:.0f} ppm and people add the rest; with "
            "the ventilation as it is now the part they add goes with their number",
            "read_this": "judge this figure against the limit and not the one read now, and say "
            "that it is an estimate that supposes unchanged ventilation",
        }
    }
