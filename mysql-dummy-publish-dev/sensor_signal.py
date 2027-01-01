# -*- coding: utf-8 -*-
"""Generated readings that look like a building rather than a random number generator.

WHY THIS EXISTS (CAVEAT-405)
----------------------------
Every value this publisher wrote was an independent uniform draw across the modality's
range. That is white noise, and a detector keyed on deviation-from-recent-behaviour fires
almost everywhere on white noise. Measured on bldg1 across five anomaly sweeps, stable and
unaffected by the BUG-403 clock fix:

    findings 128,230-131,022 per sweep
    spike    119,579-124,442 of them, on 1,859 points -- about 64 per point
    organic context: 8,289 episodes on 1,835 sensors in a single hour

Injected faults were still found 2/2 with precision 1.0 against the labels, so the graded
scorecard was never wrong. But those same episodes are persisted and feed the anomaly and
events lanes, so a user asking "any anomalies this week" got a number assembled from noise.
A building whose every sensor is anomalous every minute is not a building.

WHAT MAKES A READING PLAUSIBLE
------------------------------
Three properties, and the old generator had none of them:

1. **Persistence.** A room's temperature at 10:00:30 is close to what it was at 10:00:00.
   Modelled as first-order mean reversion toward a moving centre, which is what makes a
   genuine spike stand out from ordinary movement.
2. **A daily cycle.** Occupancy, CO2 and light track the working day; temperature drifts
   mildly; a door contact does not follow a sine wave at all. This held for the CONTINUOUS
   branch only until 2026-09-30: the binary branch never called ``centre()`` and so never
   read the clock, which put a presence FLAG and the occupancy COUNT of the same room on two
   models that disagreed by construction (BUG-1130). Both branches now read one clock.
3. **A per-sensor offset.** Two rooms on the same floor must not be identical, or
   ``drift_vs_peers`` has no peer group worth comparing against. Derived from the uuid so
   it is stable across restarts rather than re-randomised each boot.

CADENCE
-------
Per modality, not one global tick -- the user's explicit choice (CAVEAT-233): "i dont mind
having different time intervals for different sensors". A CO2 sensor reporting every minute
and an energy meter every fifteen is what real buildings do, and it also cuts write volume
by roughly 80% against writing all 2,156 points every 30 seconds.

Cadence and detector windows are COUPLED, and that coupling has bitten this project twice
(CAVEAT-401, and again in the injector). Any modality's cadence must stay short enough that
the longest detector window still contains enough samples to judge: at 900s, six hours is
24 samples, above the 12-sample floor the detectors apply. Lengthening these further needs
that arithmetic redone.
"""

from __future__ import annotations

import hashlib
import math
import os
import random
from datetime import datetime
from typing import Dict, List, Optional, Tuple

#: Seconds between writes, per value_col. Absent -> _DEFAULT_CADENCE_S.
CADENCE_S: Dict[str, int] = {
    "co2_ppm": 60,
    "occupancy": 60,
    "noise_db": 60,
    "voc": 120,
    "lux": 120,
    "temp_c": 300,
    "rh_pct": 300,
    "flow_lpm": 300,
    "vib_mm_s": 300,
    "pm25": 300,
    "contact": 300,
    "runtime_h": 600,
    "kwh": 900,
    "pv_kw": 900,
    "water_l": 900,
    "generic": 300,
}
_DEFAULT_CADENCE_S = 300

#: How strongly each modality follows the working day. 0 = flat, 1 = full swing.
DIURNAL: Dict[str, float] = {
    "occupancy": 0.9,
    "lux": 0.8,
    "co2_ppm": 0.7,
    "noise_db": 0.5,
    "kwh": 0.5,
    "voc": 0.4,
    "temp_c": 0.3,
    "rh_pct": 0.3,
    "flow_lpm": 0.3,
    "contact": 0.0,
}
_DEFAULT_DIURNAL = 0.2

#: Fraction of the gap to the centre closed each step. Small = sticky, 1.0 = memoryless.
#: 0.15 gives a series that moves visibly within an hour and never jumps a third of its
#: range between consecutive samples, which is what the old generator did on every write.
_REVERSION = 0.15

#: Noise as a fraction of the range, applied per step.
_STEP_NOISE = 0.012

#: Probability a binary point flips state on any given write, AT THE REFERENCE CADENCE. A
#: door that opens and shuts every 30 seconds is not a door; roughly one change an hour at a
#: 300s cadence.
_FLIP_P = 0.08

