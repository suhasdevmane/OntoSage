#!/usr/bin/env python3
"""Give the GENERATED readings of a recorded closure the values of a closed building.

``scripts/empty_while_closed.py`` took the people out of the closures. The CO2, light, noise, energy
and water beside them still followed an ordinary week, and rooms were still booked (CAVEAT-2579).
For the closures in ``<building_id>_calendar.json`` that begin on or after ``--since``, this writes
those readings again with the publisher's own value model (``sensor_signal``), so a stored reading
and the next one come from the same rule, and takes out the generated bookings of those days.

Every reading keeps its time: only values change. What is changed is first written to gzip CSV files
under ``outputs/backups/``. Only the points of the publisher's own map are touched, in the narrow
tables that map names, and only inside a closure. The wide table, which holds real readings, is
never opened.

    python scripts/quiet_while_closed.py --folder bldg1 --env .env1 --since 2026-12-01
    python scripts/quiet_while_closed.py --folder bldg1 --env .env1 --since 2026-12-01 --apply
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import gzip
import io
import json
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

REPO = Path(__file__).resolve().parents[1]
for _p in (str(REPO / "mysql-dummy-publish-dev"), str(REPO / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import empty_while_closed as people  # noqa: E402

#: Rows sent to the database in one statement.
_BATCH = 4000


def followers(folder: Path) -> List[Dict[str, Any]]:
    """The points of the publisher's map whose reading a closure changes, with their ranges."""
    import mysql_dummy_publisher as pub
    import sensor_signal as signal

    with contextlib.redirect_stdout(io.StringIO()):
        pub.load_narrow_sensors(str(next(folder.glob("*_narrow_publish_map.json"))))
    out = []
    for s in pub.NARROW_SENSORS:
        if s["value_col"] == "occupancy" or s.get("derive"):
            continue
        if s["quantity"] not in signal.CLOSED_LEVEL and s["quantity"] != "lux":
            continue
        if s.get("lo") is not None and s.get("hi") is not None:
            lo, hi, dec = float(s["lo"]), float(s["hi"]), int(s.get("dec", 2))
        elif s["value_col"] in pub._NARROW_RANGES:
            lo, hi, dec = pub._NARROW_RANGES[s["value_col"]]
        else:
            continue
        if not people._TABLE_RE.match(s["table"]) and not s["table"].startswith("sensor_data_"):
            raise SystemExit(f"not a generated narrow table: {s['table']}")
        if s["table"] == "sensor_data":
            raise SystemExit("the wide table is never written to")
        out.append({**s, "lo": lo, "hi": hi, "dec": dec})
    return out


def written_again(
    point: Dict[str, Any], before: Any, rows: Sequence[Tuple[datetime, Any]]
) -> List[Tuple[datetime, float]]:
    """``rows`` (time, value) of one point with the values a closed building gives them."""
    import sensor_signal as signal

    signal._LAST_VALUE.pop(point["uuid"], None)
    if before is not None:
        signal._LAST_VALUE[point["uuid"]] = float(before)
    return [
        (
            at,
            signal.next_value(
                point["uuid"],
                point["value_col"],
                point["lo"],
                point["hi"],
                point["dec"],
                at,
                quantity=point["quantity"],
            )[0],
        )
        for at, _value in rows
    ]


def _connect(env: Dict[str, str]) -> Any:
    import pymysql

    return pymysql.connect(
        host="127.0.0.1",
        port=int(env.get("MYSQL_PORT") or 3306),
        user=env["MYSQL_USER"],
        password=env["MYSQL_PASSWORD"],
        database=env.get("MYSQL_DATABASE", "sensordb"),
        init_command="SET time_zone='+00:00'",
        autocommit=False,
    )


