# -*- coding: utf-8 -*-
"""An export of readings is looked at first, and written only when somebody says so."""

from __future__ import annotations

import time
from dataclasses import dataclass

import pytest

from orchestrator.services import readings_admin as ra
from orchestrator.services import readings_load

pytestmark = pytest.mark.unit

EXPORT = (
    b"time,Hall temperature,Kitchen warmth\n"
    b"2026-05-13 09:00,20.5,22.1\n2026-05-13 09:15,20.7,22.4\n2026-05-14 09:00,20.9,22.2\n"
)


@dataclass(frozen=True)
class Point:
    label: str
    uuid: str
    store: str = "readings"
    unit: str = "°C"
    classes: tuple = ("Air_Temperature_Sensor",)
    band: tuple = None
    at: tuple = ()

    @property
    def local(self):
        return self.label.replace(" ", "_")


POINTS = [Point("Hall temperature", "t-1"), Point("Kitchen temperature", "t-2")]
STORES = {"readings": {"type": "postgresql", "table": "readings", "host": "db", "database": "d"}}


@pytest.fixture
def store(monkeypatch):
    """A database that writes down what it is given."""
    rows = []

    class Fake(readings_load.Store):
        async def open(self):
            pass

        async def close(self):
            pass

        async def ready(self, make):
            return ""

        def bars(self, uuid):
            return ""

        async def write(self, given):
            rows.extend(given)

        async def held(self, _uuids):
            return len(rows)

    monkeypatch.setattr(readings_load, "Store", Fake)
    monkeypatch.setattr(ra, "_jobs", {})
    return rows


def _wait(job):
    until = time.time() + 20
    while job.busy and time.time() < until:
        time.sleep(0.02)
    assert not job.busy, job.said
    return job.shown()


def test_an_export_is_understood_named_and_then_loaded(store):
    job = ra.begin([("may.csv", EXPORT)], "Europe/London")
    ra.run(job, POINTS, STORES, go=False)
    seen = _wait(job)
    assert seen["state"] == ra.READY, seen["error"]
    assert seen["sensors"] == 1 and seen["readings"] == 3 and seen["can_load"]
    assert [u["said"] for u in seen["unplaced"]] == ["Kitchen warmth"]
    assert store == [], "looking writes nothing"

    job.names = {"Kitchen warmth": "Kitchen temperature"}
    told = []
    ra.run(job, POINTS, STORES, go=True, loaded=lambda: told.append(1))
    done = _wait(job)
    assert done["state"] == ra.LOADED and done["sensors"] == 2 and told == [1]
    assert {r[0] for r in store} == {"t-1", "t-2"} and len(store) == 6
    assert min(r[1] for r in store).hour == 8, "nine o'clock in London in May is eight in UTC"


def test_dates_that_can_be_read_two_ways_are_asked_about(store):
    both = b"time,Hall temperature\n03/04/2026 09:00,20\n05/06/2026 09:00,21\n"
    job = ra.begin([("x.csv", both)], "Europe/London")
    ra.run(job, POINTS, STORES, go=False)
    seen = _wait(job)
    assert seen["files"][0]["ask_dates"] and not seen["can_load"]
    job.dates = "day-first"
    ra.run(job, POINTS, STORES, go=False)
    assert _wait(job)["can_load"]


def test_the_names_that_were_not_placed_go_out_and_come_back(store):
    job = ra.begin([("may.csv", EXPORT)], "Europe/London")
    ra.run(job, POINTS, STORES, go=False)
    _wait(job)
    given = ra.names_to_fill_in(job, POINTS).decode("utf-8-sig")
    line = next(ln for ln in given.splitlines() if ln.startswith("Kitchen warmth"))
    filled = given.replace(line, "Kitchen warmth,Kitchen temperature,")
    assert ra.names_from("names.csv", filled.encode()) == {"Kitchen warmth": "Kitchen temperature"}


def test_only_exports_are_taken_and_old_ones_are_let_go(store):
    with pytest.raises(ValueError, match="an export is one of"):
        ra.begin([("photo.png", b"x")], "UTC")
    made = [ra.begin([("a.csv", EXPORT)], "UTC") for _ in range(ra._KEPT + 2)]
    for one in made:
        one.state = ra.READY
    newest = ra.begin([("../../a.csv", EXPORT)], "UTC")
    assert len(ra._jobs) <= ra._KEPT and newest.id in ra._jobs
    assert [p.name for p in newest.folder.iterdir()] == ["a.csv"]
    with pytest.raises(FileNotFoundError):
        ra.job(made[0].id)