#: The cadence _FLIP_P was quoted against. A per-write probability is not a rate: a point
#: written every 60s takes five times as many draws in an hour as one written every 300s, so
#: a constant _FLIP_P made the 60s occupancy flags change five times as often as the comment
#: above claims (BUG-1130: measured 0.0743 flips per write at a ~75s live cadence, which is
#: a room whose presence changes every 13 minutes, all night). Scaling by the point's own
#: cadence makes _FLIP_P mean what it says for every modality. `contact` sits at 300s, so
#: this factor is exactly 1.0 there and door behaviour is unchanged.
_FLIP_REFERENCE_CADENCE_S = 300

#: uuid -> last value written. In-memory: a restart re-seeds from the diurnal centre, which
#: is a plausible reading rather than a discontinuity.
_LAST_VALUE: Dict[str, float] = {}

#: uuid -> monotonic seconds at last write, so each point keeps its own cadence.
_LAST_WRITE: Dict[str, float] = {}


def reset_state() -> None:
    """Forget all per-sensor state. For tests."""
    _LAST_VALUE.clear()
    _LAST_WRITE.clear()


def cadence_for(value_col: str) -> int:
    return CADENCE_S.get(value_col, _DEFAULT_CADENCE_S)


def due(uuid: str, value_col: str, now_s: float) -> bool:
    """Has this point's own interval elapsed? A point never written is always due."""
    last = _LAST_WRITE.get(uuid)
    return last is None or (now_s - last) >= cadence_for(value_col)


def mark_written(uuid: str, now_s: float) -> None:
    _LAST_WRITE[uuid] = now_s


def _phase(uuid: str) -> float:
    """A stable -0.5..0.5 offset per sensor, so peers differ but do not wander."""
    digest = hashlib.sha256(uuid.encode("utf-8")).digest()
    return (digest[0] / 255.0) - 0.5


def centre(value_col: str, lo: float, hi: float, when: datetime, phase: float) -> float:
    """Where this signal should sit right now, before noise."""
    swing = DIURNAL.get(value_col, _DEFAULT_DIURNAL)
    hours = when.hour + when.minute / 60.0
    # Trough overnight, peak around 13:00.
    cycle = (math.sin((hours - 7.0) / 24.0 * 2 * math.pi) + 1) / 2
    base = lo + (hi - lo) * (0.5 * (1 - swing) + swing * cycle)
    if value_col == "occupancy" and when.weekday() >= 5:
        # A weekend building is mostly empty (BUG-1506): Saturday at 13:00 read as full as a
        # Tuesday. The waste stream's occupancy factor already says the same (0.15).
        base = lo + (base - lo) * 0.15
    return base + (hi - lo) * 0.08 * phase


#: PV generation (BUG-1580). The arrays' power points were shaped like an energy meter -- a mild
#: daytime bump around a mid-range centre -- so a "solar" array reported 1.4 kW at 02:00. A PV
#: array produces nothing at night and follows the sun by day, so its shape is the daylight arc
#: of the building's own latitude and date, scaled by season and by a cloud factor that is fixed
#: per day (a deterministic hash, so a backfill and the live publisher agree on the same day).
_PV_LATITUDE_DEG = float(os.environ.get("BUILDING_LATITUDE", "51.5"))
_PV_TZ = os.environ.get("BUILDING_TIMEZONE", "Europe/London")


def _local(when: datetime, zone: Optional[str] = None) -> datetime:
    """``when`` (naive UTC, the stores' clock) as naive building-local time."""
    try:
        from zoneinfo import ZoneInfo

        return (
            when.replace(tzinfo=ZoneInfo("UTC"))
            .astimezone(ZoneInfo(zone or _PV_TZ))
            .replace(tzinfo=None)
        )
    except Exception:  # no zone database: the UTC clock is a near, honest stand-in
        return when


#: When the building is open, from its own calendar file; None is a building that keeps none, and
#: that is never shut. ``set_calendar`` fills it.
_WEEK: Optional[Dict[int, List[Tuple[int, int]]]] = None
_CLOSURES: List[Tuple[datetime, datetime]] = []
_CALENDAR_TZ: Optional[str] = None
_SHUT_AT: Tuple[Optional[datetime], bool] = (None, False)


