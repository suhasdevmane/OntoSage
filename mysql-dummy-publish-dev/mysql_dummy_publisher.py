#!/usr/bin/env python3
"""
Continuous MySQL dummy data publisher for sensordb.sensor_data
- Inserts indefinitely until interrupted (Ctrl+C or SIGTERM)
- Graceful shutdown and resource cleanup
- Optional batching (executemany) for higher throughput
- Exponential backoff on transient failures
Requires: pip install PyMySQL
"""
from __future__ import annotations

import calendar
import glob
import hashlib
import json
import os
import random
import re
import signal
import sys
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

# NOT `import signal`: that name is the stdlib module, used below for SIGTERM.
import sensor_signal as _signal

try:
    import pymysql
except Exception:
    print("PyMySQL is required. Install it with: pip install PyMySQL", file=sys.stderr)
    raise

# Global maps
SENSOR_MAP = {}  # UUID -> Sensor Name
SCHEMA_MAP = {}  # UUID -> {data_type, precision, scale}

# Debug tracking
LAST_SENT_DATA = {}  # Stores last sent row for debug logging
LAST_DEBUG_TIME = 0  # Timestamp of last debug print


def load_sensor_map(filepath="sensor_uuids.json"):
    global SENSOR_MAP
    try:
        # Resolve path relative to script location
        script_dir = os.path.dirname(os.path.abspath(__file__))
        full_path = os.path.join(script_dir, filepath)

        with open(full_path, "r") as f:
            data = json.load(f)
            # Create reverse map: UUID -> Name
            SENSOR_MAP = {v: k for k, v in data.items()}
        print(f"[py-dummy] Loaded {len(SENSOR_MAP)} sensors from {filepath}")
    except Exception as e:
        print(f"[py-dummy] Warning: Could not load sensor map from {filepath}: {e}")


