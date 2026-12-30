# -*- coding: utf-8 -*-
"""Put a building's exported readings into its database.

    python scripts/load_readings.py millhouse exports/            # says what it would do
    python scripts/load_readings.py millhouse exports/ --go       # and then does it

Give it the building's folder (its model says which sensors there are and where each is stored) and
one or more exports: CSV, tab-separated or Excel, with a column for each sensor, a row for each
reading, or a file for each sensor. It finds the times, turns local time into UTC, matches the
names in the export to the sensors in the model, converts units, and lists what it could not place.
Nothing is written without --go. Loading a file twice changes nothing.

Where a name in the export is not the model's, --list names.csv writes the names that were not
placed. Fill in the second column with the model's name (or leave it empty to skip that one) and
give the list back with --names names.csv.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

# The settings are read when these are imported, and a waiting building has no .env in use.
os.environ.setdefault("STRICT_SECRETS", "false")

from orchestrator.services.readings_load import (  # noqa: E402,F401
    Asked,
    Store,
    _reachable,
    load,
)


def _env_of(folder: Path, building_id: str, given: Optional[str]) -> Dict[str, str]:
    """The building's settings file. Its values are used and never printed."""
    short = re.sub(r"^bldg(?=\d+$)", "", building_id)
    names = [given] if given else [".env"] if folder.name == "input" else []
    names += [] if given else [f".env.{building_id}", f".env{short}", ".env"]
    for name in names:
        path = Path(name) if Path(name).is_file() else REPO / str(name)
        if path.is_file():
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            pairs = (ln.split("=", 1) for ln in lines if "=" in ln and not ln.startswith("#"))
            return {k.strip(): v.split(" #")[0].strip().strip("\"'") for k, v in pairs}
    return {}


async def _load(files: Any, given: argparse.Namespace) -> int:
    from orchestrator.services import readings_file as rf
    from orchestrator.services.agent import catalogue

    book = await catalogue.Catalogue.load(files.sparql, files.namespace)
    points = list(book.points.values())
    if not points:
        print("The model has no sensor with ref:hasTimeseriesId, so no reading can be placed.")
        return 1
    zone = given.times or files.identity.get("timezone") or files.identity.get("building_timezone")
    if not zone:
        print("building.yaml states no timezone. Add it, or say what the times are in: --times UTC")
        return 1
    names = rf.names_in(Path(given.names)) if given.names else None
    asked = Asked(given.exports, zone, given.dates or "", names, given.go)
    env = _env_of(files.folder, files.building_id, given.env)
    done = await load(points, files.stores or {}, asked, env=env, say=print)
    if any(f["ask_dates"] for f in done.files):
        print("Say how the dates are written: --dates day-first or --dates month-first")
    lost = [n["said"] for n in done.unplaced]
    if lost and given.list:
        n = rf.list_to_fill_in(Path(given.list), lost, rf.Names.of(points, names))
        print(f"{n} names to fill in are in {given.list}. Give it back with --names {given.list}")
    elif lost:
        print(f"{len(set(lost))} names were not placed. --list names.csv writes them to fill in.")
    if not given.go:
        print("\nNothing was written to the database. Add --go to load the readings.")
    return 0 if done.ok else 1


def main(argv: Optional[List[str]] = None) -> int:
    """Read the exports, say what they hold, and load them when told to."""
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("folder", help="the building's folder, such as input or bldg2")
    ask.add_argument("exports", nargs="+", help="files, or folders of files")
    ask.add_argument("--go", action="store_true", help="write the readings")
    ask.add_argument("--names", help="a two-column list: the export's name, the model's name")
    ask.add_argument("--list", help="write the names that were not placed here, to fill in")
    ask.add_argument("--times", help="the zone of times without one, such as UTC (the building's)")
    ask.add_argument("--dates", choices=("day-first", "month-first"), help="how 03/04/2026 is read")
    ask.add_argument("--env", help="the settings file with the database's address and password")
    given = ask.parse_args(argv)
    from scripts.read_back import open_files

    files = open_files(given.folder)
    if files is None:
        return 2
    from orchestrator.services.readings_file import NotUnderstood

    try:
        return asyncio.run(_load(files, given))
    except (NotUnderstood, OSError) as exc:
        print(f"Stopped: {exc}")
        return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
