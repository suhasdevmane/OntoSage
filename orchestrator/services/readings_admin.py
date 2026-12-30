# -*- coding: utf-8 -*-
"""The console's Readings page: exports are sent once, looked at, and then loaded.

Reading an export of a year takes minutes, longer than a browser waits. So a sent export becomes a
job: the page asks how it is getting on, shows what was understood, takes the names of the sensors
that were not recognised, and only then has it written to the database. The files are kept in a
temporary folder until the next few are sent, and never in the building's folder.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from orchestrator.services import readings_file, readings_load
from shared.utils import get_logger

logger = get_logger(__name__)

_KEPT = 5
LOOKING, READY, LOADING, LOADED, FAILED = "looking", "ready", "loading", "loaded", "failed"


@dataclass
class Job:
    """One set of exports, from the moment it was sent."""

    id: str
    folder: Path
    zone: str
    dates: str = ""
    names: Dict[str, str] = field(default_factory=dict)
    state: str = LOOKING
    said: List[str] = field(default_factory=list)
    report: Optional[readings_load.Report] = None
    error: str = ""
    started: float = field(default_factory=time.time)
    sensor_names: List[str] = field(default_factory=list)

    @property
    def busy(self) -> bool:
        return self.state in (LOOKING, LOADING)

    def shown(self) -> Dict[str, Any]:
        """The job as the page shows it."""
        out: Dict[str, Any] = {
            "id": self.id,
            "state": self.state,
            "zone": self.zone,
            "dates": self.dates,
            "names": self.names,
            "error": self.error,
            "seconds": round(time.time() - self.started),
            "said": self.said[-40:],
        }
        done = self.report
        if done is not None:
            lost: Dict[str, str] = {}
            for one in done.unplaced:
                lost.setdefault(one["said"], one.get("nearest", ""))
            out.update(
                files=done.files,
                stores=done.stores,
                refused=[{"store": k, "why": v} for k, v in done.refused.items()],
                unplaced=[{"said": k, "nearest": v} for k, v in list(lost.items())[:200]],
                unplaced_count=len(lost),
                sensors=done.sensors,
                readings=done.readings,
                can_load=done.sensors > 0 and not done.failed and not done.refused,
            )
        return out


_jobs: Dict[str, Job] = {}


def job(job_id: str) -> Job:
    """The job of that id, or FileNotFoundError."""
    if job_id not in _jobs:
        raise FileNotFoundError("these files are no longer held; send them again")
    return _jobs[job_id]


def begin(sent: Sequence[Tuple[str, bytes]], zone: str, dates: str = "") -> Job:
    """Keep the exports in a folder of their own, and make a job of them."""
    wrong = [n for n, _ in sent if Path(n).suffix.lower() not in readings_file.SUFFIXES]
    if wrong or not sent:
        kinds = ", ".join(readings_file.SUFFIXES)
        raise ValueError(f"{', '.join(wrong) or 'no file'}: an export is one of {kinds}")
    for old in [j for j in _jobs.values() if not j.busy][: max(0, len(_jobs) - _KEPT + 1)]:
        shutil.rmtree(old.folder, ignore_errors=True)
        _jobs.pop(old.id, None)
    made = Job(uuid.uuid4().hex[:12], Path(tempfile.mkdtemp(prefix="readings_")), zone, dates)
    for filename, content in sent:
        name = Path(filename.replace("\\", "/")).name
        (made.folder / name).write_bytes(content)
    _jobs[made.id] = made
    return made


def run(
    one: Job,
    points: Sequence[Any],
    entries: Mapping[str, Any],
    go: bool,
    loaded: Callable[[], None] = lambda: None,
) -> None:
    """Look at the exports, or load them, in a thread of their own: the service goes on answering."""
    one.state, one.error, one.said = (LOADING if go else LOOKING), "", []
    one.started = time.time()
    one.sensor_names = sorted({p.label or p.local for p in points})
    asked = readings_load.Asked([str(one.folder)], one.zone, one.dates, dict(one.names), go)

    def work() -> None:
        try:
            one.report = asyncio.run(
                readings_load.load(points, entries, asked, say=one.said.append)
            )
            one.state = LOADED if go and one.report.sensors else READY
            if go:
                loaded()
        except Exception as exc:
            logger.error(f"[readings_admin] {one.id}: {exc}", exc_info=True)
            one.state, one.error = FAILED, f"{type(exc).__name__}: {exc}"

    threading.Thread(target=work, name=f"readings-{one.id}", daemon=True).start()


def names_to_fill_in(one: Job, points: Sequence[Any]) -> bytes:
    """The names no sensor has, as a list to complete and send back."""
    lost = [n["said"] for n in (one.report.unplaced if one.report else [])]
    with tempfile.TemporaryDirectory() as made:
        path = Path(made) / "names.csv"
        readings_file.list_to_fill_in(path, lost, readings_file.Names.of(points, one.names))
        return path.read_bytes()


def names_from(filename: str, content: bytes) -> Dict[str, str]:
    """A completed list of names."""
    with tempfile.TemporaryDirectory() as made:
        path = Path(made) / f"names{Path(filename).suffix.lower() or '.csv'}"
        path.write_bytes(content)
        return readings_file.names_in(path)
