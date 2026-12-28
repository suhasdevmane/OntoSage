#!/usr/bin/env python3
"""Write nought into the GENERATED head counts of the hours a building was closed for.

The publisher now follows the building's calendar (CAVEAT-2518), but what it wrote before still has
people in rooms of a closed building. For the closures in ``<building_id>_calendar.json`` that begin
on or after ``--since``, this sets every generated people count and presence flag to 0 and removes
the generated arrivals at the entrance. Everything it changes is first written to a gzip CSV under
``outputs/backups/``, so it can be undone.

Only the points of the publisher's own map whose value is ``occupancy`` are touched, in the narrow
tables that map names, and only inside a recorded closure: ordinary nights and every other reading
are left as they are. The wide table of real readings is never opened.

    python scripts/empty_while_closed.py --folder bldg1 --env .env1 --since 2026-12-01
    python scripts/empty_while_closed.py --folder bldg1 --env .env1 --since 2026-12-01 --apply
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
#: What this may write to. The publisher's map is a file, and a table name cannot be a parameter.
_TABLE_RE = re.compile(r"^[a-z0-9_]+_data$")


def windows(calendar: Dict[str, Any], since: str, now: datetime) -> List[Tuple[datetime, datetime]]:
    """The closures from ``since`` on, cut at ``now``, as naive UTC: the clock of the stores."""
    zone = ZoneInfo(calendar.get("timezone") or "UTC")
    out = []
    for closure in calendar.get("closures") or []:
        if closure["from"] < since:
            continue
        begins, ends = (
            datetime.fromisoformat(closure[k])
            .replace(tzinfo=zone)
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
            for k in ("from", "to")
        )
        if begins < now:
            out.append((begins, min(ends, now)))
    return out


def head_counts(points: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(uuid, table) of every generated head count and presence flag in the publisher's map."""
    found = [
        (u, str(e.get("table"))) for u, e in points.items() if e.get("value_col") == "occupancy"
    ]
    odd = {t for _u, t in found if not _TABLE_RE.match(t) or t == "sensor_data"}
    if odd:
        raise SystemExit(f"not a generated narrow table: {sorted(odd)}")
    return sorted(found, key=lambda p: (p[1], p[0]))


def _settings(path: Path) -> Dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--folder", default="input", help="the building's folder")
    ap.add_argument("--env", default=".env", help="its settings file")
    ap.add_argument("--since", required=True, help="closures that begin on or after this day")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    import pymysql

    folder = REPO / args.folder
    calendar = json.loads(next(folder.glob("*_calendar.json")).read_text(encoding="utf-8"))
    points = json.loads(next(folder.glob("*_narrow_publish_map.json")).read_text(encoding="utf-8"))
    events = json.loads(next(folder.glob("*_events_publish_map.json"), None).read_text("utf-8"))
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    spans, counts = windows(calendar, args.since, now), head_counts(points)
    print(f"{len(spans)} closure(s): {[(str(a), str(b)) for a, b in spans]}; {len(counts)} points")
    if not spans:
        return 0

    env = _settings(REPO / args.env)
    conn = pymysql.connect(
        host="127.0.0.1",
        port=int(env.get("MYSQL_PORT") or 3306),
        user=env["MYSQL_USER"],
        password=env["MYSQL_PASSWORD"],
        database=env.get("MYSQL_DATABASE", "sensordb"),
        init_command="SET time_zone='+00:00'",
        autocommit=False,
    )
    backup = (
        REPO / "outputs" / "backups" / f"{calendar_id(folder)}_closed_{now:%Y%m%d_%H%M%S}.csv.gz"
    )
    backup.parent.mkdir(parents=True, exist_ok=True)
    changed = gone = 0
    with conn.cursor() as cur, gzip.open(backup, "wt", newline="", encoding="utf-8") as fh:
        out = csv.writer(fh)
        for begins, ends in spans:
            for uuid, table in counts:
                inside = (
                    f"FROM `{table}` WHERE uuid=%s AND datetime>=%s AND datetime<%s AND value<>0"
                )
                cur.execute(f"SELECT datetime, value {inside}", (uuid, begins, ends))  # nosec B608
                rows = cur.fetchall()
                out.writerows((table, uuid, t, v) for t, v in rows)
                changed += len(rows)
                if rows and args.apply:
                    cur.execute(
                        f"UPDATE `{table}` SET value=0 WHERE uuid=%s AND datetime>=%s "  # nosec B608
                        "AND datetime<%s AND value<>0",
                        (uuid, begins, ends),
                    )
                    conn.commit()
            where = "WHERE event_type='access' AND start_dt>=%s AND start_dt<%s"
            log = str(events.get("table") or "events")
            if not re.fullmatch(r"[a-z0-9_]+", log):
                raise SystemExit(f"not an events table: {log}")
            cur.execute(f"SELECT * FROM `{log}` {where}", (begins, ends))  # nosec B608
            rows = cur.fetchall()
            out.writerows((log, *r) for r in rows)
            gone += len(rows)
            if rows and args.apply:
                fh.flush()
                cur.execute(f"DELETE FROM `{log}` {where}", (begins, ends))  # nosec B608
                conn.commit()
    did = "set to 0" if args.apply else "would be set to 0"
    print(
        f"{changed:,} reading(s) {did}; {gone:,} arrival record(s) {'removed' if args.apply else 'would go'}"
    )
    print(f"what they were: {backup.relative_to(REPO)} ({backup.stat().st_size / 1e6:.1f} MB)")
    return 0


def calendar_id(folder: Path) -> str:
    """The building a folder belongs to, from the name of its calendar file."""
    return next(folder.glob("*_calendar.json")).name[: -len("_calendar.json")]


if __name__ == "__main__":
    sys.exit(main())
