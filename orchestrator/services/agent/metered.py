"""What a meter counted: amounts that add up over a period and over the parts of a building.

"How much electricity did we use last week?" was answered "the building has no sensor that
records electricity usage" by a building with a meter on every floor (BUG-1846). Two things were
missing: nothing added the floors up, and a period's figure was only ever an average.

A temperature is averaged. A meter's readings are ADDED, and how depends on what one reading is:

    energy, volume      each reading is the amount of its own interval, so they are summed
    power, flow         each reading is a rate, so it is multiplied by the time it held
    a running total     the counter only climbs, so the amount is the last reading less the first

The first two rules are the aggregate lane's (``aggregate_lane._answer_energy`` and
``_answer_power_energy``), so the loop and the lane give one total. The third is for buildings
whose meters export the counter itself, which many do: its sum would be thousands of times the
amount used. A unit does not say which of the two an energy series is, so the readings are asked:
a counter does not go down (``climbs``).

Building-agnostic: only units are read here.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence, Tuple

#: Kinds of quantity (``units.quantity_kind``) whose amounts add up.
AMOUNTS = frozenset({"energy", "volume"})
RATES = frozenset({"power", "volumetric_flow"})
#: The energy unit of a power unit held for an hour.
_ENERGY_OF = {
    "W": "Wh",
    "kW": "kWh",
    "MW": "MWh",
    "BTU/h": "BTU",
    "kBTU/h": "kBTU",
    "TR": "ton-hours",
}
#: The volume a flow is totalled in, where that is not litres.
_VOLUME_OF = {"gal/min": "gal", "cfm": "ft³"}
#: Readings further apart than this are not joined up: the hours between were not measured.
LONGEST_SPACING_H = 1.5
#: Slices a series must hold before "it never goes down" says it is a counter.
SLICES_TO_JUDGE = 24


@dataclass(frozen=True)
class Used:
    """An amount over a period, and in words how it was reached."""

    amount: float
    unit: str
    how: str
    #: The share of the period the readings cover, 0 to 1.
    covered: float


def kind_of(unit: str) -> str:
    """ "energy", "volume", "power" or "volumetric_flow"; "" for what does not add up."""
    from orchestrator.services.units import quantity_kind

    kind = quantity_kind(unit) or ""
    return kind if kind in AMOUNTS | RATES else ""


def climbs(means: Sequence[float]) -> bool:
    """Whether consecutive slices of a series are those of a running total."""
    if len(means) < SLICES_TO_JUDGE or means[-1] <= means[0]:
        return False
    return all(b >= a for a, b in zip(means, means[1:]))


def used(stat: Any, unit: str, window_s: float, counter: bool = False) -> Optional[Used]:
    """What a point's readings amount to over a window, or None when that cannot be said.

    ``stat`` is ``readings.Stat``: the count, the sum, the lowest, the highest and when the first
    and the last reading were taken.
    """
    kind = kind_of(unit)
    if not kind or not stat.n:
        return None
    span_s = (stat.last - stat.first).total_seconds() if stat.first and stat.last else 0.0
    # The last reading holds for one more spacing, so a full day of quarter hours covers the day.
    each_s = span_s / (stat.n - 1) if stat.n > 1 else 0.0
    covered = min(1.0, (span_s + each_s) / window_s) if window_s > 0 else 0.0
    if counter:
        if kind not in AMOUNTS:
            return None
        return Used(stat.high - stat.low, unit, "the running total's rise over the period", covered)
    if kind in AMOUNTS:
        return Used(stat.total, unit, "each reading is the amount of its own interval", covered)
    if stat.n < 2 or not 0 < each_s <= LONGEST_SPACING_H * 3600:
        return None
    if kind == "power":
        from orchestrator.services.units import normalise

        energy = _ENERGY_OF.get(normalise(unit))
        if not energy:
            return None
        amount = stat.total * each_s / 3600.0
        return Used(amount, energy, "power multiplied by the time between readings", covered)
    from orchestrator.services.units import normalise, size_of

    volume = _VOLUME_OF.get(normalise(unit), "L")
    per_s, one = size_of(unit, "volumetric_flow"), size_of(volume, "volume")
    if per_s is None or not one:
        return None
    amount = stat.total * each_s * per_s / one
    return Used(amount, volume, "flow multiplied by the time between readings", covered)


def together(parts: Sequence[Used]) -> Optional[Used]:
    """The amounts of several meters as one, or None when they are in different units."""
    if not parts or len({p.unit for p in parts}) != 1:
        return None
    how = sorted({p.how for p in parts})
    return Used(
        sum(p.amount for p in parts), parts[0].unit, "; ".join(how), min(p.covered for p in parts)
    )


async def priced(
    amount: Used,
    question: str,
    window: Tuple[datetime, datetime],
    tz: str,
    sparql: Optional[Callable[[str], Awaitable[Dict[str, Any]]]],
    whole_building: bool,
) -> Dict[str, Any]:
    """What an amount cost, or what it emitted, when the question asks; else {}.

    The tariff, its dates and the grid's carbon intensity are the building's own records and the
    arithmetic is ``utility_cost``'s, so the loop and the aggregate lane give one figure.
    """
    from orchestrator.services import utility_cost as uc
    from orchestrator.services.requested_interval import to_local

    cost, carbon = uc.asks_for_cost(question), uc.asks_for_carbon(question)
    utility = uc.utility_for(None, amount.unit)
    if sparql is None or not utility or not (cost or carbon):
        return {}
    out: Dict[str, Any] = {}
    if cost:
        rows = ((await sparql(uc.TARIFF_QUERY)) or {}).get("results", {}).get("bindings", [])
        start, end = (to_local(t, tz) for t in window)
        tariff = uc.pick_tariff(rows, utility, start, end)
        days = max(1, math.ceil((window[1] - window[0]).total_seconds() / 86400.0 - 1e-6))
        got = uc.cost_of(amount.amount, amount.unit, days, tariff) if tariff else None
        if got is None:
            out["cost"] = f"no single {utility} tariff on record covers this whole period"
        else:
            # The standing charge is the building's; a floor's meter has none of its own.
            total = got["total"] if whole_building else got["energy_cost"]
            out["cost"] = {
                "amount": round(total, 2),
                "currency": tariff["currency"],
                "tariff": tariff["id"],
                "rate": tariff["rate"],
                "rate_per": tariff["rate_unit"],
                "standing_charge_included": round(got["standing"], 2) if whole_building else 0,
                "note": "excludes VAT",
            }
            if amount.covered < 0.95:
                # Told to give the cost of a day as well, the model divided by itself, and a
                # month's bill was refused for a figure no lookup returned (BUG-2142).
                a_day = got["energy_cost"] / amount.covered / days
                standing = got["standing"] if whole_building else 0
                out["cost"].update(
                    covers=f"{100 * amount.covered:.0f}% of the period",
                    a_day_with_readings=round(a_day, 2),
                    estimate_for_the_whole_period=round(a_day * days + standing),
                    estimate_is="if the days without readings were like the others; say that",
                )
    if carbon and utility == "electricity":
        rows = ((await sparql(uc.CARBON_QUERY)) or {}).get("results", {}).get("bindings", [])
        factors = sorted({float(r["f"]["value"]) for r in rows if (r.get("f") or {}).get("value")})
        to_kwh = uc.rate_factor(amount.unit, "kwh")
        if len(factors) == 1 and to_kwh:
            out["emissions"] = {
                "kg_co2e": round(amount.amount * to_kwh * factors[0] / 1000.0, 1),
                "grams_per_kwh": factors[0],
                "note": "electricity only, at the grid carbon intensity the building declares",
            }
        else:
            out["emissions"] = "the building declares no single grid carbon intensity"
    return out