def set_calendar(calendar: Optional[Dict[str, object]]) -> None:
    """Follow the building's opening hours and closures (its ``*_calendar.json``)."""
    global _WEEK, _CLOSURES, _CALENDAR_TZ, _SHUT_AT
    told = calendar or {}
    hours = told.get("hours")
    _WEEK = {int(d): [(int(a), int(b)) for a, b in s] for d, s in hours.items()} if hours else None
    _CLOSURES = [
        (datetime.fromisoformat(c["from"]), datetime.fromisoformat(c["to"]))
        for c in (told.get("closures") or [])
    ]
    _CALENDAR_TZ = told.get("timezone") or None
    _SHUT_AT = (None, False)


def shut(when: datetime) -> bool:
    """Is the building closed at ``when`` (naive UTC): a recorded closure, or out of hours?

    CAVEAT-2518: the head counts read the clock and not the calendar, so a building closed for
    Christmas held about 1,500 people at noon.
    """
    global _SHUT_AT
    if _WEEK is None and not _CLOSURES:
        return False
    if _SHUT_AT[0] == when:  # every counter of one pass asks about the same moment
        return _SHUT_AT[1]
    local = _local(when, _CALENDAR_TZ)
    minute = local.hour * 60 + local.minute
    closed = any(a <= local < b for a, b in _CLOSURES) or (
        _WEEK is not None and not any(a <= minute < b for a, b in _WEEK.get(local.weekday(), []))
    )
    _SHUT_AT = (when, closed)
    return closed


def closed_for_days(when: datetime) -> bool:
    """Is ``when`` (naive UTC) inside a recorded closure? An ordinary night is not one."""
    if not _CLOSURES:
        return False
    local = _local(when, _CALENDAR_TZ)
    return any(a <= local < b for a, b in _CLOSURES)


#: Where a reading rests while the building is closed for days, as a share of its own range
#: (CAVEAT-2579). A closure is not a long night: the lights stay off, the windows are shut, nobody
#: draws water, the heating is set back, and only what is never switched off uses electricity. A
#: quantity that is not named here does not depend on people (the outdoor air, the mains voltage, a
#: solar array, humidity) and goes on as it was.
CLOSED_LEVEL: Dict[str, float] = {
    "co2_ppm": 0.03,  # the outdoor air
    "voc": 0.08,
    "pm25": 0.15,
    "pm10": 0.15,
    "pm1": 0.15,
    "aqi": 0.15,
    "noise_db": 0.05,
    "temp_c": 0.05,
    "kwh": 0.20,  # servers, refrigeration, emergency lighting
    "standby": 0.02,
    "water_l": 0.004,  # what the building's meter counts beside the taps: cisterns and plant
    "flow_lpm": 0.0,
    "contact": 0.0,  # shut
    "unused": 0.0,
}
#: The share of the brightest daylight that reaches a room whose lights are off.
_DAYLIGHT_SHARE = 0.15
#: A value column holds a family ("generic", every gas under "voc"), so a point's own name says
#: which quantity it is. The first that fits wins; "" is one that a closure does not change.
_QUANTITY_BY_NAME: Tuple[Tuple[str, str], ...] = (
    ("outdoor", ""),
    ("roof", ""),
    ("rain", ""),
    ("soil", ""),
    ("irradiance", ""),
    ("waste", ""),
    ("water_level", ""),
    ("carbon_monoxide", ""),
    ("nitrogen_dioxide", ""),
    ("no2", ""),
    ("co2", "co2_ppm"),
    ("ev_charger", "unused"),
    ("lift_", "standby"),
    ("elevator", "standby"),
    ("door_sensor", "contact"),
    ("supply_current", "kwh"),
    ("temperature", "temp_c"),
    ("humidity", "rh_pct"),
)


def quantity_of(value_col: str, name: str = "") -> str:
    """The quantity a point measures: by its own name where that says it, else by its column."""
    said = "".join(c if c.isalnum() else "_" for c in str(name or "").lower())
    return next((q for part, q in _QUANTITY_BY_NAME if part in said), value_col)


def closed_level(quantity: str, when: datetime) -> Optional[float]:
    """Where ``quantity`` rests at ``when`` as a share of its range; None when it goes on as ever."""
    if quantity not in CLOSED_LEVEL and quantity != "lux":
        return None
    if not closed_for_days(when):
        return None
    return _DAYLIGHT_SHARE * solar_fraction(when) if quantity == "lux" else CLOSED_LEVEL[quantity]


