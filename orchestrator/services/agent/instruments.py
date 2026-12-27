# -*- coding: utf-8 -*-
"""When the building's sensors were last checked against a reference, and which checks are overdue.

"How accurate are the temperature sensors?" was answered with what they read, "all within the
comfortable range, so they are accurate", and "when were they last calibrated?" with a work order
for one air handler. The graph held a calibration date for each of them, and no lookup read it.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence, Tuple

from .catalogue import Kept, bindings

#: Asked about the sensors themselves and not about what they read.
ASKED_RE = re.compile(
    r"\bcalibrat\w*|\baccura(?:te|cy|tely)\b|\bprecis(?:e|ion)\b|\b(?:un)?reliab(?:le|ility)\b|"
    r"\btrust(?:ed|worthy)?\b|\bmargin\s+of\s+error\b|\berror\s+(?:margin|bars?)\b|\btolerances?\b|"
    r"\buncertaint(?:y|ies)\b|\bdrift(?:ed|ing)?\b",
    re.IGNORECASE,
)
#: Few enough to give one by one.
_EACH = 6

_QUERY = (
    "PREFIX ontosage: <http://ontosage.org/capabilities#> "
    "SELECT ?s ?on ?due ?how WHERE { ?s ontosage:calibratedOn ?on "
    "OPTIONAL { ?s ontosage:calibrationDueOn ?due } "
    "OPTIONAL { ?s ontosage:calibrationMethod ?how } } LIMIT 50000"
)


@dataclass
class Calibrations:
    """The calibration of each sensor that has a date, by the sensor's IRI."""

    by_sensor: Dict[str, Dict[str, str]]
    loaded_at: float


_KEPT = Kept("calibrations", lambda c: True)


async def calibrations(tools: Any) -> Dict[str, Dict[str, str]]:
    """Each sensor's last calibration, when the next is due and how it was done, by its IRI."""

    async def load() -> Calibrations:
        rows = bindings(await tools._sparql(_QUERY))
        return Calibrations({r["s"]: r for r in rows}, time.monotonic())

    return (await _KEPT.get(tools.namespace, load)).by_sensor


def invalidate() -> None:
    """Forget the dates, after the graph was changed."""
    _KEPT.forget()


def of(
    points: Sequence[Tuple[Any, Any]], checks: Dict[str, Dict[str, str]], today: str
) -> Dict[str, Any]:
    """The calibration of some sensors: the first and last date, those overdue, each when few."""
    dated = [(p, place, checks[p.iri]) for p, place in points if p.iri in checks]
    if not dated:
        return {"calibration": "no calibration date is recorded for these sensors"}
    days = sorted(c["on"][:10] for _, _, c in dated)
    due = sorted(c["due"][:10] for _, _, c in dated if c.get("due"))
    how = Counter(c["how"] for _, _, c in dated if c.get("how")).most_common(2)
    out: Dict[str, Any] = {"last_calibrated": days[0]}
    if days[0] != days[-1]:
        out["last_calibrated"] = f"each on its own day, between {days[0]} and {days[-1]}"
    if due:
        out["next_calibration_overdue"] = f"{sum(d < today for d in due)} of {len(dated)} sensors"
    if how:
        out["calibrated_by"] = "; ".join(h for h, _ in how)
    if len(dated) < len(points):
        out["no_calibration_date"] = f"{len(points) - len(dated)} sensors"
    if len(dated) <= _EACH:
        out["each"] = [_one(p, place, c, today) for p, place, c in dated]
    return out


def in_all(
    points: Optional[Sequence[Any]], checks: Dict[str, Dict[str, str]], today: str
) -> Dict[str, str]:
    """The overdue among all the sensors asked about, each counted once.

    "How many sensors are overdue for calibration?" was read a quantity at a time, added up in the
    answer as 437 and then as 360, and handed on because no lookup had given either (BUG-2381).
    None is the whole building: a sensor with a date and no stored reading is one of them too.
    """
    dated = checks if points is None else {p.iri: checks[p.iri] for p in points if p.iri in checks}
    due = [c["due"][:10] for c in dated.values() if c.get("due")]
    if not due:
        return {}
    late = sum(d < today for d in due)
    return {"next_calibration_overdue_in_all": f"{late} of {len(dated)} sensors with a date"}


def _one(point: Any, place: Optional[Any], check: Dict[str, str], today: str) -> Dict[str, str]:
    line = {"sensor": point.label or point.local, "place": getattr(place, "said", "")}
    line["calibrated_on"] = check["on"][:10]
    if check.get("due"):
        due = check["due"][:10]
        line["next_due"] = f"{due}, overdue" if due < today else due
    return {k: v for k, v in line.items() if v}


NOTE = (
    "The building records when its sensors were calibrated and no accuracy figure (such as ± "
    "0.5 °C) for them: say so, and say what the dates tell. That readings lie in a comfortable or "
    "recommended range says nothing about how accurate the sensors are. Days on which a sensor "
    "stored nothing (one_of_them_stored_nothing_on) are a gap: name them when it is asked whether "
    "the sensors were reliable. "
)
