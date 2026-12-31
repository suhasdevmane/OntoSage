"""What a chart of readings is called, and what stands beside its axis.

"Plot the temperature in room 5.28" came back as "Sensor Readings Over Time" with an axis called
"Value" (30 December 2026). The sensors' own labels, classes and units say what is drawn, and they
are what is read here: no quantity, room or building is named in this file.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

_LONGEST = 90
_NOT_THE_QUANTITY = re.compile(r"\s+(?:sensor|point|setpoint|meter|status)$", re.IGNORECASE)


def _of_class(brick_class: Any) -> str:
    """ "Zone_Air_Temperature_Sensor", or its IRI, as "Zone air temperature"."""
    local = re.split(r"[#/:]", str(brick_class or ""))[-1].replace("_", " ").strip()
    said = _NOT_THE_QUANTITY.sub("", local)
    return said[:1].upper() + said[1:].lower() if said else ""


def _one(values: Iterable[str]) -> str:
    """The value they all share, or ""."""
    found = set(values)
    return found.pop() if len(found) == 1 else ""


def title_and_axis(
    metadata: Optional[Dict[str, Dict[str, Any]]], drawn: Optional[Iterable[str]] = None
) -> Tuple[str, str]:
    """(title, name of the upright axis) for a line chart of these sensors."""
    held = metadata or {}
    ids: List[str] = list(dict.fromkeys(str(u) for u in (held if drawn is None else drawn)))
    known = [held.get(u) or {} for u in ids]
    unit = _one(str(m.get("unit") or "") for m in known) if known else ""
    quantity = _one(_of_class(m.get("brick_class")) for m in known) if known else ""
    label = str(known[0].get("label") or "").strip() if len(known) == 1 else ""
    if label and label != ids[0]:
        title = label if len(label) <= _LONGEST else label[: _LONGEST - 1].rstrip() + "\u2026"
    elif quantity:
        title = quantity if len(ids) == 1 else f"{quantity}, {len(ids)} sensors"
    else:
        title = "Readings over time" if len(ids) < 2 else f"Readings of {len(ids)} sensors"
    return title, unit or "Value"