def solar_fraction(when: datetime) -> float:
    """0..1: how much of its peak a PV array produces at ``when`` (naive UTC). 0 at night."""
    local = _local(when)
    doy = local.timetuple().tm_yday
    # Day length and solar declination for the latitude (standard sunrise equation).
    decl = math.radians(23.44) * math.sin(2 * math.pi * (284 + doy) / 365.0)
    lat = math.radians(_PV_LATITUDE_DEG)
    cos_h = -math.tan(lat) * math.tan(decl)
    cos_h = max(-1.0, min(1.0, cos_h))
    daylen = 2 * math.degrees(math.acos(cos_h)) / 15.0
    # Solar noon on the local clock: 12:00 plus the zone's offset from UTC at this moment.
    offset_h = (local - when).total_seconds() / 3600.0
    noon = 12.0 + offset_h
    hours = local.hour + local.minute / 60.0
    rise, set_ = noon - daylen / 2, noon + daylen / 2
    if not (rise < hours < set_):
        return 0.0
    arc = math.sin(math.pi * (hours - rise) / daylen)
    # Peak elevation sets the season's ceiling: low winter sun gives a fraction of June's output.
    elevation = math.sin(math.pi / 2 - lat + decl)
    digest = hashlib.sha256(local.strftime("%Y-%m-%d").encode("utf-8")).digest()
    cloud = 0.35 + 0.65 * (digest[0] / 255.0)
    return max(0.0, min(1.0, (arc**1.3) * max(0.0, elevation) * cloud))


def flip_rate_for(value_col: str, step_s: Optional[float] = None) -> float:
    """Per-write flip probability for a binary point written every ``step_s`` seconds.

    `_FLIP_P` is a probability per WRITE; the comment on it quotes a rate per HOUR. Those
    are only the same thing at one interval, so the probability is scaled by the interval
    actually being written at. `contact` reports at the reference cadence and is therefore
    unchanged.

    ``step_s`` is for callers that do NOT write at the modality's live cadence -- the gap
    backfill walks 15-minute steps (BUG-1139). Left unset it falls back to the live cadence,
    which is what the publisher wants. Getting this wrong is not cosmetic: a rate tuned for
    60-second writes applied to 15-minute writes mixes fifteen times too slowly, and the
    daily swing the flag is supposed to show comes out muted rather than absent.
    """
    step = float(step_s) if step_s else float(cadence_for(value_col))
    return min(0.5, _FLIP_P * (step / float(_FLIP_REFERENCE_CADENCE_S)))


def on_probability(value_col: str, lo: float, hi: float, when: datetime, phase: float) -> float:
    """How likely a binary point of this modality is to read 1 at this moment.

    THE BINARY BRANCH USED TO IGNORE THE CLOCK ENTIRELY (BUG-1130). It seeded 1 with a fixed
    p=0.25 and flipped with a fixed p=_FLIP_P, so it never called ``centre()``, never read
    ``when``, and ``DIURNAL["occupancy"] = 0.9`` was declared and never seen. A presence flag
    was a coin at 03:00 and the same coin at 13:00, while the occupancy COUNT beside it --
    same room, same phenomenon, lo=0 hi=30 so it took the continuous branch -- rose from 3.9
    to 29.3 across the day. Two series describing one thing, generated by two models that did
    not share a clock.

    The fix is to read the SAME diurnal centre the continuous branch mean-reverts toward, and
    express it as a probability of being on. A modality with ``DIURNAL`` 0.0 (a door contact)
    gets the SAME probability at every hour -- 0.5 plus its own small phase offset -- which is
    the hour-independent behaviour that was there before.
    """
    span = float(hi) - float(lo)
    if span <= 0:
        return 0.5
    p = (centre(value_col, float(lo), float(hi), when, phase) - float(lo)) / span
    return min(1.0, max(0.0, p))


#: Building water use per 15-minute interval: a small overnight base (cisterns, a leak allowance),
#: a cleaning bump before opening, the working day peaking over lunch, and a weekend at about a
#: quarter of a weekday. As a fraction of the point's declared maximum per interval.
_WATER_HOURLY = (
    0.05, 0.04, 0.04, 0.04, 0.05, 0.08, 0.14, 0.22, 0.32, 0.36, 0.38, 0.42,
    0.50, 0.46, 0.38, 0.35, 0.33, 0.30, 0.22, 0.14, 0.10, 0.08, 0.06, 0.05,
)  # fmt: skip
_WATER_DAY_FACTOR = (1.0, 1.0, 1.0, 1.0, 0.95, 0.28, 0.22)


def water_fraction(when: datetime) -> float:
    """Expected share of the maximum interval volume at this local time (deterministic)."""
    local = _local(when)
    h = local.hour + local.minute / 60.0
    i = int(h) % 24
    frac = _WATER_HOURLY[i] + (_WATER_HOURLY[(i + 1) % 24] - _WATER_HOURLY[i]) * (h - int(h))
    return frac * _WATER_DAY_FACTOR[local.weekday()]


