"""What a meter counted: amounts that add up over a period and over the parts of a building.

"How much electricity did we use last week?" was answered "the building has no sensor that
records electricity usage" by a building with a meter on every floor (BUG-1846). Two things were
missing: nothing added the floors up, and a period's figure was only ever an average.

A temperature is averaged. A meter's readings are ADDED, and how depends on what one reading is:

    energy, volume      each reading is the amount of its own interval, so they are summed
    power, flow         each reading is a rate, so it is multiplied by the time it held
    a running total     the counter only climbs, so the amount is where it stood at the end of the
                        period less where it stood at its start

The first two rules are the aggregate lane's (``aggregate_lane._answer_energy`` and
``_answer_power_energy``), so the loop and the lane give one total. The third is for buildings
whose meters export the counter itself, which many do: its sum would be thousands of times the
amount used. A unit does not say which of the two an energy series is, so the readings are asked:
a counter does not go down (``climbs``).

Where a counter stood at the edge of a period is seldom one of the period's own readings. The
last one less the first left out what was used after the last: 4 kWh of a month, but one part in
forty-eight of a day of half hours, half of an hour, and all of a period with a single reading.
The readings on both sides of an edge give it (``beyond``).

Building-agnostic: only units are read here.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from . import one_sentence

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
#: The same for slices of a day: a meter that somebody reads once a day, a week or a month.
DAYS_TO_JUDGE = 10
#: The reading after a period says where a counter stood at its end when it is no further from
#: the last one than this many times the usual spacing.
NEAR_ENOUGH = 1.5


@dataclass(frozen=True)
class Used:
    """An amount over a period, and in words how it was reached."""

    amount: float
    unit: str
    how: str
    #: The share of the period the readings cover, 0 to 1.
    covered: float
    #: The amount in one hour of the time the readings cover, whatever part of a period that is.
    per_hour: Optional[float] = None


def kind_of(unit: str) -> str:
    """ "energy", "volume", "power" or "volumetric_flow"; "" for what does not add up."""
    from orchestrator.services.units import quantity_kind

    kind = quantity_kind(unit) or ""
    return kind if kind in AMOUNTS | RATES else ""


def climbs(means: Sequence[float], enough: int = SLICES_TO_JUDGE) -> bool:
    """Whether consecutive slices of a series are those of a running total."""
    if len(means) < enough or means[-1] <= means[0]:
        return False
    return not goes_down(means)


def goes_down(means: Sequence[float]) -> bool:
    """Whether a series falls anywhere, which a running total does not."""
    return any(b < a for a, b in zip(means, means[1:]))


@dataclass(frozen=True)
class Beyond:
    """What a counter rose between a period's edges and its first and last reading."""

    before: float
    after: float
    #: The part of the period that the readings and the two rises stand for.
    since: datetime
    until: datetime


#: A reading beside a period: when it was taken and what it read.
Beside = Optional[Tuple[datetime, float]]


def beyond(stat: Any, earlier: Beside, later: Beside, start: datetime, end: datetime) -> Beyond:
    """The two rises, each a share of the step between the readings on both sides of an edge.

    A step longer than usual is left out: the meter did not send, and when it was used is not
    known.
    """
    steps = [stat.first - earlier[0]] if earlier else []
    steps += [later[0] - stat.last] if later else []
    usual = (stat.last - stat.first) / (stat.n - 1) if stat.n > 1 else min(steps, default=None)
    before = after = 0.0
    since, until = stat.first, stat.last
    if earlier and start < stat.first and earlier[1] <= stat.low:
        step = stat.first - earlier[0]
        if step <= NEAR_ENOUGH * usual:
            before, since = (stat.low - earlier[1]) * ((stat.first - start) / step), start
    if later and end > stat.last and later[1] >= stat.high:
        step = later[0] - stat.last
        if step <= NEAR_ENOUGH * usual:
            share = min(1.0, (end - stat.last) / step)
            after, until = (later[1] - stat.high) * share, end
    return Beyond(before, after, since, until)