def load_schema_map(filepath="postgresql columns.csv"):
    # global SCHEMA_MAP  # Not needed for in-place modification
    try:
        import csv

        script_dir = os.path.dirname(os.path.abspath(__file__))
        full_path = os.path.join(script_dir, filepath)

        with open(full_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                uuid = row["COLUMN_NAME"]
                data_type = row["DATA_TYPE"]
                precision = row.get("NUMERIC_PRECISION", "NULL")
                scale = row.get("NUMERIC_SCALE", "NULL")

                # Skip the Datetime column
                if uuid.lower() == "datetime":
                    continue

                SCHEMA_MAP[uuid] = {
                    "data_type": data_type,
                    "precision": int(precision) if precision != "NULL" else None,
                    "scale": int(scale) if scale != "NULL" else None,
                }
        print(f"[py-dummy] Loaded {len(SCHEMA_MAP)} column schemas from {filepath}")
    except Exception as e:
        print(f"[py-dummy] Warning: Could not load schema map from {filepath}: {e}")


# ── Narrow per-modality tables (uuid, datetime, value) ──────────────────────
# Standardized out of input/data CSVs. Published live alongside the wide table so
# "now" queries for energy/occupancy/water/noise/IAQ/light/equipment stay fresh.
NARROW_SENSORS: List[Dict[str, str]] = []  # [{uuid, table, value_col}]
_NARROW_RANGES = {
    "kwh": (1.0, 6.0, 2),
    "occupancy": (0, 30, 0),
    "flow_lpm": (0.0, 2.0, 3),
    "noise_db": (30.0, 70.0, 1),
    "pm25": (5.0, 35.0, 1),
    "voc": (50.0, 350.0, 0),
    "lux": (0.0, 600.0, 0),
    "vib_mm_s": (0.1, 1.2, 2),
    "runtime_h": (0.0, 1.0, 3),
    # Added when the publisher was widened from 19 hand-listed points to every point the
    # ontology registers to a narrow store (BUG-390). Without these the fallback range
    # applies, and (0, 100) is not merely vague for these modalities — it is impossible.
    # A CO2 reading of 12 ppm is below the outdoor atmosphere; a room at 3 degrees is not a
    # plausible office. Generated data still has to be data a building could produce, or the
    # first thing anyone notices about the system is that its readings are nonsense.
    "temp_c": (18.0, 26.0, 1),
    "rh_pct": (30.0, 65.0, 1),
    "co2_ppm": (400, 1200, 0),
    "contact": (0, 1, 0),  # a door or window is open or shut, never 0.47
}


def _narrow_map_path():
    """The narrow publish map for whichever building is mounted.

    Prefers the GENERATED complete map (``*_narrow_publish_map.json``, produced by
    scripts/generate_publisher_map.py from the live graph) and falls back to the older
    hand-written extension file so a building that has not generated one still publishes
    something. Discovered by glob rather than named per building, so no building id appears
    in this service.
    """
    override = os.environ.get("NARROW_MAP", "").strip()
    if override:
        return override
    generated = sorted(glob.glob("/app/input/*_narrow_publish_map.json"))
    if generated:
        return generated[0]
    legacy = sorted(glob.glob("/app/input/*_timeseries_extension_uuids.json"))
    return legacy[0] if legacy else "/app/input/narrow_publish_map.json"


def load_narrow_sensors(filepath=None):
    global NARROW_SENSORS
    filepath = filepath or _narrow_map_path()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        entries = data.values() if isinstance(data, dict) else data
        NARROW_SENSORS = [
            {
                "uuid": e["uuid"],
                "table": e["table"],
                "label": e.get("label"),
                "value_col": e.get("value_col", "generic"),
                # What it measures, which its column does not always say (CAVEAT-2579).
                "quantity": _signal.quantity_of(
                    e.get("value_col", "generic"), e.get("sensor") or e.get("label") or ""
                ),
                # The point's own ordinary range, where the ontology declares one. Dropping
                # these here is what left every gas sharing the `voc` column's range.
                "lo": e.get("lo"),
                "hi": e.get("hi"),
                "dec": e.get("dec", 2),
                # BUG-1506: a floor counter is the SUM of its spaces' people counts and a
                # presence flag is "its space's count >= 1", so the streams cannot disagree.
                "derive": e.get("derive"),
            }
            for e in entries
            if e.get("uuid") and e.get("table")
        ]
        tables = sorted({s["table"] for s in NARROW_SENSORS})
        print(
            f"[py-dummy] Loaded {len(NARROW_SENSORS)} narrow sensors across "
            f"{len(tables)} table(s) from {filepath}"
        )
    except Exception as e:
        print(f"[py-dummy] Narrow sensors not loaded ({filepath}): {e}")


#: The calendar file last read, as (path, modified at), so a tick only looks at its date.
_CALENDAR_READ: Tuple[Optional[str], Optional[float]] = (None, None)


def load_calendar(filepath: Optional[str] = None) -> bool:
    """Follow the building's ``*_calendar.json`` (opening hours and closures). True when read.

    The orchestrator writes it from the graph at every start, so a building booted for the first
    time has none yet; it is looked for again at each tick and read when it is new.
    """
    global _CALENDAR_READ
    path = filepath or os.environ.get("BUILDING_CALENDAR", "").strip()
    if not path:
        path = next(iter(sorted(glob.glob("/app/input/*_calendar.json"))), "")
    try:
        stamp = os.path.getmtime(path) if path else None
        if stamp is None or (path, stamp) == _CALENDAR_READ:
            return False
        with open(path, "r", encoding="utf-8") as fh:
            calendar_told = json.load(fh)
        _signal.set_calendar(calendar_told)
    except Exception as e:  # the last calendar that was read stays in force
        print(f"[py-dummy] calendar not read ({path}): {e}", flush=True)
        return False
    _CALENDAR_READ = (path, stamp)
    print(
        f"[py-dummy] calendar: hours {'known' if calendar_told.get('hours') else 'not known'}, "
        f"{len(calendar_told.get('closures') or [])} closure(s)",
        flush=True,
    )
    return True


def _modality_of(table: str) -> str:
    """value_col for a table that does not declare one (the extended stores).

    `sensor_data_floors04` and `sensor_data_synth` hold mixed modalities in one table, so
    there is no single right answer; `generic` gives them the default cadence and a mild
    daily swing, which is honest about not knowing rather than asserting a wrong shape.
    """
    stem = re.sub(r"_data$", "", table).lower()
    return _TABLE_TO_VALUE_COL.get(stem, "generic")


#: Table stem -> value_col, for tables whose modality is unambiguous.
_TABLE_TO_VALUE_COL = {
    "co2": "co2_ppm",
    "temperature": "temp_c",
    "humidity": "rh_pct",
    "occupancy": "occupancy",
    "noise": "noise_db",
    "light": "lux",
    "energy": "kwh",
    "submeter": "kwh",
    "water": "flow_lpm",
    "waterflow": "flow_lpm",
    "iaq": "voc",
    "equipment": "vib_mm_s",
    "plant": "runtime_h",
    "contact": "contact",
    "parking": "occupancy",
    "pm25": "pm25",
}


#: uuid -> the value last written by publish_narrow, read by the derived points (BUG-1506).
_NARROW_LAST: Dict[str, float] = {}


def _epoch(when: datetime) -> float:
    """Seconds since the epoch for a NAIVE UTC datetime (time.time()'s clock, for `due`)."""
    return calendar.timegm(when.timetuple()) + when.microsecond / 1e6


def _sink_or_write(conn, sink, table: str, rows: List[tuple], verbose=False) -> int:
    """Rows are (uuid, datetime, value). With a sink they are collected for a batched replay
    (catch-up / outage backfill); without one they are written now, as the live loop always has.
    """
    if not rows:
        return 0
    if sink is not None:
        sink.setdefault(table, []).extend(rows)
        return len(rows)
    with conn.cursor() as cur:
        cur.executemany(
            f"INSERT INTO `{table}` (`uuid`, `datetime`, `value`) "
            f"VALUES (%s, %s, %s) "
            f"ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)",
            rows,
        )
    return len(rows)


#: Points without a range that have been told of, once each.
_NO_BAND_TOLD: set = set()


def publish_narrow(conn, verbose=False, at: Optional[datetime] = None, sink=None) -> int:
    """One fresh (uuid, at, value) row per due narrow point (at = now, UTC, when live).

    ``at``/``sink`` let the catch-up and the outage backfill replay a PAST window through this
    same function, so a replayed row and a live row come from one cadence rule and one value
    model (the lesson of BUG-1139). Live behaviour is unchanged.
    """
    if not NARROW_SENSORS:
        return 0
    # Batched per table. This wrote one INSERT per sensor, which was fine for the 19
    # hand-listed points and is not for the 1,528 the ontology actually registers: at a
    # 30-second interval a row-at-a-time loop spends most of the tick in round-trips and can
    # overrun the interval it is meant to keep. One executemany per table keeps a full pass
    # well inside the window.
    #
    # A failing table is logged and skipped rather than aborting the pass, so one broken
    # modality cannot stop every other sensor from being topped up.
    # Per-point cadence and a SHAPED value, not one global tick of white noise
    # (CAVEAT-233 / CAVEAT-405). A point is written only when its own modality interval has
    # elapsed, so a CO2 sensor reports every minute and an energy meter every fifteen -- what
    # a real building does, and about 80% fewer writes than every point every 30 seconds.
    now_dt = at or datetime.utcnow()
    now_s = _epoch(at) if at else time.time()
    by_table = {}
    derived = []
    for s in NARROW_SENSORS:
        if s.get("derive"):
            derived.append(s)
            continue
        if not _signal.due(s["uuid"], s["value_col"], now_s):
            continue
        # THE POINT'S OWN BAND WINS over the column default. A narrow table holds one column
        # for a whole family — every gas in this building writes to `iaq_data.voc` — so the
        # column default gave carbon monoxide the range for TVOC and published it at ~204
        # ppm. The building declares CO's ordinary range as 0-5; 200 ppm is the shape of
        # reading somebody evacuates over. The band comes from the ontology's own
        # typicalMin/typicalMax, carried per point in the publish map.
        if s.get("lo") is not None and s.get("hi") is not None:
            lo, hi, dec = float(s["lo"]), float(s["hi"]), int(s.get("dec", 2))
        elif s["value_col"] in _NARROW_RANGES:
            lo, hi, dec = _NARROW_RANGES[s["value_col"]]
        else:
            # Nobody has said what this measures. It was given 0-100, and a power factor of
            # 45.5 and a mains voltage of 31.6 V were written. No reading is better.
            if s["uuid"] not in _NO_BAND_TOLD:
                _NO_BAND_TOLD.add(s["uuid"])
                print(
                    f"[py-dummy] not generated: '{s.get('label') or s['uuid']}' has no lo/hi in "
                    "the publish map, and its column has no range of its own",
                    flush=True,
                )
            continue
        value, _raw = _signal.next_value(
            s["uuid"], s["value_col"], lo, hi, dec, now_dt, quantity=s.get("quantity")
        )
        by_table.setdefault(s["table"], []).append((s["uuid"], now_dt, value))
        _signal.mark_written(s["uuid"], now_s)
        _NARROW_LAST[s["uuid"]] = float(value)

    # Derived points, from the members' latest values, at their own cadence (BUG-1506).
    for s in derived:
        if not _signal.due(s["uuid"], s["value_col"], now_s):
            continue
        spec = s["derive"] or {}
        members = [_NARROW_LAST[m] for m in (spec.get("of") or []) if m in _NARROW_LAST]
        if not members:
            continue  # nothing to derive from yet; never invent a value
        if spec.get("op") == "sum":
            value = int(round(sum(members)))
        elif spec.get("op") == "present":
            value = 1 if max(members) >= 1 else 0
        else:
            continue
        by_table.setdefault(s["table"], []).append((s["uuid"], now_dt, value))
        _signal.mark_written(s["uuid"], now_s)
        _NARROW_LAST[s["uuid"]] = float(value)

    written = 0
    for table, rows in by_table.items():
        try:
            written += _sink_or_write(conn, sink, table, rows, verbose)
        except Exception as e:
            if verbose:
                print(f"[py-dummy] narrow insert {table} failed: {e}", flush=True)
    return written


# ── Extended narrow tables (bulk) ───────────────────────────────────────────
# Sensors that don't fit database1's column-capped wide table live in companion
# narrow tables (sensor_data_floors04 = 522 real floor 0-4 sensors,
# sensor_data_synth = 106 synthetic). Values are typed per Brick class in the
# manifest (lo/hi/dec), so a temperature reads 18-28, not 0-100.
EXTENDED_SENSORS: List[Dict[str, object]] = []  # [{uuid, table, lo, hi, dec}]


# ── Plant: CORRELATED points, published per EQUIPMENT and not per point ─────
#
# A boiler's entering and leaving water temperatures are ONE physical fact measured twice,
# and their difference is the answer to "what's the delta-T across the heating circuit, and
# is it healthy?". Walking them independently is what collapsed that answer from 11.08 K to
# 0.12 K (BUG-638) — after which plant_data was removed from the ordinary narrow map and
# stopped receiving rows at all, so the live answer decayed to ambient and read 0.04 K.
#
# So each group derives its members from ONE seed: a lead value inside the band its own
# history occupied, and a delta sampled from the delta distribution its own history held.
# The bands live in <building>_plant_publish_map.json, measured from the healthy period,
# never from the decayed tail.
PLANT_GROUPS: List[Dict[str, object]] = []
PLANT_TABLE = "plant_data"

#: Flow and filter pressure legitimately collapse when the fan stops; AIR TEMPERATURES DO
#: NOT — a sensor in a still duct keeps reading the air around it. Roughly half the stored
#: history wrote ~0 °C whenever the fan was off, which is why the supply-air average reads
#: 8 °C against a 20 °C median of its non-zero rows. Published temperatures therefore stay
#: in band whatever the fan is doing.
_FAN_OFF_FRACTION = 0.12


def _plant_map_path() -> str:
    override = os.environ.get("PLANT_MAP", "").strip()
    if override:
        return override
    found = sorted(glob.glob("/app/input/*_plant_publish_map.json"))
    return found[0] if found else "/app/input/plant_publish_map.json"


def load_plant_groups(filepath=None) -> int:
    global PLANT_GROUPS, PLANT_TABLE
    filepath = filepath or _plant_map_path()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            doc = json.load(f)
        PLANT_GROUPS = list(doc.get("groups") or [])
        PLANT_TABLE = str(doc.get("table") or "plant_data")
        print(
            f"[py-dummy] plant map: {len(PLANT_GROUPS)} equipment group(s) from {filepath}",
            flush=True,
        )
    except FileNotFoundError:
        PLANT_GROUPS = []
        print(f"[py-dummy] no plant map at {filepath} — plant publishing disabled", flush=True)
    except Exception as e:
        PLANT_GROUPS = []
        print(f"[py-dummy] plant map unreadable ({e}) — plant publishing disabled", flush=True)
    return len(PLANT_GROUPS)


def _band(entry, fallback_lo=0.0, fallback_hi=1.0):
    lo = entry.get("lo")
    hi = entry.get("hi")
    if lo is None or hi is None or float(hi) <= float(lo):
        return float(fallback_lo), float(fallback_hi)
    return float(lo), float(hi)


def _walk(prev, lo, hi):
    """A small step from the previous value, reflected back inside the band.

    Reflected rather than clamped: clamping parks a series on its own boundary and makes
    every subsequent reading identical, which is a different kind of wrong from noise.
    """
    span = hi - lo
    if prev is None:
        prev = lo + span * random.random()
    step = random.gauss(0.0, span * 0.06)
    nxt = prev + step
    if nxt < lo:
        nxt = lo + (lo - nxt)
    if nxt > hi:
        nxt = hi - (nxt - hi)
    return min(hi, max(lo, nxt))


_PLANT_LAST: Dict[str, float] = {}


def publish_plant(conn, verbose=False, at: Optional[datetime] = None, sink=None) -> int:
    """One coherent sample per equipment group into the plant table (stamped ``at``, UTC)."""
    if not PLANT_GROUPS:
        return 0
    at = at or datetime.utcnow()

    rows: List[Tuple[str, float]] = []
    for group in PLANT_GROUPS:
        roles = group.get("roles") or {}
        delta_spec = group.get("delta") or {}
        lead_role = delta_spec.get("lead")
        follow_role = delta_spec.get("follow")

        fan_on = True
        if "fan_status" in roles:
            fan_on = random.random() > _FAN_OFF_FRACTION
            rows.append((roles["fan_status"]["uuid"], 1.0 if fan_on else 0.0))

        lead_value = None
        if lead_role and lead_role in roles and follow_role in roles:
            lo, hi = _band(roles[lead_role], 0.0, 100.0)
            key = roles[lead_role]["uuid"]
            lead_value = _walk(_PLANT_LAST.get(key), lo, hi)
            _PLANT_LAST[key] = lead_value

            d_lo = float(delta_spec.get("lo", 0.0))
            d_hi = float(delta_spec.get("hi", 0.0))
            if d_hi < d_lo:
                d_lo, d_hi = d_hi, d_lo
            # TRIANGULAR about the historical MEDIAN, not uniform across the range.
            # The boiler delta is near-symmetric so it makes no difference there, but the
            # AHU air-side delta is skewed (p10 -8.8, median -2.9, p90 -1.1) and a uniform
            # draw centres on -4.9 — every value inside the historical band, and the typical
            # value moved by 2 K. Staying in range is not the same as continuing the series.
            d_mid = float(delta_spec.get("mid", (d_lo + d_hi) / 2.0))
            d_mid = min(d_hi, max(d_lo, d_mid))
            delta = random.triangular(d_lo, d_hi, d_mid)
            follow_value = lead_value - delta

            rows.append((roles[lead_role]["uuid"], round(lead_value, 2)))
            rows.append((roles[follow_role]["uuid"], round(follow_value, 2)))

        for role, entry in roles.items():
            if role in ("fan_status", lead_role, follow_role):
                continue
            lo, hi = _band(entry, 0.0, 100.0)
            if role in ("supply_air_flow", "filter_dp") and not fan_on:
                # Genuinely near zero with the fan stopped — unlike the temperatures.
                value = round(random.uniform(0.0, max(0.01, lo * 0.02)), 3)
            elif role == "damper_position" and not fan_on:
                # NEAR shut, not shut. A real outside-air damper has a leakage position,
                # and its band in the map is measured over running hours only (it is
                # `fan_conditioned`), so the stopped state has to be written here rather
                # than drawn from a band that does not describe it.
                value = round(random.uniform(0.0, 5.0), 1)
            else:
                key = entry["uuid"]
                value = round(_walk(_PLANT_LAST.get(key), lo, hi), 2)
                _PLANT_LAST[key] = value
            rows.append((entry["uuid"], value))

    if not rows:
        return 0
    try:
        return _sink_or_write(conn, sink, PLANT_TABLE, [(u, at, v) for u, v in rows], verbose)
    except Exception as e:
        if verbose:
            print(f"[py-dummy] plant insert failed: {e}", flush=True)
        return 0


# ── Waste: a bin FILLS AND IS EMPTIED; it does not random-walk ──────────────
#
# Fill level is a sawtooth. It accumulates while the building is occupied and drops to near
# empty when the bin is collected. A walk would make "which bins need emptying?" meaningless
# and "how often are these collected?" unanswerable — the shape IS the information here.
#
# Weight follows fill through the bin's own capacity, and capacity differs by stream:
# general waste is denser than mixed dry recycling, which is largely air by volume. A single
# constant across both streams would make every recycling weight wrong while each number
# still looked individually plausible — the failure mode that hid BUG-638 for a week.
WASTE_BINS: List[Dict[str, object]] = []
WASTE_FILL_TABLE = "wastefill_data"
WASTE_WEIGHT_TABLE = "wasteweight_data"
WASTE_CAPACITY_KG: Dict[str, float] = {}

#: Chance per tick that a bin is collected once it is worth collecting.
_COLLECTION_CHANCE = 0.04
_COLLECT_ABOVE_PCT = 55.0

_WASTE_STATE: Dict[str, Dict[str, float]] = {}


def _waste_map_path() -> str:
    override = os.environ.get("WASTE_MAP", "").strip()
    if override:
        return override
    found = sorted(glob.glob("/app/input/*_waste_publish_map.json"))
    return found[0] if found else "/app/input/waste_publish_map.json"


def load_waste_bins(filepath=None) -> int:
    global WASTE_BINS, WASTE_FILL_TABLE, WASTE_WEIGHT_TABLE, WASTE_CAPACITY_KG
    filepath = filepath or _waste_map_path()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            doc = json.load(f)
        WASTE_BINS = list(doc.get("bins") or [])
        WASTE_FILL_TABLE = str(doc.get("fill_table") or "wastefill_data")
        WASTE_WEIGHT_TABLE = str(doc.get("weight_table") or "wasteweight_data")
        WASTE_CAPACITY_KG = dict(doc.get("capacity_kg") or {})
        print(f"[py-dummy] waste map: {len(WASTE_BINS)} bin(s) from {filepath}", flush=True)
    except FileNotFoundError:
        WASTE_BINS = []
        print(f"[py-dummy] no waste map at {filepath} — waste publishing disabled", flush=True)
    except Exception as e:
        WASTE_BINS = []
        print(f"[py-dummy] waste map unreadable ({e}) — waste publishing disabled", flush=True)
    return len(WASTE_BINS)


def _occupancy_factor(now_dt) -> float:
    """Rubbish arrives when people do."""
    if _signal.closed_for_days(now_dt):
        return 0.0
    if now_dt.weekday() >= 5:
        return 0.15
    return 1.0 if 7 <= now_dt.hour < 19 else 0.12


def publish_waste(conn, verbose=False, now_dt=None, sink=None) -> int:
    """Advance every bin's fill, derive its weight, and write both (stamped ``now_dt``, UTC)."""
    if not WASTE_BINS:
        return 0
    now_dt = now_dt or datetime.utcnow()
    occupancy = _occupancy_factor(now_dt)

    fill_rows: List[Tuple[str, float]] = []
    weight_rows: List[Tuple[str, float]] = []
    for b in WASTE_BINS:
        roles = b.get("roles") or {}
        if "fill" not in roles or "weight" not in roles:
            continue
        key = str(b.get("bin") or roles["fill"]["uuid"])
        state = _WASTE_STATE.setdefault(
            key,
            {
                "fill": random.uniform(5.0, 45.0),
                "rate": random.uniform(0.9, 1.6),
                "tare": random.uniform(1.5, 3.5),
            },
        )

        state["fill"] += state["rate"] * occupancy * random.uniform(0.55, 1.45)
        if state["fill"] >= _COLLECT_ABOVE_PCT and random.random() < _COLLECTION_CHANCE:
            state["fill"] = random.uniform(1.0, 6.0)  # collected
        state["fill"] = min(100.0, max(0.0, state["fill"]))

        cap = float(WASTE_CAPACITY_KG.get(str(b.get("stream") or ""), 40.0))
        # +/-0.5%, not +/-4%. A load cell is a precise instrument: at 4% the noise on a
        # 30 kg bin (+/-1.2 kg) swamps one tick's worth of rubbish (~0.55 kg), so the
        # measured weight FELL while the bin filled about a third of the time. That would
        # make "how much did we throw away this week" jitter and could show a bin getting
        # lighter as it fills — a defect that every individual reading still looks fine
        # under, which is the shape of failure this project keeps rediscovering.
        weight = state["tare"] + (state["fill"] / 100.0) * cap * random.uniform(0.995, 1.005)

        fill_rows.append((roles["fill"]["uuid"], round(state["fill"], 1)))
        weight_rows.append((roles["weight"]["uuid"], round(weight, 2)))

    written = 0
    try:
        for table, rows in (
            (WASTE_FILL_TABLE, fill_rows),
            (WASTE_WEIGHT_TABLE, weight_rows),
        ):
            written += _sink_or_write(conn, sink, table, [(u, now_dt, v) for u, v in rows], verbose)
    except Exception as e:
        if verbose:
            print(f"[py-dummy] waste insert failed: {e}", flush=True)
        return 0
    return written


# ── Events: the events store's time-based records, kept live (CAVEAT-672) ────
#
# The events store's footfall, bookings, work orders and asset outages were seeded ONCE by
# scripts/backfill_events.py and nothing wrote them afterwards, so from 2026-09-05 "how busy
# was the entrance today?" answered 0 and every work order raised before then was still
# "open" three weeks later. The sensor stores stayed current the whole time, which is why the
# building-wide freshness sweep reported everything live.
#
# THE GENERATOR IS LOADED, NOT COPIED. The shapes live in the orchestrator's
# synthetic_events.py / synthetic_signals.py, and the backfill used exactly those. This image
# is a separate build context and the `orchestrator` package's __init__ imports the entire
# application, so a plain import is not possible here; the two files are loaded BY PATH from
# a read-only mount instead (EVENTS_GENERATOR_DIR, default /app/generators). With the same
# room list those functions reproduce the stored event ids exactly — measured 2026-09-17,
# 100% id overlap on four backfilled days — so a live row continues the backfill rather than
# resembling it.
#
# ANOMALY ROWS ARE NEVER WRITTEN HERE. The orchestrator's scanner owns every `anomaly:*` row;
# a second writer on one series is BUG-666, whichever of the two is right.
#
# IDEMPOTENT. Every event id is a uuid5 of building, kind, subject and start, so a restart,
# an overlapping window or the catch-up script re-deriving the same period cannot write an
# event twice. A row that already exists only has its LIFECYCLE refreshed (status, end_dt):
# a work order raised on Monday is "assigned" by Wednesday, a booking that has started is no
# longer "confirmed", and a status stamped once at generation time and never revisited is
# the same defect as the stale readings, one column over.
EVENTS_SPEC: Dict[str, object] = {}
EVENTS_GEN = None  # the generator module, loaded from the orchestrator's own source
EVENTS_TABLE = "events"

#: The kinds this publisher may write. Nothing outside this set is ever written, whatever a
#: map asks for — in particular no `anomaly*` kind.
EVENT_KINDS = ("access", "booking", "workorder", "asset_outage")
_FOREIGN_KIND_PREFIXES = ("anomaly",)

#: Per-kind evaluation cadence and window. Cadence is no faster than the kind occurs: access
#: is aggregated into the generator's 10-minute buckets and a booking slot is 10 minutes;
#: work orders and outages arrive a few times a day at most. The backward window re-covers
#: a publisher outage of that length on restart (longer gaps are the catch-up script's job),
#: and is wide enough for each kind's lifecycle to finish (a work order can take 12 days).
_EVENT_KIND_DEFAULTS: Dict[str, Dict[str, int]] = {
    "access": {"cadence_s": 600, "lookback_days": 7, "forward_days": 0},
    "booking": {"cadence_s": 600, "lookback_days": 7, "forward_days": 14},
    "workorder": {"cadence_s": 900, "lookback_days": 14, "forward_days": 0},
    "asset_outage": {"cadence_s": 900, "lookback_days": 7, "forward_days": 0},
}

_GENERATOR_FILES = ("synthetic_signals.py", "synthetic_events.py")
_GEN_PACKAGE = "orchestrator.services.deliberation"
_REGISTRY_MODULE = "orchestrator.services.datasource_registry"

#: event_id -> (status, end_dt, start_dt) as last written, so an unchanged event is not
#: re-sent every tick. Empty after a restart, which costs one idempotent pass and no more.
_EVENTS_WRITTEN: Dict[str, Tuple[str, Optional[str], str]] = {}
_EVENTS_LAST_EVAL: Dict[str, float] = {}
_EVENTS_WRITTEN_PRUNE_AT = 50000

_EVENTS_UPSERT = (
    "INSERT INTO `{table}` "
    "(`event_id`, `event_type`, `subject_uuid`, `start_dt`, `end_dt`, `status`, `attrs`) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s) "
    "ON DUPLICATE KEY UPDATE "
    "`status` = IF(`event_type` = VALUES(`event_type`), VALUES(`status`), `status`), "
    "`end_dt` = IF(`event_type` = VALUES(`event_type`), VALUES(`end_dt`), `end_dt`)"
)


def _is_foreign_kind(kind: object) -> bool:
    return str(kind or "").lower().startswith(_FOREIGN_KIND_PREFIXES)


def _events_map_path() -> str:
    override = os.environ.get("EVENTS_MAP", "").strip()
    if override:
        return override
    found = sorted(glob.glob("/app/input/*_events_publish_map.json"))
    return found[0] if found else "/app/input/events_publish_map.json"


def _events_generator_dir() -> str:
    return os.environ.get("EVENTS_GENERATOR_DIR", "").strip() or "/app/generators"


def _subject_uuid_from_spec(building_id: str, source_id: str, local: str) -> str:
    """Stands in for datasource_registry.derive_point_uuid inside this image.

    That module cannot be imported here (it pulls yaml, pydantic and the shared package).
    The namespace is NOT restated in this file: the catch-up script reads it from the
    orchestrator and writes it into the map, and tests/test_events_stay_live.py pins this
    derivation to the orchestrator's own function.
    """
    import uuid as _uuid

    ns = str(EVENTS_SPEC.get("subject_uuid_namespace") or "")
    if not ns:
        raise KeyError("events map carries no subject_uuid_namespace")
    return str(_uuid.uuid5(_uuid.UUID(ns), f"{building_id}:{source_id}:{local}"))


def _load_module_from(name: str, path: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_event_generator(directory: Optional[str] = None):
    """The orchestrator's event generator, loaded by path from `directory`.

    The generator's two imports are satisfied by temporary stand-ins that are removed again
    before this returns, so the process's module table is exactly as it was — which matters
    in a test run where the real `orchestrator` package is already imported.
    """
    import types

    directory = directory or _events_generator_dir()
    paths = {name: os.path.join(directory, name) for name in _GENERATOR_FILES}
    missing = [p for p in paths.values() if not os.path.isfile(p)]
    if missing:
        raise FileNotFoundError(f"generator source not found: {missing}")

    signals_name = f"{_GEN_PACKAGE}.synthetic_signals"
    names = ("orchestrator", "orchestrator.services", _GEN_PACKAGE, _REGISTRY_MODULE, signals_name)
    absent = object()
    saved = {n: sys.modules.get(n, absent) for n in names}
    try:
        for n in names[:3]:
            pkg = types.ModuleType(n)
            pkg.__path__ = []  # type: ignore[attr-defined]
            sys.modules[n] = pkg
        registry = types.ModuleType(_REGISTRY_MODULE)
        registry.derive_point_uuid = _subject_uuid_from_spec  # type: ignore[attr-defined]
        sys.modules[_REGISTRY_MODULE] = registry
        sys.modules[signals_name] = _load_module_from(signals_name, paths["synthetic_signals.py"])
        return _load_module_from("_publisher_synthetic_events", paths["synthetic_events.py"])
    finally:
        for n, mod in saved.items():
            if mod is absent:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = mod


def _disable_events() -> None:
    global EVENTS_SPEC, EVENTS_GEN, EVENTS_TABLE
    EVENTS_SPEC, EVENTS_GEN, EVENTS_TABLE = {}, None, "events"
    _EVENTS_WRITTEN.clear()
    _EVENTS_LAST_EVAL.clear()


def configure_events(spec: Dict[str, object], generator_dir: Optional[str] = None) -> int:
    """Validate a spec, load the generator, and enable publishing. Returns the kind count.

    Never raises: anything missing or malformed disables events publishing and says why,
    because a broken events map must not take the sensor publishing down with it.
    """
    global EVENTS_SPEC, EVENTS_GEN, EVENTS_TABLE
    _disable_events()
    if not isinstance(spec, dict):
        print("[py-dummy] events map is not an object — events publishing disabled", flush=True)
        return 0
    rooms = spec.get("rooms")
    if not spec.get("building_id") or not isinstance(rooms, list) or not rooms:
        print("[py-dummy] events map lacks building_id/rooms — events publishing disabled")
        return 0
    if not spec.get("subject_uuid_namespace"):
        print("[py-dummy] events map lacks subject_uuid_namespace — events publishing disabled")
        return 0

    requested = spec.get("kinds") or {k: {} for k in EVENT_KINDS}
    kinds: Dict[str, Dict[str, int]] = {}
    for name, cfg in dict(requested).items():
        if _is_foreign_kind(name):
            print(f"[py-dummy] events map names '{name}' — owned by the scanner, never written")
            continue
        if name not in EVENT_KINDS:
            print(f"[py-dummy] events map names unknown kind '{name}' — ignored", flush=True)
            continue
        merged = dict(_EVENT_KIND_DEFAULTS[name])
        for key in merged:
            try:
                if isinstance(cfg, dict) and cfg.get(key) is not None:
                    merged[key] = max(0, int(cfg[key]))
            except (TypeError, ValueError):
                pass
        kinds[name] = merged
    if not kinds:
        print("[py-dummy] events map enables no publishable kind — events publishing disabled")
        return 0

    EVENTS_SPEC = dict(spec)
    EVENTS_SPEC["kinds"] = kinds
    try:
        gen = load_event_generator(generator_dir)
    except Exception as e:
        _disable_events()
        print(f"[py-dummy] event generator not loaded ({e}) — events publishing disabled")
        return 0
    EVENTS_GEN = gen
    EVENTS_TABLE = str(spec.get("table") or "events")
    return len(kinds)


def load_events(filepath: Optional[str] = None, generator_dir: Optional[str] = None) -> int:
    """Read the events map and enable publishing; a missing map disables it quietly."""
    filepath = filepath or _events_map_path()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            spec = json.load(f)
    except FileNotFoundError:
        _disable_events()
        print(f"[py-dummy] no events map at {filepath} — events publishing disabled", flush=True)
        return 0
    except Exception as e:
        _disable_events()
        print(f"[py-dummy] events map unreadable ({e}) — events publishing disabled", flush=True)
        return 0
    n = configure_events(spec, generator_dir)
    if n:
        print(
            f"[py-dummy] events: {n} kind(s) {sorted(EVENTS_SPEC['kinds'])} over "
            f"{len(EVENTS_SPEC['rooms'])} room(s) from {filepath}",
            flush=True,
        )
    return n


def _day0(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def event_rows_for_window(
    gen, spec: Dict[str, object], kind: str, first_day: datetime, last_day: datetime, now: datetime
) -> List[tuple]:
    """INSERT rows the generator produces for `kind` on each day in [first_day, last_day].

    Cut at `now` for everything that cannot exist before it happens: an access bucket only
    once it has CLOSED (a half-open bucket would publish arrivals that have not happened
    yet), a work order only once raised. Outages already stop at `now` inside the generator.
    Bookings are the one kind that legitimately lives in the future, as a room calendar does,
    and the generator marks those "confirmed" rather than "done".
    """
    if _is_foreign_kind(kind) or kind not in EVENT_KINDS:
        raise ValueError(f"not a publishable event kind: {kind}")
    building_id = str(spec["building_id"])
    rooms = [str(r) for r in (spec.get("rooms") or [])]
    assets = [tuple(a) for a in (spec.get("assets") or [])]
    out: List[tuple] = []
    day = _day0(first_day)
    while day <= last_day:
        if kind == "access":
            # Nobody comes in through the door of a closed building (CAVEAT-2518).
            events = [
                e
                for e in gen.access_events_for_day(building_id, rooms, day)
                if e["end_dt"] <= now and not _signal.shut(e["start_dt"])
            ]
        elif kind == "booking":
            # A building that is closed for days takes no bookings (CAVEAT-2579).
            events = [
                e
                for e in gen.bookings_for_building_day(building_id, rooms, day, now)
                if not _signal.closed_for_days(e["start_dt"])
            ]
        elif kind == "workorder":
            events = [
                e
                for e in gen.workorders_for_day(building_id, rooms, day, now)
                if e["start_dt"] <= now
            ]
        else:
            events = gen.outages_for_day(building_id, assets, day, now) if assets else []
        out.extend(gen.to_row(e) for e in events if e.get("event_type") == kind)
        day += timedelta(days=1)
    return out


def events_due_rows(now_dt: datetime, now_s: float, force: bool = False) -> List[tuple]:
    """Rows for every enabled kind whose own cadence has elapsed (all of them with force)."""
    if EVENTS_GEN is None or not EVENTS_SPEC:
        return []
    rows: List[tuple] = []
    today = _day0(now_dt)
    for kind, cfg in dict(EVENTS_SPEC.get("kinds") or {}).items():
        if not force and (now_s - _EVENTS_LAST_EVAL.get(kind, float("-inf"))) < cfg["cadence_s"]:
            continue
        _EVENTS_LAST_EVAL[kind] = now_s
        first = today - timedelta(days=cfg["lookback_days"])
        last = today + timedelta(days=cfg["forward_days"])
        rows.extend(event_rows_for_window(EVENTS_GEN, EVENTS_SPEC, kind, first, last, now_dt))
    return rows


def publish_events(conn, verbose=False, now_dt=None, now_s=None, force=False) -> int:
    """Write new events and lifecycle changes; returns how many rows were sent."""
    if EVENTS_GEN is None or not EVENTS_SPEC:
        return 0
    now_dt = now_dt or datetime.utcnow()
    now_s = time.time() if now_s is None else now_s
    try:
        rows = events_due_rows(now_dt, now_s, force=force)
    except Exception as e:
        if verbose:
            print(f"[py-dummy] event generation failed: {e}", flush=True)
        return 0
    changed = [
        r
        for r in rows
        if not _is_foreign_kind(r[1]) and _EVENTS_WRITTEN.get(r[0]) != (r[5], r[4], r[3])
    ]
    if not changed:
        return 0
    try:
        with conn.cursor() as cur:
            sql = _EVENTS_UPSERT.format(table=EVENTS_TABLE)
            for i in range(0, len(changed), 500):
                cur.executemany(sql, changed[i : i + 500])
    except Exception as e:
        if verbose:
            print(f"[py-dummy] events insert failed: {e}", flush=True)
        return 0
    for r in changed:
        _EVENTS_WRITTEN[r[0]] = (r[5], r[4], r[3])
    if len(_EVENTS_WRITTEN) > _EVENTS_WRITTEN_PRUNE_AT:
        widest = max(
            [c["lookback_days"] for c in dict(EVENTS_SPEC.get("kinds") or {}).values()] or [0]
        )
        horizon = (_day0(now_dt) - timedelta(days=widest + 1)).strftime("%Y-%m-%d %H:%M:%S")
        for key in [k for k, v in _EVENTS_WRITTEN.items() if v[2] < horizon]:
            del _EVENTS_WRITTEN[key]
    return len(changed)


def _extended_map_path() -> str:
    """Discovered, not hardcoded — this named bldg1's file, so no other building was fed."""
    override = os.environ.get("EXTENDED_MAP", "").strip()
    if override:
        return override
    found = sorted(glob.glob("/app/input/*_extended_narrow_uuids.json"))
    return found[0] if found else "/app/input/extended_narrow_uuids.json"


def load_extended_sensors(filepath=None):
    global EXTENDED_SENSORS
    filepath = filepath or _extended_map_path()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        EXTENDED_SENSORS = [
            {
                "uuid": e["uuid"],
                "table": e["table"],
                "lo": float(e.get("lo", 0)),
                "hi": float(e.get("hi", 100)),
                "dec": int(e.get("dec", 2)),
            }
            for e in data.values()
        ]
        # A uuid written by BOTH maps on the same tick doubles its apparent sampling rate,
        # and every window a detector or a freshness check reasons about is expressed in
        # samples somewhere. The maps are disjoint by construction today (the generator
        # defers to this file); this makes a hand-edit that overlaps them fail loudly
        # instead of silently halving every detector's effective view (CAVEAT-402).
        already = {s["uuid"] for s in NARROW_SENSORS}
        collisions = [s for s in EXTENDED_SENSORS if s["uuid"] in already]
        if collisions:
            EXTENDED_SENSORS = [s for s in EXTENDED_SENSORS if s["uuid"] not in already]
            print(
                f"[py-dummy] {len(collisions)} sensor(s) appear in BOTH publish maps; the "
                f"narrow map keeps them so they are not written twice per tick"
            )
        print(f"[py-dummy] Loaded {len(EXTENDED_SENSORS)} extended narrow sensors from {filepath}")
    except Exception as e:
        print(f"[py-dummy] Extended sensors not loaded ({filepath}): {e}")


def publish_extended(conn, verbose=False, at: Optional[datetime] = None, sink=None) -> int:
    """One fresh (uuid, at, value) row per due extended sensor (at = now, UTC, when live)."""
    if not EXTENDED_SENSORS:
        return 0
    now_dt = at or datetime.utcnow()
    now_s = _epoch(at) if at else time.time()
    by_table: Dict[str, List[tuple]] = {}
    for s in EXTENDED_SENSORS:
        lo, hi, dec = s["lo"], s["hi"], s["dec"]
        # These carry per-Brick-class ranges but no value_col, so the modality is
        # inferred from the table for cadence and diurnal shape; a table this does
        # not recognise falls back to the generic 300s interval rather than being
        # skipped (CAVEAT-405).
        col = _modality_of(str(s["table"]))
        if not _signal.due(s["uuid"], col, now_s):
            continue
        val, _raw = _signal.next_value(s["uuid"], col, lo, hi, dec, now_dt)
        _signal.mark_written(s["uuid"], now_s)
        by_table.setdefault(str(s["table"]), []).append((s["uuid"], now_dt, val))
    written = 0
    for table, rows in by_table.items():
        try:
            written += _sink_or_write(conn, sink, table, rows, verbose)
        except Exception as e:
            if verbose:
                print(f"[py-dummy] extended insert {table} failed: {e}", flush=True)
    return written


#: Physical ranges for the WIDE table, as (name substring, modality key, lo, hi, decimals).
#:
#: WHY THIS IS A TABLE AND NOT AN IF-CHAIN
#: ---------------------------------------
#: It was an if-chain of nine rules, and it returned None for everything it did not name --
#: falling through to gen_value's TYPE fallback, where `tinyint` becomes rand_int(0, 1).
#: Measured 2026-09-03: 450 of this building's 1,218 wide sensor names (37%) reached that
#: fallback, so twelve whole sensor classes x 34 rooms reported numbers with no physical
#: meaning. A PM2.5 question returned "1" -- grounded in a real column, and nonsense as a
#: reading, which is the failure contract 4 exists to prevent. The catalogues name PM2.5,
#: CO, NO2 and formaldehyde directly.
#:
#: ORDER MATTERS: the first substring that matches wins, so "pm10" must precede "pm1" or
#: every PM10 sensor is typed as PM1. Keep specific keys above general ones.
#:
#: The decimals here are a FALLBACK. The column's own scale wins when the schema knows it,
#: and an integer column forces 0 -- writing 0.25 into a tinyint stores 0, silently, and
#: that is how a plausible range still produces an implausible reading.
_WIDE_RANGES = (
    # (substring, modality key for the diurnal shape, lo, hi, decimals)
    ("temperature", "temp_c", 18.0, 28.0, 2),
    ("humidity", "rh_pct", 30.0, 70.0, 2),
    ("co2", "co2_ppm", 400.0, 1200.0, 2),
    ("tvoc", "voc", 0.0, 500.0, 0),
    ("noise", "noise_db", 30.0, 80.0, 0),
    ("sound", "noise_db", 30.0, 80.0, 0),
    ("illuminance", "lux", 0.0, 1000.0, 0),
    ("light", "lux", 0.0, 1000.0, 0),
    ("occupancy", "occupancy", 0.0, 1.0, 0),
    ("motion", "occupancy", 0.0, 1.0, 0),
    # ── particulates, ug/m3. WHO 2021 24-hour guidelines: PM2.5 15, PM10 45. ──
    ("pm10", "pm10", 10.0, 50.0, 0),
    ("pm2.5", "pm25", 5.0, 35.0, 0),
    ("pm2_5", "pm25", 5.0, 35.0, 0),
    ("pm1", "pm1", 2.0, 15.0, 0),
    # ── gases ──
    # CO: indoor guideline is under 9 ppm over 8 hours, so a healthy room sits near zero.
    ("co_level", "co_ppm", 0.0, 5.0, 0),
    # NO2, ppb. WHO annual guideline 10 ug/m3 is roughly 5 ppb; indoor peaks higher.
    ("no2", "no2_ppb", 5.0, 40.0, 0),
    # Formaldehyde, ppb. WHO 0.1 mg/m3 short-term is roughly 80 ppb.
    ("formaldehyde", "hcho_ppb", 5.0, 50.0, 2),
    # Ambient oxygen is 20.95%; a narrow band, because anything else is an emergency.
    ("oxygen", "o2_pct", 20.60, 20.95, 2),
    ("ethyl_alcohol", "etoh_ppm", 0.0, 20.0, 0),
    # MQ-series metal-oxide sensors report an uncalibrated ppm-equivalent, not a species
    # concentration. A clean-air baseline with drift is the honest shape for them.
    ("mq2", "mq_ppm", 50.0, 300.0, 2),
    ("mq3", "mq_ppm", 50.0, 300.0, 2),
    ("mq5", "mq_ppm", 50.0, 300.0, 2),
    ("mq9", "mq_ppm", 50.0, 300.0, 2),
    # ── exterior and metering ──
    ("wind_speed", "wind_ms", 0.0, 12.0, 2),
    ("electrical_price", "price", 0.1200, 0.4500, 4),
    ("electrical_energy", "kwh", 5.0, 60.0, 3),
)

#: Integer column types. A range with decimals written into one of these is truncated.
_INT_TYPES = ("tinyint", "smallint", "mediumint", "int", "integer", "bigint")


def get_realistic_value(sensor_name, uuid, enum_opts=None, at: Optional[datetime] = None):
    """A value this sensor could physically produce, or None if the name is unrecognised.

    Returns a SHAPED value (mean-reverting toward a diurnal centre, per-sensor phase) rather
    than an independent uniform draw, so consecutive rows in the wide table correlate the
    way the narrow tables now do -- see sensor_signal and CAVEAT-405. Mixing a smooth
    history with a white-noise present is what made every point look anomalous.
    """
    name = sensor_name.lower()
    schema = SCHEMA_MAP.get(uuid, {})
    data_type = schema.get("data_type", "").lower()
    scale = schema.get("scale")

    # Enum first: an enumerated level has no numeric range to shape.
    if "air_quality_level" in name:
        return pick(list(enum_opts)) if enum_opts else None

    # Air quality INDEX (0-500 scale); guarded so it cannot swallow the level sensor above.
    if "air_quality" in name and "level" not in name:
        lo, hi, dec, key = 0.0, 150.0, 0, "aqi"
    else:
        match = next((r for r in _WIDE_RANGES if r[0] in name), None)
        if match is None:
            return None
        _sub, key, lo, hi, dec = match

    if data_type in _INT_TYPES:
        dec = 0
    elif scale is not None:
        try:
            dec = int(scale)
        except Exception:
            pass

    # The row's own time, not the clock: a replayed 03:00 row must carry 03:00's diurnal value.
    value, _raw = _signal.next_value(
        str(uuid),
        key,
        lo,
        hi,
        dec,
        at or datetime.utcnow(),
        quantity=_signal.quantity_of(key, sensor_name),
    )
    return value


# ============================ SETTINGS (edit me) ============================
# All connection settings can be overridden by environment variables,
# making this script work both locally and inside Docker containers.
SETTINGS = {
    # Connection (env vars: MYSQL_HOST, MYSQL_PORT, MYSQL_USER, MYSQL_PASSWORD, MYSQL_DB, MYSQL_TABLE)
    "HOST": os.environ.get("MYSQL_HOST", "localhost"),
    "PORT": int(os.environ.get("MYSQL_PORT", "3307")),
    "USER": os.environ.get("MYSQL_USER", "thingsboard"),
    "PASSWORD": os.environ.get("MYSQL_PASSWORD", "thingsboard"),
    "DB": os.environ.get("MYSQL_DB", "sensordb"),
    "TABLE": os.environ.get("MYSQL_TABLE", "sensor_data"),
    # Timestamp column: leave empty to auto-detect first TIMESTAMP/DATETIME
    "TIMESTAMP_COLUMN": "Datetime",
    # Loop cadence (env var: PUBLISH_INTERVAL)
    "INTERVAL_SECONDS": int(os.environ.get("PUBLISH_INTERVAL", "30")),
    # Plant runs on its OWN, slower cadence. A boiler's water temperature does not move
    # meaningfully in 30 s, and writing it that often buys nothing while adding load to the
    # same MySQL the queries read — which is the documented cause of a probe run doubling in
    # wall-clock. Five minutes is what the building owner asked for and is ample for it.
    "PLANT_INTERVAL_S": int(os.environ.get("PLANT_INTERVAL", "300")),
    # Events are checked on their own timer; each kind then applies its own cadence from the
    # events map, so this is how often the question is ASKED, not how often a kind is written.
    "EVENTS_INTERVAL_S": int(os.environ.get("EVENTS_INTERVAL", "300")),
    # BUG-144: bldg1's wide table is the REAL abacws historian — fabricated rows
    # must never land there. Wide-table publishing is therefore opt-in (dev only);
    # the narrow synthetic-labeled tables are this publisher's actual job.
    "PUBLISH_WIDE": os.environ.get("PUBLISH_WIDE", "false").strip().lower() in ("1", "true", "yes"),
    # On start, replay from each table's newest row to now before publishing live (catch_up).
    "CATCHUP": os.environ.get("PUBLISHER_CATCHUP", "true"),
    # Batching: when >1 uses executemany per tick
    "BATCH_SIZE": 1,  # set to e.g. 50 for batch mode
    # Limits: set to 0 to run forever (recommended)
    "MAX_ROWS": 0,  # 0 = no limit, otherwise stop after N inserted rows
    # Logging
    "VERBOSE": True,
    # Backoff on errors
    "BACKOFF_INITIAL_S": 1.0,  # initial backoff
    "BACKOFF_FACTOR": 2.0,  # multiplier per failure
    "BACKOFF_MAX_S": 30.0,  # cap
}
# ===========================================================================

# Shutdown flag (set by signal handlers)
_SHOULD_STOP = False


def _signal_handler(sig, frame):
    global _SHOULD_STOP
    _SHOULD_STOP = True
    # Second signal forces immediate exit
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    print("[py-dummy] Stop requested; finishing current tick and shutting down ...", flush=True)


def register_signal_handlers():
    # Handle Ctrl+C and SIGTERM for graceful shutdown
    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)


def pick(seq):
    return random.choice(seq)


def rand_int(a: int, b: int) -> int:
    return random.randint(a, b)


def rand_float(a: float, b: float, decimals: int = 2) -> float:
    v = random.random() * (b - a) + a
    return round(v, decimals)


def parse_enum_options(column_type: str) -> Optional[List[str]]:
    m = re.match(r"^enum\((.*)\)$", column_type.strip(), re.IGNORECASE)
    if not m:
        return None
    inner = m.group(1)
    opts = []
    cur = ""
    in_quote = False
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch == "'":
            in_quote = not in_quote
        elif ch == "," and not in_quote:
            opts.append(cur)
            cur = ""
            i += 1
            continue
        cur += ch
        i += 1
    if cur:
        opts.append(cur)
    cleaned = [s.strip().strip("'").replace("\\'", "'") for s in opts]
    return cleaned


def connect_mysql(cfg) -> pymysql.connections.Connection:
    return pymysql.connect(
        host=cfg["host"],
        port=cfg["port"],
        user=cfg["user"],
        password=cfg["password"],
        database=cfg["db"],
        autocommit=True,
        cursorclass=pymysql.cursors.DictCursor,
        # Stamp rows in the SAME clock every reader uses (BUG-403).
        #
        # mysql_adapter pins its own sessions to UTC and its comment states that "the
        # dummy-data generator writes UTC". It did not. Narrow rows are written with SQL
        # NOW() on a session that inherited the server's SYSTEM zone — BST, UTC+1 — into
        # DATETIME columns, which store what they are given without conversion. So every
        # narrow row was stamped ONE HOUR AHEAD of the clock every consumer reads with.
        #
        # The wide table hid it: its timestamp column is TIMESTAMP, which MySQL converts on
        # write and on read, so the same NOW() landed correctly there. One table type was
        # right and eighteen were wrong, which is why this survived so long.
        #
        # What it cost: any window bounded by NOW() dropped the newest hour of narrow data,
        # so the anomaly sweep saw a truncated series and a freshly injected fault was
        # outside its own window; and the freshness gate, ENFORCING since 2026-09-02, read
        # a future timestamp as current and would keep calling a dead point fresh for a
        # full hour.
        init_command="SET time_zone='+00:00'",
    )


# ── Columns a LIVE FEED owns (BUG-888) ──────────────────────────────────────
#
# A rest_poll feed declared in the building's feeds.yaml writes REAL measurements into the
# wide table, through the same adapter registry every other write uses. This publisher reads
# the wide table's columns from information_schema and invents a value for EVERY one of them,
# so it was overwriting those real readings every PUBLISH_INTERVAL seconds.
#
# Measured on bldg1, 2026-09-29: the three Open-Meteo feeds poll Cardiff every 300 s and wrote
# 21.90 degC / 71.00 % / 19.40 km/h at 15:26:15 UTC -- matching the live API to a tenth. The
# publisher then wrote 24.06 / 56.80 / 7.08 at 15:26:41, and again at :27:11, :27:41 and
# :28:11. Ten samples in eleven were fabricated, so "what is the outdoor temperature right
# now?" answered from a number nobody measured while the measured one sat four rows down.
#
# A generated top-up for a sensor with no live source is this service's job (BUG-144). A
# generated value on top of a source that IS live is not a top-up, it is a fabrication, and
# design contract 4 forbids it. So: whatever a feed feeds, the publisher leaves alone.
#
# Nothing here names a building. The feed ids come from the building's own feeds.yaml and the
# UUIDs are derived exactly as FeedRegistry._derive_uuid derives them.

#: Feed types that write telemetry into a store. A file-based institutional source is read
#: once and owns no live column, and a disabled feed writes nothing at all.
_LIVE_FEED_TYPES = ("rest_poll",)


def _feeds_yaml_path() -> Optional[str]:
    """The active building's feeds.yaml, flat layout first then nested — or None."""
    override = os.environ.get("FEEDS_YAML", "").strip()
    if override:
        return override if os.path.exists(override) else None
    for candidate in ("/app/input/feeds.yaml", *sorted(glob.glob("/app/input/*/feeds.yaml"))):
        if os.path.exists(candidate):
            return candidate
    return None


def _feed_building_id(feeds_path: str) -> str:
    """The building whose feeds these are: BUILDING_ID, else the nested directory name.

    The derived UUID is md5("<building_id>:<feed_id>"), so getting the id wrong derives a
    UUID that matches no column and the exclusion silently does nothing. That is why a wrong
    id is reported rather than assumed away.
    """
    env_id = os.environ.get("BUILDING_ID", "").strip()
    if env_id:
        return env_id
    parent = os.path.basename(os.path.dirname(feeds_path))
    return "" if parent in ("input", "", "/") else parent


def _derive_feed_uuid(building_id: str, feed_id: str) -> str:
    """Mirror of orchestrator FeedRegistry._derive_uuid — the two MUST agree."""
    digest = hashlib.md5(  # noqa: S324 - non-security: deterministic point id
        f"{building_id}:{feed_id}".encode()
    ).hexdigest()
    return f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-{digest[16:20]}-{digest[20:]}"


def feed_owned_uuids(feeds_path: Optional[str] = None, building_id: Optional[str] = None) -> set:
    """UUIDs written by an enabled live feed — columns this publisher must not touch.

    Returns an empty set and says WHY when it cannot read the file: an empty set restores the
    old, wrong behaviour, so it must never pass silently.
    """
    path = feeds_path if feeds_path is not None else _feeds_yaml_path()
    if not path:
        print(
            "[py-dummy] no feeds.yaml found — assuming no live feed owns a wide column. "
            "If this building HAS live feeds, their readings will be overwritten (BUG-888).",
            flush=True,
        )
        return set()
    try:
        import yaml  # noqa: PLC0415 - optional at import time, required only here
    except ImportError:
        print(
            "[py-dummy] PyYAML missing — CANNOT read feeds.yaml, so live-feed columns are "
            "NOT protected and their real readings will be overwritten (BUG-888). "
            "Add pyyaml to this image.",
            file=sys.stderr,
            flush=True,
        )
        return set()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except Exception as exc:
        print(
            f"[py-dummy] could not parse {path}: {exc} — live-feed columns NOT protected",
            flush=True,
        )
        return set()

    bid = building_id if building_id is not None else _feed_building_id(path)
    owned = set()
    for entry in data.get("feeds") or []:
        if not isinstance(entry, dict):
            continue
        # `enabled: no` is False in YAML and `enabled:` absent defaults to on, the same way
        # FeedSpec reads it.
        if entry.get("enabled", True) is False:
            continue
        if str(entry.get("type", "")).strip() not in _LIVE_FEED_TYPES:
            continue
        feed_id = str(entry.get("id", "")).strip()
        if not feed_id:
            continue
        declared = str(entry.get("uuid", "") or "").strip()
        owned.add(declared or _derive_feed_uuid(bid, feed_id))
    return owned


def load_columns(conn, cfg) -> Tuple[str, List[Dict[str, object]]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT column_name AS cname,
                   data_type   AS dtype,
                   column_type AS ctype,
                   is_nullable AS isnull,
                   numeric_precision AS nprec,
                   numeric_scale     AS nscale
            FROM information_schema.columns
            WHERE table_schema=%s AND table_name=%s
            ORDER BY ordinal_position
            """,
            (cfg["db"], cfg["table"]),
        )
        rows = cur.fetchall()
        if not rows:
            raise RuntimeError(f"Table {cfg['db']}.{cfg['table']} not found or has no columns")
    ts_col = (cfg.get("ts_col_override") or "").strip()
    if not ts_col:
        ts = next((r for r in rows if str(r["dtype"]).lower() == "timestamp"), None)
        if not ts:
            ts = next((r for r in rows if str(r["dtype"]).lower() == "datetime"), None)
        if not ts:
            ts = next((r for r in rows if "time" in str(r["dtype"]).lower()), None)
        if not ts:
            raise RuntimeError(
                "No timestamp/datetime column detected; set TIMESTAMP_COLUMN in SETTINGS"
            )
        ts_col = ts["cname"]
    value_cols = [r for r in rows if r["cname"] != ts_col]

    # A live feed's column is not this publisher's to invent (BUG-888).
    owned = feed_owned_uuids()
    if owned:
        kept = [r for r in value_cols if str(r["cname"]) not in owned]
        # COUNT WHAT IT ACTUALLY EXCLUDED, not what it was asked to. A feed whose column does
        # not exist in this table excludes nothing, and a silent zero here is the difference
        # between "protected" and "looked like it was protected" (lesson #126).
        removed = len(value_cols) - len(kept)
        print(
            f"[py-dummy] live-feed columns held back from the wide table: {removed} "
            f"of {len(owned)} feed uuid(s) declared in feeds.yaml",
            flush=True,
        )
        if removed == 0:
            print(
                "[py-dummy] WARNING: feeds.yaml declares live feeds but NONE of their uuids "
                f"is a column of `{cfg['table']}` — check BUILDING_ID and the derived uuids",
                flush=True,
            )
        value_cols = kept
    return ts_col, value_cols


def gen_value(col: Dict[str, object], at: Optional[datetime] = None):
    """Generate value using both sensor semantics and schema constraints."""
    uuid = col["cname"]
    sensor_name = SENSOR_MAP.get(uuid)
    dt = str(col["dtype"]).lower()
    ctype = str(col["ctype"]).lower()

    # Try realistic value generation if sensor is known
    if sensor_name:
        enum_opts = parse_enum_options(ctype) if dt == "enum" else None
        val = get_realistic_value(sensor_name, uuid, enum_opts, at=at)
        if val is not None:
            return val

    # Fallback to generic generation based on data type
    if dt == "enum":
        opts = parse_enum_options(ctype) or []
        return pick(opts) if opts else None
    if dt == "tinyint":
        return rand_int(0, 1)
    if dt == "smallint":
        return rand_int(0, 2000)
    if dt in ("mediumint", "int", "integer"):
        return rand_int(0, 100000)
    if dt == "bigint":
        return rand_int(0, 10000000)
    if dt in ("decimal", "numeric"):
        try:
            scale = int(col.get("nscale") or 2)
            prec = int(col.get("nprec") or 10)
        except Exception:
            scale, prec = 2, 10
        max_val = (10 ** max(1, prec - scale)) - 1
        return rand_float(0, max(1, min(max_val, 10000)), min(6, scale or 2))
    if dt in ("float", "double", "real"):
        return rand_float(0, 1000, 3)
    if dt == "bit":
        return rand_int(0, 1)
    if dt in ("varchar", "char", "text", "tinytext", "mediumtext", "longtext"):
        return f"val_{rand_int(0, 99999)}"
    if dt in ("date", "datetime", "timestamp"):
        return None  # handled by NOW()
    isnull = str(col.get("isnull", "")).upper() == "YES"
    return None if isnull else f"val_{rand_int(0, 9999)}"


def build_insert_sql(cfg, ts_col: str, cols: List[Dict[str, object]], ignore: bool = False):
    """The wide INSERT, its timestamp a PARAMETER (first value) rather than SQL NOW().

    The session is pinned to +00:00, so a UTC datetime passed here lands exactly where NOW()
    did; making it a parameter is what lets the catch-up and the outage backfill write a past
    row through this same statement. ``ignore`` (backfill) skips a timestamp already present.
    """
    col_names = [ts_col] + [c["cname"] for c in cols]
    placeholders = ["%s" for _ in col_names]
    sql = (
        f"INSERT {'IGNORE ' if ignore else ''}INTO `{cfg['db']}`.`{cfg['table']}` ("
        + ", ".join([f"`{n}`" for n in col_names])
        + ") VALUES ("
        + ", ".join(placeholders)
        + ")"
    )
    return sql


def make_row_values(cols: List[Dict[str, object]], at: Optional[datetime] = None):
    """[timestamp, value per column] for one wide row (timestamp = now, UTC, when live)."""
    at = at or datetime.utcnow()
    return [at] + [gen_value(c, at=at) for c in cols]


def insert_single(conn, sql: str, vals: List[object], verbose=False):
    global LAST_SENT_DATA
    with conn.cursor() as cur:
        cur.execute(sql, vals)
    # Store last sent data for debug logging
    LAST_SENT_DATA = {"sql": sql, "values": vals, "timestamp": time.time()}
    if verbose:
        print("[py-dummy] Inserted 1 row", flush=True)


def insert_batch(conn, sql: str, rows: List[List[object]], verbose=False):
    global LAST_SENT_DATA
    # Temporarily disable autocommit for batch, then commit once
    prev_autocommit = conn.get_autocommit()
    try:
        conn.autocommit(False)
        with conn.cursor() as cur:
            cur.executemany(sql, rows)
        conn.commit()
    finally:
        conn.autocommit(prev_autocommit)
    # Store last sent data for debug logging (just the first row)
    if rows:
        LAST_SENT_DATA = {"sql": sql, "values": rows[0], "timestamp": time.time()}
    if verbose:
        print(f"[py-dummy] Inserted batch of {len(rows)} rows", flush=True)


def print_debug_sample(cols: List[Dict[str, object]]):
    """Print a sample of the last sent data with sensor names for debugging."""
    global LAST_DEBUG_TIME
    current_time = time.time()

    # Print every 5 minutes (300 seconds)
    if current_time - LAST_DEBUG_TIME < 300:
        return

    LAST_DEBUG_TIME = current_time

    if not LAST_SENT_DATA:
        return

    print("\n" + "=" * 80, flush=True)
    print("[DEBUG] Sample of last sent data:", flush=True)
    print("=" * 80, flush=True)

    vals = list(LAST_SENT_DATA.get("values", []))[1:]  # the first value is the row's timestamp
    timestamp = LAST_SENT_DATA.get("timestamp", 0)
    print(f"Timestamp: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(timestamp))}", flush=True)
    print(f"Total columns: {len(vals)}", flush=True)
    print("\nSample values (first 20):", flush=True)

    for i, (col, val) in enumerate(zip(cols[:20], vals[:20])):
        uuid = col.get("cname", "unknown")
        sensor_name = SENSOR_MAP.get(uuid, "unknown sensor")
        data_type = str(col.get("dtype", "unknown"))
        print(f"  [{i+1:2}] {sensor_name[:45]:45} = {val!r:15} ({data_type})", flush=True)

    if len(vals) > 20:
        print(f"  ... and {len(vals) - 20} more columns", flush=True)

    print("=" * 80 + "\n", flush=True)


# ── Catch-up and outage backfill: the SAME streams, replayed over a past window ─────────────
#
# Generated history followed this machine's uptime. Measured 2026-10-10 over the previous 30
# days: every generated table had the same ~24 outages, about 176 hours in all, the newest
# running from 8 Oct 11:50 to 10 Oct 01:31 UTC -- so ALL of 9 October was missing and every
# "yesterday" question asked on the 10th found nothing, while a freshness check reported every
# point current (it was, from the moment the publisher came back). Nothing re-covered a gap:
# events had a 7-day lookback, the sensor streams had none.
#
# Two remedies, one mechanism:
#   * on start, the publisher replays from each table's newest row to now (at most
#     CATCHUP_MAX_DAYS), before the live loop, so downtime no longer leaves a hole;
#   * `--backfill-gaps --since <date>` finds past outage windows table by table and replays them.
# Both drive the live publish_* functions with an explicit timestamp, so a replayed row and a
# live row come from one cadence rule and one value model (BUG-1139). Both only write INSIDE a
# table's own gap: a replay never adds rows where a table already has them, and it never moves
# a table's existing history.

#: The longest window a start-up catch-up replays.
CATCHUP_MAX_DAYS = float(os.environ.get("CATCHUP_MAX_DAYS", "14") or 14)
#: A silence longer than this is an outage. Longer than the slowest live cadence (energy and
#: plant write every 15 and 5 minutes), so an ordinary interval is never mistaken for a gap.
OUTAGE_MIN_S = int(os.environ.get("OUTAGE_MIN_S", "1800") or 1800)
_BUCKET_S = 300


def gaps_from_buckets(
    buckets: List[int], bucket_s: int, min_gap_s: int
) -> List[Tuple[datetime, datetime]]:
    """Outage windows from sorted occupied time buckets (epoch // bucket_s), as naive UTC.

    A window runs from the END of the last occupied bucket to the START of the next, and only
    when that silence exceeds ``min_gap_s``. Pure, so it is unit-tested without a database.
    """
    out: List[Tuple[datetime, datetime]] = []
    for a, b in zip(buckets, buckets[1:]):
        if (b - a - 1) * bucket_s >= min_gap_s:
            out.append(
                (
                    datetime.utcfromtimestamp((a + 1) * bucket_s),
                    datetime.utcfromtimestamp(b * bucket_s),
                )
            )
    return out


def clip_windows(
    windows: List[Tuple[datetime, datetime]], lo: datetime, hi: datetime
) -> List[Tuple[datetime, datetime]]:
    """Windows cut to [lo, hi); empty ones dropped."""
    out = []
    for s, e in windows:
        s, e = max(s, lo), min(e, hi)
        if e > s:
            out.append((s, e))
    return out


def merge_windows(windows: List[Tuple[datetime, datetime]]) -> List[Tuple[datetime, datetime]]:
    """The union of possibly overlapping windows, sorted."""
    merged: List[List[datetime]] = []
    for s, e in sorted(windows):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def _inside(when: datetime, windows: List[Tuple[datetime, datetime]]) -> bool:
    return any(s <= when < e for s, e in windows)


def table_gaps(
    conn, table: str, ts_col: str, since: datetime, until: datetime
) -> List[Tuple[datetime, datetime]]:
    """Outage windows of one table inside [since, until), read from its occupied 5-min buckets.

    Read from a day before ``since`` so a gap that STARTED before it is still seen (and then
    clipped); a trailing silence up to ``until`` counts as a gap as well.
    """
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT DISTINCT FLOOR(UNIX_TIMESTAMP(`{ts_col}`) / {_BUCKET_S}) AS b FROM `{table}` "
            f"WHERE `{ts_col}` >= %s AND `{ts_col}` < %s ORDER BY b",
            (since - timedelta(days=1), until),
        )
        buckets = [int(r["b"] if isinstance(r, dict) else r[0]) for r in cur.fetchall()]
    if not buckets:
        return []  # a table with no rows at all is not ours to invent a history for
    end_bucket = int(_epoch(until) // _BUCKET_S)
    windows = gaps_from_buckets(buckets + [end_bucket + 1], _BUCKET_S, OUTAGE_MIN_S)
    return clip_windows(windows, since, until)


def _stream_tables(wide: Optional[Dict[str, object]]) -> Dict[str, str]:
    """{table: timestamp column} for every table a live stream writes."""
    tables: Dict[str, str] = {}
    for s in NARROW_SENSORS:
        tables[str(s["table"])] = "datetime"
    for s in EXTENDED_SENSORS:
        tables[str(s["table"])] = "datetime"
    if PLANT_GROUPS:
        tables[PLANT_TABLE] = "datetime"
    if WASTE_BINS:
        tables[WASTE_FILL_TABLE] = "datetime"
        tables[WASTE_WEIGHT_TABLE] = "datetime"
    if wide:
        tables[str(wide["table"])] = str(wide["ts_col"])
    return tables


def replay(
    conn,
    windows_by_table: Dict[str, List[Tuple[datetime, datetime]]],
    wide: Optional[Dict[str, object]] = None,
    interval_s: int = 30,
    plant_interval_s: int = 300,
    dry_run: bool = False,
    verbose: bool = False,
) -> Dict[str, int]:
    """Run every live stream over the union of the windows; keep each table's rows inside ITS gaps."""
    union = merge_windows([w for ws in windows_by_table.values() for w in ws])
    counts: Dict[str, int] = {}
    sink: Dict[str, List[tuple]] = {}
    wide_rows: List[list] = []
    wide_table = str(wide["table"]) if wide else ""

    def flush() -> None:
        with conn.cursor() as cur:
            for table, rows in sink.items():
                keep = [r for r in rows if _inside(r[1], windows_by_table.get(table, []))]
                if keep and not dry_run:
                    for i in range(0, len(keep), 5000):
                        cur.executemany(
                            f"INSERT IGNORE INTO `{table}` (`uuid`, `datetime`, `value`) "
                            f"VALUES (%s, %s, %s)",
                            keep[i : i + 5000],
                        )
                counts[table] = counts.get(table, 0) + len(keep)
            if wide and wide_rows:
                keep = [r for r in wide_rows if _inside(r[0], windows_by_table.get(wide_table, []))]
                if keep and not dry_run:
                    for i in range(0, len(keep), 200):
                        cur.executemany(str(wide["sql_ignore"]), keep[i : i + 200])
                counts[wide_table] = counts.get(wide_table, 0) + len(keep)
        sink.clear()
        wide_rows.clear()

    for start, end in union:
        if verbose:
            print(
                f"[py-dummy] replaying {start:%Y-%m-%d %H:%M} .. {end:%Y-%m-%d %H:%M} UTC",
                flush=True,
            )
        t, last_plant, ticks = start, None, 0
        while t < end:
            if wide and _inside(t, windows_by_table.get(wide_table, [])):
                wide_rows.append(make_row_values(wide["cols"], at=t))
            publish_narrow(conn, False, at=t, sink=sink)
            publish_extended(conn, False, at=t, sink=sink)
            if last_plant is None or (t - last_plant).total_seconds() >= plant_interval_s:
                publish_plant(conn, False, at=t, sink=sink)
                publish_waste(conn, False, now_dt=t, sink=sink)
                last_plant = t
            ticks += 1
            if ticks % 240 == 0:
                flush()
            t += timedelta(seconds=max(1, interval_s))
        flush()
    return counts


def catch_up(
    conn, wide, interval_s: int, plant_interval_s: int, verbose: bool = False
) -> Dict[str, int]:
    """Replay from each table's newest row to now (bounded), so downtime leaves no hole."""
    now = datetime.utcnow()
    floor = now - timedelta(days=CATCHUP_MAX_DAYS)
    windows: Dict[str, List[Tuple[datetime, datetime]]] = {}
    with conn.cursor() as cur:
        for table, ts_col in _stream_tables(wide).items():
            cur.execute(f"SELECT MAX(`{ts_col}`) AS t FROM `{table}`")
            row = cur.fetchone() or {}
            newest = row.get("t") if isinstance(row, dict) else row[0]
            if newest is None:
                continue  # never written: not a gap, and not ours to invent a history for
            start = max(newest + timedelta(seconds=interval_s), floor)
            if (now - start).total_seconds() >= OUTAGE_MIN_S:
                windows[table] = [(start, now)]
    if not windows:
        return {}
    print(
        f"[py-dummy] catch-up: {len(windows)} table(s) behind; replaying up to "
        f"{max((now - ws[0][0]).total_seconds() for ws in windows.values()) / 3600:.1f} h",
        flush=True,
    )
    counts = replay(conn, windows, wide, interval_s, plant_interval_s, verbose=verbose)
    print(
        f"[py-dummy] catch-up wrote {sum(counts.values())} row(s) across {len(counts)} table(s)",
        flush=True,
    )
    return counts


def backfill_gaps(
    conn,
    wide,
    since: datetime,
    until: datetime,
    interval_s: int,
    plant_interval_s: int,
    dry_run: bool = False,
    verbose: bool = True,
) -> Dict[str, int]:
    """Find every table's outage windows in [since, until) and replay them."""
    windows: Dict[str, List[Tuple[datetime, datetime]]] = {}
    for table, ts_col in _stream_tables(wide).items():
        ws = table_gaps(conn, table, ts_col, since, until)
        if ws:
            windows[table] = ws
            hours = sum((e - s).total_seconds() for s, e in ws) / 3600
            print(f"[py-dummy] {table:24s} {len(ws):3d} gap(s), {hours:7.1f} h", flush=True)
    if not windows:
        print("[py-dummy] no outage windows found", flush=True)
        return {}
    counts = replay(
        conn, windows, wide, interval_s, plant_interval_s, dry_run=dry_run, verbose=verbose
    )
    verb = "would write" if dry_run else "wrote"
    print(f"[py-dummy] backfill {verb} {sum(counts.values())} row(s):", flush=True)
    for table, n in sorted(counts.items()):
        print(f"    {table:24s} {n:9d}", flush=True)
    return counts


def _wide_spec(conn, cfg) -> Optional[Dict[str, object]]:
    """The wide stream's columns and statements, or None when wide publishing is off."""
    if not bool(SETTINGS.get("PUBLISH_WIDE", False)):
        return None
    ts_col, cols = load_columns(conn, cfg)
    cols = [c for c in cols if c and c.get("cname") is not None]
    return {
        "table": cfg["table"],
        "ts_col": ts_col,
        "cols": cols,
        "sql": build_insert_sql(cfg, ts_col, cols),
        "sql_ignore": build_insert_sql(cfg, ts_col, cols, ignore=True),
    }


def _cfg() -> Dict[str, object]:
    return {
        "host": SETTINGS["HOST"],
        "port": int(SETTINGS["PORT"]),
        "user": SETTINGS["USER"],
        "password": SETTINGS["PASSWORD"],
        "db": SETTINGS["DB"],
        "table": SETTINGS["TABLE"],
        "ts_col_override": SETTINGS.get("TIMESTAMP_COLUMN") or "",
    }


def _load_all_maps() -> None:
    load_sensor_map()
    load_schema_map()
    load_narrow_sensors()
    load_extended_sensors()
    load_plant_groups()
    load_waste_bins()
    load_events()
    load_calendar()


def backfill_main(argv: List[str]) -> int:
    """`python mysql_dummy_publisher.py --backfill-gaps --since 2026-09-21 [--until ...] [--dry-run]`."""
    import argparse

    ap = argparse.ArgumentParser(description="Replay past outage windows through the live streams")
    ap.add_argument("--backfill-gaps", action="store_true")
    ap.add_argument("--since", required=True, help="UTC date/time; nothing before it is touched")
    ap.add_argument("--until", default="", help="UTC; default: 10 minutes ago")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    since = datetime.fromisoformat(args.since)
    until = (
        datetime.fromisoformat(args.until)
        if args.until
        else datetime.utcnow() - timedelta(minutes=10)
    )
    cfg = _cfg()
    conn = connect_mysql(cfg)
    try:
        _load_all_maps()
        wide = _wide_spec(conn, cfg)
        backfill_gaps(
            conn,
            wide,
            since,
            until,
            int(SETTINGS.get("INTERVAL_SECONDS", 30)),
            int(SETTINGS.get("PLANT_INTERVAL_S", 300)),
            dry_run=args.dry_run,
        )
    finally:
        conn.close()
    return 0


def main() -> int:
    cfg = {
        "host": SETTINGS["HOST"],
        "port": int(SETTINGS["PORT"]),
        "user": SETTINGS["USER"],
        "password": SETTINGS["PASSWORD"],
        "db": SETTINGS["DB"],
        "table": SETTINGS["TABLE"],
        "ts_col_override": SETTINGS.get("TIMESTAMP_COLUMN") or "",
    }
    interval = max(0, int(SETTINGS.get("INTERVAL_SECONDS", 10)))
    verbose = bool(SETTINGS.get("VERBOSE", False))
    batch_size = max(1, int(SETTINGS.get("BATCH_SIZE", 1)))
    max_rows = int(SETTINGS.get("MAX_ROWS", 0))
    backoff = float(SETTINGS.get("BACKOFF_INITIAL_S", 1.0))
    backoff_factor = float(SETTINGS.get("BACKOFF_FACTOR", 2.0))
    backoff_cap = float(SETTINGS.get("BACKOFF_MAX_S", 30.0))

    register_signal_handlers()

    if verbose:
        print(
            f"[py-dummy] Connecting to MySQL {cfg['host']}:{cfg['port']} db={cfg['db']}", flush=True
        )

    conn = connect_mysql(cfg)

    # Load sensor and schema maps
    _load_all_maps()

    try:
        publish_wide = bool(SETTINGS.get("PUBLISH_WIDE", False))
        ts_col, cols, sql = None, [], None
        wide = _wide_spec(conn, cfg) if publish_wide else None
        if publish_wide:
            ts_col, cols, sql = wide["ts_col"], wide["cols"], wide["sql"]

            if verbose:
                mode = "batch" if batch_size > 1 else "single"
                limit = "infinite" if max_rows == 0 else str(max_rows)
                print(
                    f"[py-dummy] Target: {cfg['db']}.{cfg['table']}, ts: {ts_col}, value cols: {len(cols)}",
                    flush=True,
                )
                print(
                    f"[py-dummy] Mode={mode}, batch_size={batch_size}, interval={interval}s, max_rows={limit}",
                    flush=True,
                )
        elif verbose:
            print(
                f"[py-dummy] Wide-table publishing DISABLED (PUBLISH_WIDE=false, BUG-144) — "
                f"`{cfg['db']}`.`{cfg['table']}` will not be written; narrow tables only",
                flush=True,
            )

        total = 0
        plant_interval = max(0, int(SETTINGS.get("PLANT_INTERVAL_S", 300)))
        # CATCH UP FIRST: replay from each table's newest row to now, so the time this
        # publisher was down is not a hole in every generated series (see catch_up).
        if str(SETTINGS.get("CATCHUP", "true")).strip().lower() not in ("0", "false", "no"):
            # Up to three passes: a long replay leaves its OWN duration behind, and the next
            # pass covers it once that exceeds the outage threshold.
            for _pass in range(3):
                try:
                    if not catch_up(conn, wide, max(1, interval), plant_interval, verbose=verbose):
                        break
                except Exception as e:  # a failed catch-up must never stop live publishing
                    print(
                        f"[py-dummy] catch-up failed (live publishing continues): {e}", flush=True
                    )
                    break
        # Publish plant on the FIRST tick rather than one interval in: the series has been
        # stale since publishing stopped, and making a restart wait five minutes to prove
        # itself is five minutes of not knowing whether it works.
        _last_plant_at = 0.0
        events_interval = max(0, int(SETTINGS.get("EVENTS_INTERVAL_S", 300)))
        _last_events_at = 0.0
        while True:
            if _SHOULD_STOP:
                break

            # Start of this tick, so the sleep below can subtract the work from the interval.
            _tick_started = time.time()
            load_calendar()
            try:
                if publish_wide:
                    if batch_size == 1:
                        vals = make_row_values(cols)
                        insert_single(conn, sql, vals, verbose=verbose)
                        total += 1
                    else:
                        rows = [make_row_values(cols) for _ in range(batch_size)]
                        insert_batch(conn, sql, rows, verbose=verbose)
                        total += len(rows)

                # Live-publish the narrow per-modality tables (the publisher's real job).
                publish_narrow(conn, verbose=verbose)
                # Live-publish the extended narrow tables (floors 0-4 + additional sensors).
                publish_extended(conn, verbose=verbose)

                # Plant, on its own slower cadence and as coherent equipment groups.
                if (_tick_started - _last_plant_at) >= plant_interval:
                    _n_plant = publish_plant(conn, verbose=verbose)
                    # Waste shares the slow cadence: a bin's level does not move in 30 s,
                    # and its own sawtooth is what carries the information.
                    _n_waste = publish_waste(conn, verbose=verbose)
                    _last_plant_at = _tick_started
                    if verbose and (_n_plant or _n_waste):
                        print(
                            f"[py-dummy] plant: {_n_plant} point(s), "
                            f"waste: {_n_waste} point(s)",
                            flush=True,
                        )

                # Events on their own timer; publish_events never raises, so a broken events
                # map cannot stop the sensor tables above from being topped up.
                if (_tick_started - _last_events_at) >= events_interval:
                    _n_events = publish_events(conn, verbose=verbose)
                    _last_events_at = _tick_started
                    if verbose and _n_events:
                        print(f"[py-dummy] events: {_n_events} row(s)", flush=True)

                # Print debug sample every 5 minutes
                if publish_wide:
                    print_debug_sample(cols)

                # reset backoff after a successful tick
                backoff = float(SETTINGS.get("BACKOFF_INITIAL_S", 1.0))

                if max_rows and total >= max_rows:
                    break

                # Sleep the REMAINDER of the interval, not the whole of it.
                #
                # PUBLISH_INTERVAL=30 is meant to be the cadence, and this slept 30s AFTER
                # the work. That was invisible while the pass wrote 19 narrow points; once
                # it wrote the 1,528 the ontology actually registers (BUG-390) the pass took
                # ~10s and the observed spacing drifted to ~40s. Measuring the elapsed time
                # and sleeping the difference makes the env var mean what it says, and a
                # pass that overruns simply starts the next one immediately rather than
                # falling further behind every tick.
                if interval > 0:
                    remaining = interval - (time.time() - _tick_started)
                    while remaining > 0 and not _SHOULD_STOP:
                        time.sleep(min(1.0, remaining))
                        remaining = interval - (time.time() - _tick_started)
            except KeyboardInterrupt:
                # Redundant due to signal handler but keeps behavior consistent
                break
            except Exception as e:
                # Log and back off, then retry until stopped
                print(
                    f"[py-dummy] Error during insert: {e}. Backing off {backoff:.1f}s",
                    file=sys.stderr,
                    flush=True,
                )
                slept = 0.0
                while slept < backoff and not _SHOULD_STOP:
                    time.sleep(0.2)
                    slept += 0.2
                backoff = min(backoff * backoff_factor, backoff_cap)
                # On some network failures, reconnect
                try:
                    conn.ping(reconnect=True)
                except Exception:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = connect_mysql(cfg)

        if verbose:
            print(f"[py-dummy] Stopping. Inserted total {total} rows.", flush=True)
        return 0
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    if "--backfill-gaps" in sys.argv[1:]:
        raise SystemExit(backfill_main(sys.argv[1:]))
    raise SystemExit(main())