def next_value(
    uuid: str,
    value_col: str,
    lo: float,
    hi: float,
    dec: int,
    when: Optional[datetime] = None,
    step_s: Optional[float] = None,
    quantity: Optional[str] = None,
) -> Tuple[float, float]:
    """The next reading for this point, and the raw float behind it.

    Binary points (a 0/1 contact) hold their state and flip occasionally; everything else
    mean-reverts toward its diurnal centre with bounded per-step noise. Both branches read
    the same clock -- see ``on_probability`` for why that sentence had to be written.

    ``step_s`` names the interval between consecutive calls when it is not this modality's
    live cadence; only the gap backfill needs it. See ``flip_rate_for``.

    ``quantity`` is what the point measures when its column holds more than one thing; see
    ``quantity_of``. It decides only what a closure does to the reading.
    """
    when = when or datetime.utcnow()
    phase = _phase(uuid)
    span = float(hi) - float(lo)

    if value_col == "occupancy" and shut(when):
        # Nobody is in a closed building: not few people, none.
        _LAST_VALUE[uuid] = 0.0
        return (0 if dec == 0 else 0.0), 0.0

    level = closed_level(value_col if quantity is None else quantity, when)
    if level is not None:
        # Nought is nought at once: a lamp is off, a window is shut. Anything else settles from
        # where it was, as a room that people have left does, and then hardly moves.
        value = float(lo) + span * level
        prev = _LAST_VALUE.get(uuid)
        if level > 0:
            if prev is not None:
                value = prev + _REVERSION * (value - prev)
            value += random.gauss(0, span * _STEP_NOISE * 0.2)  # nosec B311 - synthetic data
        value = max(float(lo), min(float(hi), value))
        _LAST_VALUE[uuid] = value
        return (int(round(value)) if dec == 0 else round(value, dec)), value

    if value_col == "pv_kw":
        # The sun, not a mean-reverting centre: zero at night exactly, and a small per-reading
        # flicker by day (a passing cloud), never a negative output.
        frac = solar_fraction(when)
        value = 0.0
        if frac > 0:
            value = float(hi) * frac * (1.0 + random.gauss(0, 0.03))  # nosec B311 - synthetic
        value = max(0.0, min(float(hi), value))
        _LAST_VALUE[uuid] = value
        return (int(round(value)) if dec == 0 else round(value, dec)), value

    if value_col == "water_l":
        # Volume drawn in the interval, following the working week; never negative.
        value = float(hi) * water_fraction(when) * (1.0 + random.gauss(0, 0.08))  # nosec B311
        value = max(float(lo), min(float(hi), value))
        _LAST_VALUE[uuid] = value
        return (int(round(value)) if dec == 0 else round(value, dec)), value

    if dec == 0 and span <= 1.0:
        p_on = on_probability(value_col, lo, hi, when, phase)
        rate = flip_rate_for(value_col, step_s)
        prev = _LAST_VALUE.get(uuid)
        if prev is None:
            # Seed FROM the current hour, not from a fixed 0.25, so a restart at 03:00 does
            # not start a quarter of the building occupied.
            state = 1.0 if random.random() < p_on else 0.0  # nosec B311 - synthetic data
        else:
            # A two-state Markov chain whose stationary distribution IS p_on, so the flag
            # tracks the day while still holding state. a + b is pinned at 2 * rate, which
            # makes the flip rate at p_on = 0.5 exactly what it was before this change.
            p_switch = 2.0 * rate * (p_on if prev < 0.5 else (1.0 - p_on))
            flipped = random.random() < p_switch  # nosec B311 - synthetic data
            state = (0.0 if prev >= 0.5 else 1.0) if flipped else prev
        _LAST_VALUE[uuid] = state
        return int(state), state

    target = centre(value_col, float(lo), float(hi), when, phase)
    prev = _LAST_VALUE.get(uuid)
    if prev is None:
        value = target + random.gauss(0, span * _STEP_NOISE)  # nosec B311 - synthetic data
    else:
        value = prev + _REVERSION * (target - prev)
        value += random.gauss(0, span * _STEP_NOISE)  # nosec B311 - synthetic data
    value = max(float(lo), min(float(hi), value))
    _LAST_VALUE[uuid] = value
    return (int(round(value)) if dec == 0 else round(value, dec)), value