def in_each_slice(buckets: Sequence[Any], after: float = 0.0) -> List[Any]:
    """A counter's slices as what was counted in each, shaped like those of an amount.

    A slice ends where the next one begins, so its amount is the next one's first reading less
    its own. Before a gap, only what its own readings show is counted.
    """
    out = []
    for b, following in zip(buckets, [*buckets[1:], None]):
        if b.low is None or b.high is None:
            return []
        if following is None:
            rose = b.high + after - b.low
        elif following.index == b.index + 1:
            rose = following.low - b.low
        else:
            rose = b.high - b.low
        out.append(type(b)(b.index, b.n, rose / b.n))
    return out


#: A slice of more readings than this is out by little when it has one too many or too few.
_FEW_READINGS = 20
#: So many slices with one too many make an early meter. A single one is a reading that fell late.
_AN_EARLY_METER = 2


def evened(buckets: Sequence[Any], whole: Callable[[int], bool]) -> List[Any]:
    """A meter's slices, those with one reading more or less than usual given the usual number.

    A meter that sends every quarter of an hour, and a second late each time, puts five readings
    in one hour and four in the next. The hour with five was a "spike" on all six floors at once,
    and the others were told as hours "not all of whose readings are there" (31 December 2026).
    ``whole`` says whether a slice has passed and lies in the period: one that is cut is left.

    A meter that sends a little early has more readings in a day than the usual number for every
    hour makes. Its hours get the average number then, so that they add up to what it counted:
    with four for each, the day's average power was above its peak.
    """
    counts = [b.n for b in buckets if whole(b.index)]
    usual = round(statistics.median(counts)) if len(counts) > 2 else 0
    if not 0 < usual <= _FEW_READINGS:
        return list(buckets)
    # One of two is half of them, and no drift: that slice stays one that is read in part.
    near = {usual, usual + 1, *((usual - 1,) if usual > 2 else ())}
    early = counts.count(usual + 1) >= _AN_EARLY_METER
    count = max(usual, statistics.fmean(n for n in counts if n in near)) if early else usual
    return [replace(b, n=count) if b.n in near and whole(b.index) else b for b in buckets]


#: Words that ask how fast, and not how much: "the electric power on Sunday" is in kilowatts.
_A_RATE_RE = re.compile(r"\b(?:power|demand|load|draw|flow|rate|speed|kw|watts?)\b", re.IGNORECASE)


def wants_the_amount(quantity: str) -> bool:
    """Whether a quantity is asked for as what was used, and not as a rate.

    "How much electricity do we use on a normal Sunday?" was answered "36.04 kWh": the average
    demand in kilowatts, with the unit of an amount put to it.
    """
    return not _A_RATE_RE.search(str(quantity or ""))


def one_reading(unit: str, each_s: float) -> Optional[Tuple[float, str]]:
    """What a rate of one amounts to over the time a reading holds, and the unit of that."""
    from orchestrator.services.units import normalise, size_of

    kind = kind_of(unit)
    if kind == "power":
        energy = _ENERGY_OF.get(normalise(unit))
        return (each_s / 3600.0, energy) if energy else None
    if kind != "volumetric_flow":
        return None
    volume = _VOLUME_OF.get(normalise(unit), "L")
    per_s, one = size_of(unit, "volumetric_flow"), size_of(volume, "volume")
    return (each_s * per_s / one, volume) if per_s is not None and one else None


