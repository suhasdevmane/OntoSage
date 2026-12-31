# -*- coding: utf-8 -*-
"""What a reading is measured against: a recommended range, and what is usual there.

Two questions people ask of a reading that the reading does not answer. "Is it too warm?" needs a
limit, and "is that normal?" needs the same hours of other weeks; 72 and 124 of the 4,060 bank
questions ask for one of them. The loop may state only what a lookup returned, so without these it
gave the figure and could not judge it.

THE LIMIT IS THE ONE THE OTHER LANES USE: the default entry of the system's own standards table
(``data/standards/comfort_standards.json``), so that two lanes cannot disagree about what "too
warm" means. Noise and light are not in that table and are in the recipes (``config/recipes.yaml``,
which a building may override); without them "is it too loud to study?" was judged from nothing. A
quantity neither holds has no limit, and the result says nothing of one.

USUAL IS THE BUILDING'S OWN HISTORY: the same hours on the same weekday of the weeks before, which
keeps a Sunday from being compared with a working day. It is reported as the range those periods
had. With fewer than two of them nothing is called usual.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any, Dict, List, Optional, Sequence, Tuple

from orchestrator.services.units import convert
from shared.utils import get_logger

logger = get_logger(__name__)

#: How many earlier periods "usual" is read from, and the fewest that make one.
EARLIER_PERIODS = 4
FEWEST_PERIODS = 2
#: How often that many more are read when too few of them hold readings: some four months back.
TURNS_BACK = 4

#: The standards table's name for a quantity the modality map calls something else.
_IN_TABLE = {"tvoc": "voc"}
#: Quantities the table holds and the lanes do not judge, with the table's unit for each.
_ALSO_IN_TABLE = {"pm10": "µg/m³", "carbon_monoxide": "ppm"}


@lru_cache(maxsize=1)
def _table() -> Dict[str, Tuple[float, float, str, str]]:
    """quantity -> (lowest, highest, unit, the standard's name), the default standard first."""
    from orchestrator.services.aggregate_lane import (
        _DEFAULT_STANDARD,
        _MEASURAND_UNITS,
        _STANDARDS_FILE,
        source_in_table,
    )

    try:
        raw = json.loads(_STANDARDS_FILE.read_text(encoding="utf-8"))
    except Exception as exc:  # no table, no limit
        logger.warning(f"[agent.judgement] standards table unreadable: {exc}")
        return {}
    out: Dict[str, Tuple[float, float, str, str]] = {}
    for key in [_DEFAULT_STANDARD] + [k for k in raw if k != _DEFAULT_STANDARD]:
        entry = raw.get(key) or {}
        for quantity, unit in {**_MEASURAND_UNITS, **_ALSO_IN_TABLE}.items():
            band = entry.get(quantity)
            if quantity not in out and isinstance(band, list) and len(band) == 2:
                out[quantity] = (
                    float(band[0]),
                    float(band[1]),
                    unit,
                    source_in_table(entry, quantity) or str(entry.get("name") or key),
                )
    return out


def _recipe(name: str) -> Dict[str, Any]:
    """The figures of one recipe, the building's own when it has one."""
    try:
        from orchestrator.services.recipe_registry import recipe_registry

        return dict((recipe_registry.get(name) or {}).get("params") or {})
    except Exception as exc:  # no recipes, no limit
        logger.debug(f"[agent.judgement] recipes unreadable: {type(exc).__name__}: {exc}")
        return {}


def _of_noise(unit: str, figures: Dict[str, Optional[float]]) -> Optional[Dict[str, Any]]:
    """How loud is too loud depends on what the room is for, so it is a step for each use."""
    held = _recipe("noise_comfort")
    steps = [
        (use, float(held[key]))
        for use, key in (
            ("quiet study", "quiet_max"),
            ("an office", "good_max"),
            ("a lively space", "acceptable_max"),
        )
        if held.get(key) is not None
    ]
    if not steps or str(held.get("unit")) != unit:
        return None
    out: Dict[str, Any] = {f"up_to_for_{use.replace(' ', '_')}": top for use, top in steps}
    out.update(unit=unit, source=str(held.get("source") or ""))
    for name, value in figures.items():
        if value is not None:
            fits = [use for use, top in steps if value <= top]
            over = [use for use, top in steps if value > top]
            said = [f"quiet enough for {' and '.join(fits)}"] if fits else []
            said += [f"too loud for {' and '.join(over)}"] if over else []
            out[f"{name}_is"] = ", ".join(said)
    return out


def _band(quantity: str) -> Optional[Tuple[float, float, str, str]]:
    held = _table().get(_IN_TABLE.get(quantity, quantity))
    if held is None and quantity == "illuminance":
        light = _recipe("illuminance_comfort")
        if light.get("good_min") is not None and light.get("good_max") is not None:
            return (
                float(light["good_min"]),
                float(light["good_max"]),
                str(light.get("unit") or "lux"),
                str(light.get("source") or ""),
            )
    return held


#: Given as a limit, this end of the recommended range, whatever unit the building reads in.
ADVISED = "recommended"


def has_a_range(quantity: str) -> bool:
    """Whether a recommended range is held for a quantity."""
    return quantity == "noise" or _band(quantity) is not None


def recommended(
    quantity: str, unit: str, figures: Dict[str, Optional[float]]
) -> Optional[Dict[str, Any]]:
    """The recommended range of a room quantity and where each figure lies, or None."""
    if quantity == "noise":
        return _of_noise(unit, figures)
    held = _band(quantity)
    if held is None:
        return None
    low, high, of, standard = held
    if of != unit:
        # The standards are written in °C, and a building read in °F was told no range at all.
        ends = [convert(v, of, unit) for v in (low, high)]
        if not all(e.ok for e in ends):
            return None
        low, high = (round(float(e.value), 1) for e in ends)
    out: Dict[str, Any] = {"to": high, "unit": unit, "source": standard}
    if low > 0:
        out = {"from": low, **out}
    for name, value in figures.items():
        if value is not None:
            where = "above it" if value > high else "below it" if value < low else "inside it"
            out[f"{name}_is"] = where
    return out


def _how_far_out(where: Dict[str, str]) -> str:
    """Whether every room, most or a few are outside, from where the figures of the rooms lie."""
    out = {name for name, said in where.items() if said != "inside it"}
    if len(out) == len(where):
        return "in every room" if "lowest_room_is" in where else ""
    if "average_is" in out:
        return "on average, though not in every room"
    return "only in some rooms: the average is inside the range"


def all_in_all(parts: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The verdict on a reading made of several: what is outside its range, how far, and what is not.

    With PM2.5 above its limit in every room of a building, the air was called "within acceptable
    ranges in most rooms": eight pollutants, each with three figures and a range, were left for
    the model to sum up (28 December 2026).
    """
    outside: List[str] = []
    inside: List[str] = []
    unjudged: List[str] = []
    for part in parts:
        name, held = str(part.get("quantity") or ""), part.get("recommended_range") or {}
        where = {k: str(v) for k, v in held.items() if k.endswith("_is")}
        if not where or "to" not in held:
            unjudged.append(name)
            continue
        out = {said for said in where.values() if said != "inside it"}
        if not out:
            inside.append(name)
            continue
        ends = [part.get(k) for k in ("lowest_room", "highest_room")]
        read = [e.get("value") for e in ends if isinstance(e, dict)]
        of = f"{read[0]:g} to {read[1]:g}" if len(read) == 2 else f"{part.get('value', '')}"
        limit = f"{held['to']:g}" if "above it" in out else f"{held.get('from', 0):g}"
        side = " and ".join(sorted(said.split()[0] for said in out))
        said = (
            f"{name} is {side} the recommended {limit} {held.get('unit', '')} {_how_far_out(where)}"
        )
        outside.append(f"{said.strip()}{f' ({of})' if of else ''}")
    if not (outside or inside):
        return {}
    return {
        "verdict": (
            f"not all as recommended: {'; '.join(outside)}"
            if outside
            else "all that can be judged is as recommended"
        ),
        **({"as_recommended": inside} if inside and outside else {}),
        **({"no_limit_is_held_for": unjudged} if unjudged else {}),
    }


#: The units under which a store keeps 0 and 1.
_ON_OFF = frozenset({"binary", "bool", "boolean", "on/off", "0/1"})


_A_STATE_RE = re.compile(r"\b(?:contacts?|motion|state|status|open|presence|leak)\b", re.IGNORECASE)


def is_a_state(quantity: str, unit: Optional[str]) -> bool:
    """Whether readings of 0 and 1 are a state here, and not a count or a small figure."""
    said = str(unit or "").strip().lower()
    return said in _ON_OFF or (not said and bool(_A_STATE_RE.search(str(quantity or ""))))


def on_or_off(result: Dict[str, Any]) -> Dict[str, str]:
    """What an average of noughts and ones is, beside a result that holds one, else {}.

    "The fan state showed an average of 0.93 (binary on/off scale)" told nobody that the fans
    ran for 93 % of the hour.
    """
    said = f"{result.get('quantity') or ''} {result.get('sensor') or ''}"
    if not is_a_state(said, result.get("unit")):
        return {}
    if float(result.get("highest") or 0) > 1 or float(result.get("lowest") or 0) < 0:
        return {}
    if not any(k in result for k in ("average", "slices", "rooms", "floors", "usual_average")):
        return {}
    return {
        "read_this": "each reading is 0 or 1, so an average is the share of the time it was 1 (on, "
        "open or detected): give 0.93 as 'on for 93 % of the time', never as 0.93"
    }


def since(held: Dict[str, Any], rows: Sequence[Dict[str, Any]], shown: str) -> Dict[str, Any]:
    """How many of these slices are outside a range, and since when without a break.

    "How long has it been like that?" was answered "elevated for four hours", of a room that had
    been inside its range on both days, with the reading that was outside it never mentioned.
    """
    low, high = held.get("from"), held.get("to")
    out = [
        (high is not None and r[shown] > high) or (low is not None and r[shown] < low) for r in rows
    ]
    if not out:
        return {}
    said: Dict[str, Any] = {"slices_outside_it": f"{sum(out)} of {len(out)}"}
    if out[-1]:
        run = next((i for i, x in enumerate(reversed(out)) if not x), len(out))
        first = rows[len(rows) - run]["when"]
        said["outside_it_without_a_break_since"] = (
            f"{first}, or longer: that is where these readings begin" if run == len(out) else first
        )
    return said


def earlier(start: datetime, end: datetime, turn: int = 0) -> List[Tuple[datetime, datetime]]:
    """The same hours of the weeks before, newest first. Times are the building's local clock.

    A period longer than a week is moved by whole weeks that clear it, so no reading of the
    period itself is counted as usual. ``turn`` goes on from there, for a store with a gap: after
    a month without readings, "is that more than usual?" was told that no earlier week exists.
    """
    weeks = max(1, math.ceil((end - start) / timedelta(days=7)))
    return [
        (start - timedelta(weeks=weeks * k), end - timedelta(weeks=weeks * k))
        for k in range(EARLIER_PERIODS * turn + 1, EARLIER_PERIODS * (turn + 1) + 1)
    ]


def basis_in_words(start: datetime, end: datetime, periods: int) -> str:
    """What "usual" was read from, as the reader is told it."""
    if end - start <= timedelta(days=1):
        day = start.strftime("%A")
        return f"the same hours on {periods} earlier {day}{'s' * (periods != 1)}"
    weeks = max(1, math.ceil((end - start) / timedelta(days=7)))
    return f"the same days of {periods} earlier periods, {weeks} week{'s' * (weeks > 1)} apart"


def plain(value: float) -> str:
    """A figure as a person writes it: four significant digits, and never 6.703e+04 (BUG-2167)."""
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:.4g}"


#: A difference smaller than this share of the usual figure is none: "0.01496 ppm below the usual
#: 688.7 ppm" was said to a manager, refused as a figure no lookup gave, and the turn went to a
#: lane that had no answer, 213 seconds in all (BUG-2412).
_NO_DIFFERENCE = 0.005


def _much_the_same(value: float, usual: float) -> bool:
    return abs(value - usual) <= _NO_DIFFERENCE * abs(usual)


def in_words(value: float, unit: str, stands: Dict[str, Any], basis: str) -> str:
    """How a figure stands to what is usual, in a sentence that can be said as it is, or "".

    Asked whether 23.8 °C was unusual for a floor, the answer said that it was comfortable: the
    usual figure stood among twelve others and the comfort range stood last.
    """
    usual = stands.get("usual_average")
    if not isinstance(usual, (int, float)):
        return ""
    apart = abs(value - usual)
    way = "above" if value > usual else "below"
    if not round(apart, 2):
        how = "the same as"
    elif _much_the_same(value, float(usual)):
        how = "about the same as"
    else:
        how = f"{plain(apart)} {unit} {way}".replace("  ", " ")
    return f"{plain(value)} {unit} is {how} the usual {plain(usual)} {unit} there ({basis})"


def against(value: float, others: Sequence[float]) -> Dict[str, Any]:
    """How a figure stands to the figures of the earlier periods."""
    if len(others) < FEWEST_PERIODS:
        return {
            "this_is": "not comparable",
            "note": f"only {len(others)} earlier periods hold readings, too few to say what is usual",
        }
    low, high, mean = min(others), max(others), sum(others) / len(others)
    if value > high:
        stands = f"higher than in every one of the {len(others)} earlier periods"
    elif value < low:
        stands = f"lower than in every one of the {len(others)} earlier periods"
    else:
        stands = "within the range of the earlier periods"
    if _much_the_same(value, mean) and all(_much_the_same(o, mean) for o in others):
        return {
            "usual_average": mean,
            "usual_lowest": low,
            "usual_highest": high,
            "this_is": f"about the same as in each of the {len(others)} earlier periods",
        }
    return {
        "usual_average": mean,
        "usual_lowest": low,
        "usual_highest": high,
        "difference_from_usual_average": value - mean,
        "this_is": stands,
    }