def _one_part(job: Dict[str, Any]) -> Tuple[str, int, int]:
    """Write one table's share of the points again: (table, readings changed, readings seen)."""
    import sensor_signal as signal

    signal.set_calendar(job["calendar"])
    conn = _connect(people._settings(Path(job["env"])))
    table, seen, changed = job["table"], 0, 0
    with conn.cursor() as cur, gzip.open(job["backup"], "wt", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        for point in job["points"]:
            for begins, ends in job["spans"]:
                cur.execute(
                    f"SELECT value FROM `{table}` WHERE uuid=%s AND datetime<%s "  # nosec B608
                    "ORDER BY datetime DESC LIMIT 1",
                    (point["uuid"], begins),
                )
                before = cur.fetchone()
                cur.execute(
                    f"SELECT datetime, value FROM `{table}` WHERE uuid=%s "  # nosec B608
                    "AND datetime>=%s AND datetime<%s ORDER BY datetime",
                    (point["uuid"], begins, ends),
                )
                rows = cur.fetchall()
                new = written_again(point, before[0] if before else None, rows)
                differ = [
                    (point["uuid"], at, value, old)
                    for (at, value), (_at, old) in zip(new, rows)
                    if old is None or float(old) != float(value)
                ]
                out.writerows((table, u, at, old) for u, at, _value, old in differ)
                seen, changed = seen + len(rows), changed + len(differ)
                if not (differ and job["apply"]):
                    continue
                fh.flush()
                for i in range(0, len(differ), _BATCH):
                    cur.executemany(
                        f"INSERT INTO `{table}` (uuid, datetime, value) "  # nosec B608
                        "VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE value=VALUES(value)",
                        [d[:3] for d in differ[i : i + _BATCH]],
                    )
                conn.commit()
    conn.close()
    return table, changed, seen


def _bookings(env: Dict[str, str], log: str, spans: Any, backup: Path, apply: bool) -> int:
    """Take the generated bookings of the closures out of the event log; how many there were."""
    if not re.fullmatch(r"[a-z0-9_]+", log):
        raise SystemExit(f"not an events table: {log}")
    conn, gone = _connect(env), 0
    where = "WHERE event_type='booking' AND start_dt>=%s AND start_dt<%s"
    with conn.cursor() as cur, gzip.open(backup, "wt", newline="", encoding="utf-8") as fh:
        for span in spans:
            cur.execute(f"SELECT * FROM `{log}` {where}", span)  # nosec B608
            rows = cur.fetchall()
            csv.writer(fh).writerows((log, *r) for r in rows)
            gone += len(rows)
            if rows and apply:
                fh.flush()
                cur.execute(f"DELETE FROM `{log}` {where}", span)  # nosec B608
                conn.commit()
    conn.close()
    return gone


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--folder", default="input", help="the building's folder")
    ap.add_argument("--env", default=".env", help="its settings file")
    ap.add_argument("--since", required=True, help="closures that begin on or after this day")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    folder = REPO / args.folder
    calendar = json.loads(next(folder.glob("*_calendar.json")).read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    spans = people.windows(calendar, args.since, now)
    whole = people.windows(calendar, args.since, datetime.max)  # bookings reach into the future
    points = followers(folder)
    print(f"{len(spans)} closure(s): {[(str(a), str(b)) for a, b in spans]}; {len(points)} points")
    if not spans:
        return 0

    stem = REPO / "outputs" / "backups" / f"{people.calendar_id(folder)}_quiet_{now:%Y%m%d_%H%M%S}"
    stem.mkdir(parents=True, exist_ok=True)
    by_table: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in sorted(points, key=lambda p: p["uuid"]):
        by_table[p["table"]].append(p)
    jobs = [
        {
            "table": table,
            "points": its[i::parts],
            "spans": spans,
            "calendar": calendar,
            "env": str(REPO / args.env),
            "apply": args.apply,
            "backup": str(stem / f"{table}_{i}.csv.gz"),
        }
        for table, its in by_table.items()
        for parts in [max(1, len(its) // 60)]
        for i in range(parts)
    ]
    began, total = time.time(), defaultdict(lambda: [0, 0])
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for table, changed, seen in pool.map(_one_part, jobs):
            total[table][0] += changed
            total[table][1] += seen
    verb = "written again" if args.apply else "would be written again"
    for table, (changed, seen) in sorted(total.items()):
        print(f"  {table:24} {changed:>9,} of {seen:>9,} {verb}")
    events = next(folder.glob("*_events_publish_map.json"), None)
    if events:
        log = str(json.loads(events.read_text(encoding="utf-8")).get("table") or "events")
        env = people._settings(REPO / args.env)
        gone = _bookings(env, log, whole, stem / "bookings.csv.gz", args.apply)
        print(f"  {gone:,} booking(s) {'removed' if args.apply else 'would go'}")
    size = sum(f.stat().st_size for f in stem.iterdir()) / 1e6
    print(f"what they were: {stem.relative_to(REPO)} ({size:.1f} MB); {time.time() - began:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