def used(
    stat: Any, unit: str, window_s: float, counter: bool = False, edges: Optional[Beyond] = None
) -> Optional[Used]:
    """What a point's readings amount to over a window, or None when that cannot be said.

    ``stat`` is ``readings.Stat``: the count, the sum, the lowest, the highest and when the first
    and the last reading were taken. ``edges`` is what a counter rose beside them.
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
        amount = stat.high - stat.low
        if edges:
            amount += edges.before + edges.after
            known_s = (edges.until - edges.since).total_seconds()
            if known_s > 0 and window_s > 0:
                covered = max(covered, min(1.0, known_s / window_s))
        if not covered:
            return None  # one reading, and none beside it: how much it rose is not known
        return Used(amount, unit, "the running total's rise over the period", covered)
    if kind in AMOUNTS:
        held_s = span_s + each_s
        pace = stat.total * 3600.0 / held_s if held_s > 0 else None
        how = "each reading is the amount of its own interval"
        return Used(stat.total, unit, how, covered, pace)
    if stat.n < 2 or not 0 < each_s <= LONGEST_SPACING_H * 3600:
        return None
    held = one_reading(unit, each_s)
    if held is None:
        return None
    how = f"{'power' if kind == 'power' else 'flow'} multiplied by the time between readings"
    return Used(stat.total * held[0], held[1], how, covered)


def together(parts: Sequence[Used]) -> Optional[Used]:
    """The amounts of several meters as one, or None when they are in different units."""
    if not parts or len({p.unit for p in parts}) != 1:
        return None
    how = sorted({p.how for p in parts})
    paces = [p.per_hour for p in parts if p.per_hour is not None]
    return Used(
        sum(p.amount for p in parts),
        parts[0].unit,
        "; ".join(how),
        min(p.covered for p in parts),
        sum(paces) if len(paces) == len(parts) else None,
    )


_SHARES = {"five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "twenty-five": 25, "thirty": 30,
           "forty": 40, "fifty": 50, "a tenth": 10, "a fifth": 20, "a quarter": 25,
           "a third": 100 / 3, "half": 50}  # fmt: skip
_A_SHARE = (
    r"(?:(?P<n>\d{1,2}(?:\.\d+)?|"
    + "|".join(k for k in sorted(_SHARES, key=len, reverse=True) if " " not in k and k != "half")
    + r")\s*(?:%|per\s?cent)|(?P<part>a\s+(?:tenth|fifth|quarter|third)|half))"
)
_LESS_RE = one_sentence.compiled(
    rf"\b{_A_SHARE}\s*(?:less|lower|fewer|reduction|cut|saving|drop|off)\b(?!\s+than\b)|"
    r"\b(?:cut|reduc\w+|lower\w*|sav(?:e|ed|ing)|drop\w*|used?|using)\b[^.?!]{0,50}?\b(?:by\s+)?"
    + _A_SHARE.replace("?P<n>", "?P<n2>").replace("?P<part>", "?P<part2>"),
    re.IGNORECASE,
)
_SAVES_RE = re.compile(r"\b(?:sav\w+|would|could|if|suppose|imagine)\b", re.IGNORECASE)


def share_less(question: str) -> Optional[float]:
    """The part less a question supposes is used, in per cent, or None when it supposes none."""
    found = _LESS_RE.search(question or "") if _SAVES_RE.search(question or "") else None
    if not found:
        return None
    said = " ".join(next(g for g in found.groups() if g).lower().split())
    share = _SHARES.get(said) or (float(said) if re.fullmatch(r"[\d.]+", said) else 0)
    return share if 0 < share < 100 else None


def _past_its_end(tariff: Dict[str, Any]) -> Dict[str, Any]:
    """What a cost has to say beside it when its tariff has ended and has no successor; else {}."""
    from orchestrator.services.utility_cost import ended_on

    ended = ended_on(tariff)
    if not ended:
        return {}
    return {
        "tariff_ended": ended,
        "say_of_the_tariff": f"give the cost, and say in a few words that it is at the last rate on "
        f"record: that tariff ended on {ended} and no newer one is recorded yet",
    }


async def with_less_use(
    a_day: float,
    unit: str,
    question: str,
    now: datetime,
    tz: str,
    sparql: Optional[Callable[[str], Awaitable[Dict[str, Any]]]],
) -> Dict[str, Any]:
    """What a year would be with the share less that a question supposes; else {}.

    "What would ten percent less save us in a year?" was worked out rightly by the model and
    refused, because no lookup had given a figure of it (BUG-2447).
    """
    from orchestrator.services import utility_cost as uc
    from orchestrator.services.requested_interval import to_local

    share = share_less(question)
    if share is None:
        return {}
    a_year = a_day * 365
    saved = a_year * share / 100
    out: Dict[str, Any] = {
        "share_less": f"{share:.3g}%",
        "a_year_at_this_rate": round(a_year),
        "saved_in_a_year": round(saved),
        "unit": unit,
        "estimate_is": "365 days like the average day that has readings: say that it is an estimate",
    }
    utility = uc.utility_for(None, unit)
    if sparql is not None and utility:
        rows = ((await sparql(uc.TARIFF_QUERY)) or {}).get("results", {}).get("bindings", [])
        today = to_local(now, tz)
        tariff = uc.pick_tariff(rows, utility, today, today)
        got = uc.cost_of(saved, unit, 0, tariff) if tariff else None
        out["saved_in_money"] = (
            {
                "amount_a_year": round(got["energy_cost"]),
                "currency": tariff["currency"],
                "rate": tariff["rate"],
                "rate_per": tariff["rate_unit"],
                "tariff": tariff["id"],
                "note": "at today's tariff, excludes VAT; the standing charge stays the same",
                **_past_its_end(tariff),
            }
            if got
            else f"no single {utility} tariff on record is in force today, so no money can be given"
        )
    return {"with_less_use": out}


async def for_a_coming_period(
    a_day: float,
    unit: str,
    question: str,
    now: datetime,
    tz: str,
    sparql: Optional[Callable[[str], Awaitable[Dict[str, Any]]]],
    whole_building: bool,
) -> Dict[str, Any]:
    """What the coming month, week, quarter or year would cost at the days just read; else {}.

    "What will our electricity cost next month?" was refused with the use, the rate and the days
    all at hand: the sum of the three was the model's own, and no lookup had given it.
    """
    from orchestrator.services import utility_cost as uc
    from orchestrator.services.agent import tariffs
    from orchestrator.services.requested_interval import to_local

    ahead = tariffs.coming(question, to_local(now, tz))
    utility = uc.utility_for(None, unit)
    if not ahead or sparql is None or not utility or not uc.asks_for_cost(question):
        return {}
    name, first, last = ahead
    rows = ((await sparql(uc.TARIFF_QUERY)) or {}).get("results", {}).get("bindings", [])
    tariff = uc.pick_tariff(
        rows,
        utility,
        datetime(first.year, first.month, first.day),
        datetime(last.year, last.month, last.day),
    )
    days = (last - first).days + 1
    got = uc.cost_of(a_day * days, unit, days, tariff) if tariff else None
    if got is None:
        return {"estimate_ahead": f"no single {utility} tariff on record can be used for {name}"}
    return {
        "estimate_ahead": {
            "for": f"{name}, {first} to {last}",
            "days": days,
            "amount": round(a_day * days),
            "unit": unit,
            "cost": round(got["total"] if whole_building else got["energy_cost"]),
            "currency": tariff["currency"],
            "rate": tariff["rate"],
            "rate_per": tariff["rate_unit"],
            "tariff": tariff["id"],
            "read_first": "answer with this cost and say that it is an estimate, as if every day "
            "were like the average day of the period read here; closures, weather and how full the "
            "building is will change it. It excludes VAT",
            **_past_its_end(tariff),
        }
    }


async def priced_each(
    rows: Sequence[Dict[str, Any]],
    unit: str,
    question: str,
    window: Tuple[datetime, datetime],
    tz: str,
    sparql: Optional[Callable[[str], Awaitable[Dict[str, Any]]]],
) -> Dict[str, Any]:
    """Gives each ranked amount its cost when the question asks that, and says at which rate."""
    from orchestrator.services import utility_cost as uc
    from orchestrator.services.requested_interval import to_local

    utility = uc.utility_for(None, unit)
    if sparql is None or not utility or kind_of(unit) not in AMOUNTS:
        return {}
    if not uc.asks_for_cost(question):
        return {}
    held = ((await sparql(uc.TARIFF_QUERY)) or {}).get("results", {}).get("bindings", [])
    tariff = uc.pick_tariff(held, utility, *(to_local(t, tz) for t in window))
    if not tariff or not uc.cost_of(1.0, unit, 0, tariff):
        return {"cost_of_each": f"no single {utility} tariff on record covers this whole period"}
    for row in rows:
        row["cost"] = round(uc.cost_of(float(row["value"]), unit, 0, tariff)["energy_cost"], 2)
    return {
        "cost_of_each": {
            "currency": tariff["currency"],
            "rate": tariff["rate"],
            "rate_per": tariff["rate_unit"],
            "tariff": tariff["id"],
            "note": f"{utility} only, excludes VAT and the building's standing charge",
            **_past_its_end(tariff),
        }
    }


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
                **_past_its_end(tariff),
            }
            if 0 < amount.covered < 0.95:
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
