"""Take a correction to the keys of a half already drawn, without changing a question.

    python -m scripts.keyed_bench.rekey --half dev
    python -m scripts.keyed_bench.rekey --half sealed

A half is drawn once, because its questions have been asked and their answers kept. When a hand
read shows a key to be unsound, the key is corrected here, in place, and the correction is
written to the half's manifest. For the sealed half only counts are printed: which key changed
is itself part of what is sealed.

Corrections applied:

    linked-dates   a record-date key whose record is pointed at by another record holding a
                   date that also answers the question (see ``generate.contest_date_key``)
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .building import Building
from .generate import contest_date_key, half_folder, linked_record_dates


def rekey_half(building: Building, folder: Path) -> List[str]:
    """Apply the corrections to ``keys.jsonl`` in ``folder``; return the ids of changed keys."""
    keys_path = folder / "keys.jsonl"
    questions_before = hashlib.sha256((folder / "questions.jsonl").read_bytes()).hexdigest()
    keys: List[Dict[str, Any]] = [
        json.loads(x) for x in keys_path.read_text(encoding="utf-8").splitlines() if x.strip()
    ]
    changed: List[str] = []
    for key in keys:
        for turn in key["turns"]:
            if turn.get("kind") != "date" or not turn.get("record"):
                continue
            if contest_date_key(turn, linked_record_dates(building.graph, turn["record"])):
                changed.append(key["qid"])
    if not changed:
        return []
    with keys_path.open("w", encoding="utf-8", newline="\n") as fh:
        for key in keys:
            fh.write(json.dumps(key, ensure_ascii=False) + "\n")
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.setdefault("rekeyed", []).append(
        {
            "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "correction": "linked-dates",
            "keys_changed": len(changed),
            "why": "a linked record holds a date that also answers the question; "
            "questions unchanged",
        }
    )
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    questions_after = hashlib.sha256((folder / "questions.jsonl").read_bytes()).hexdigest()
    if questions_after != questions_before:
        raise RuntimeError("the questions changed during a rekey; this must never happen")
    return changed


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command line entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--half", choices=("dev", "sealed"), required=True)
    ap.add_argument("--part", choices=("a", "b"), default="a")
    ap.add_argument("--graph-url", default="http://127.0.0.1:7200")
    ap.add_argument("--db-host", default="127.0.0.1")
    args = ap.parse_args(argv)
    building = Building.active(graph_url=args.graph_url, db_host=args.db_host)
    try:
        folder = half_folder(building.building_id, args.half, args.part)
        changed = rekey_half(building, folder)
    finally:
        building.stores.close()
    print(f"{building.building_id} {args.half}: {len(changed)} key(s) corrected in place")
    if args.half == "dev" and changed:
        print("  " + ", ".join(changed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
