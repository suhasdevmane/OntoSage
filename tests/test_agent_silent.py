# -*- coding: utf-8 -*-
"""Which sensors have stopped sending is asked of the stores, not of a log of gaps (BUG-2277)."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from orchestrator.services import fault_overview
from orchestrator.services.agent import complete, silent
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import wrong_now
from orchestrator.services.agent.readings import Newest, Stat

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 11, 9, 0)


class Reader:
    """Stores holding, for each sensor, when it last sent and how often it sends."""

    def __init__(self, sent, unread=()):
        self.sent, self.unread, self.asked = sent, set(unread), []

    async def newest(self, points, start, end):
        self.asked.append((len(points), end - start))
        there = {
            p.uuid: Newest(1.0, self.sent[p.uuid][0])
            for p in points
            if p.uuid in self.sent and start <= self.sent[p.uuid][0] <= end
        }
        return there, {p.uuid: "no reader" for p in points if p.uuid in self.unread}

    async def stats(self, points, start, end, above=None):
        out = {}
        for p in points:
            last, step = self.sent.get(p.uuid, (None, None))
            if last and last >= start:
                n = int((last - start) / step) + 1
                out[p.uuid] = Stat(n, 1, 1, 1, n, last - (n - 1) * step, last)
        return out, {}


def _tools(sent, declared=None, unread=(), events=None):
    points = [
        SimpleNamespace(
            uuid=u, store=u.split(".")[0], label=f"Sensor {u}", local=u, at=("b#r",), band=None
        )
        for u in (declared or sent)
    ]
    held = SimpleNamespace(
        by_uuid={p.uuid: p for p in points},
        places={"b#r": SimpleNamespace(said="Room 7.31")},
        quantities_of=lambda p: frozenset({p.store}) if p else frozenset(),
    )

    async def _map():
        return held

    return SimpleNamespace(
        _reader=Reader(sent, unread),
        _map=_map,
        _now=lambda: NOW,
        _events=events,
        question="Which sensors have stopped reporting?",
        _to_local=lambda at: at.strftime("%Y-%m-%d %H:%M:%S") if at else "",
    )


TEN, HOUR, DAY = timedelta(minutes=10), timedelta(hours=1), timedelta(days=1)


def _ago(step, **ago):
    return NOW - timedelta(**ago), step


@pytest.mark.parametrize(
    "last, stopped",
    [
        (_ago(TEN, minutes=25), False),
        (_ago(TEN, minutes=45), True),
        (_ago(HOUR, minutes=55), False),  # a meter read every hour
        (_ago(HOUR, hours=4), True),
        (_ago(DAY, hours=30), False),  # once a day, and nothing in the last day
        (_ago(DAY, days=9), True),
    ],
)
def test_a_sensor_is_late_by_its_own_pace(last, stopped):
    got = asyncio.run(silent.look(_tools({"co2.1": last, "co2.2": _ago(last[1], minutes=1)})))
    assert got.checked and [p.uuid for p, _at in got.stopped] == (["co2.1"] if stopped else [])
    assert got.sending == 2 - stopped and not got.stores_that_stopped


def test_a_sensor_with_nothing_for_a_month_is_not_said_to_have_stopped():
    tools = _tools({"co2.1": _ago(TEN, minutes=1)}, declared=["co2.1", "co2.2"])
    got = asyncio.run(silent.look(tools))
    assert [p.uuid for p in got.long_silent] == ["co2.2"] and not got.stopped


def test_a_setpoint_nobody_has_touched_is_no_silent_sensor():
    tools = _tools({"co2.1": _ago(TEN, minutes=1), "set.1": _ago(TEN, hours=9)})
    held = asyncio.run(tools._map())
    held.by_uuid["set.1"].classes = ("https://b#Air_Temperature_Setpoint", "https://b#Point")
    got = asyncio.run(wrong_now.sensors(tools))
    assert got["sensors_in_the_building_with_stored_readings"] == 1
    # Every one sends: an answer, and not a search that found nothing.
    assert got["status"] == tb.OK and got["stopped_sending"] == 0
    assert got["sensors_sending_now"] == 1 and got["sensors_with_a_fault_now"] == 0


def test_a_store_that_stopped_is_one_thing_and_not_many_instruments():
    sent = {f"co2.{i}": _ago(TEN, hours=8, minutes=i) for i in range(4)}
    got = asyncio.run(wrong_now.sensors(_tools({**sent, "door.1": _ago(TEN, minutes=2)})))
    assert got["status"] == tb.OK and got["stopped_sending"] == 4 and "sensors" not in got
    assert got["stopped_all_together"] == [
        {"sensors": 4, "measure": "co2", "last_reading": "2026-08-11 01:00"}
    ]
    assert got["what_that_means"].startswith("these stopped as one")
    every = asyncio.run(wrong_now.sensors(_tools(sent)))
    assert every["what_that_means"].startswith("every sensor of the building stopped")


def test_the_silent_are_named_with_their_place_and_when_they_last_sent():
    sent = {"co2.1": _ago(TEN, hours=5), "co2.2": _ago(TEN, minutes=2)}
    got = asyncio.run(wrong_now.sensors(_tools(sent, declared=[*sent, "co2.3"])))
    assert got["stopped_sending"] == 1 and got["no_reading_for_a_long_time"]["sensors"] == 1
    assert got["sensors_sending_now"] == 1 and got["sensors_with_a_fault_now"] == 2
    assert got["sensors"][0] == {
        "place": "Room 7.31",
        "measures": "co2",
        "sensor": "Sensor co2.1",
        "fault": "stopped sending",
        "last_reading": "2026-08-11 04:00",
    }
    steps = [{"tool": "what_is_wrong_now", "status": "ok", "result": got}]
    told = complete.still_to_be_said("One sensor has stopped: the CO2 sensor of Room 7.31.", steps)
    assert told == "1 sensor has sent no reading in the last 30 days (co2)."
    assert not complete.still_to_be_said("One stopped, one has sent none for 30 days.", steps)
    # Nobody looks for stuck values in a building without a log, and that is not "none".
    assert got["still_sending_one_unchanging_value"].startswith("NOT CHECKED")


def test_what_the_other_sensors_there_still_measure_is_said():
    """Rooms with one silent sensor were said to have no air readings at all."""
    sent = {"co2.1": _ago(TEN, minutes=2)}
    got = asyncio.run(wrong_now.sensors(_tools(sent, declared=[*sent, "level.1"])))
    assert got["other_sensors_there_still_send"] == {
        "places_with_a_faulty_sensor": 1,
        "of_them_still_measured_by_others": 1,
        "what_they_measure": ["co2"],
    }
    alone = asyncio.run(wrong_now.sensors(_tools({}, declared=["level.1"])))
    assert "other_sensors_there_still_send" not in alone


def test_stores_that_were_not_asked_are_never_an_all_clear():
    tools = _tools({"co2.1": _ago(TEN, minutes=2)}, unread=["co2.1"])
    assert asyncio.run(wrong_now.sensors(tools))["status"] == tb.FAILED
    some = _tools({"co2.1": _ago(TEN, minutes=2), "x.1": _ago(TEN, minutes=2)}, unread=["x.1"])
    got = asyncio.run(wrong_now.sensors(some))
    assert got["could_not_be_asked_when_they_last_sent"] == 1


def test_slow_stores_do_not_hold_the_answer():
    tools = _tools({"co2.1": _ago(TEN, minutes=2)})

    async def _slow(*_a):
        await asyncio.sleep(5)

    tools._reader.newest = _slow
    got = asyncio.run(silent.look(tools, limit_s=0.05))
    assert not got.checked and "did not answer" in got.why_not


def test_a_gap_that_ended_is_no_fault_now(monkeypatch):
    """927 sensors "stopped reporting" on a building switched on that morning; all were sending."""

    class Events:
        def build_overlap_window(self, kind, start, end, limit=0, began_after=""):
            return kind

        async def execute_query(self, kind):
            row = ("e1", kind, "co2.1", "2026-08-11 00:00:00", "2026-08-11 08:40:00", "open", "{}")
            rows = [row] if kind == "anomaly:dropout" else []
            return SimpleNamespace(rows=rows, success=True, data=[])

    async def _none():
        return None

    monkeypatch.setattr(fault_overview, "_last_sweep", _none)
    got = asyncio.run(fault_overview._sensor_faults(Events(), NOW))
    assert got.checked and not got.items and got.over == 1


def test_a_sensor_logged_as_stuck_whose_readings_move_is_over_it(monkeypatch):
    """The log said 20 were stuck since the day before; the newest readings of all 20 differed."""
    found = fault_overview.Source("the sensor fault detector", checked=True)
    found.items = [
        {"what": "stuck on one value", "uuid": u, "since": "2026-08-10 08:00:00"}
        for u in ("co2.1", "co2.2")
    ]

    async def _faults(*_a):
        return found

    monkeypatch.setattr(fault_overview, "_sensor_faults", _faults)
    tools = _tools({"co2.1": _ago(TEN, minutes=1), "co2.2": _ago(TEN, minutes=1)})
    flat = tools._reader.stats

    async def _stats(points, start, end, above=None):
        got, failed = await flat(points, start, end)
        moved = {
            u: Stat(s.n, 1, 2, 1, s.n, s.first, s.last) for u, s in got.items() if u == "co2.2"
        }
        return {**got, **moved}, failed

    tools._reader.stats = _stats
    got = asyncio.run(wrong_now.sensors(tools))
    assert got["still_sending_one_unchanging_value"] == 1
    assert [s["sensor"] for s in got["sensors"]] == ["Sensor co2.1"]


@pytest.mark.parametrize(
    "question, lookup",
    [
        ("Are all the sensors working?", ("what_is_wrong_now", {"about": "sensors"})),
        ("Is every CO2 sensor reporting?", ("what_is_wrong_now", {"about": "CO2 sensors"})),
        (
            "Are the temperature sensors on floor 2 working?",
            ("what_is_wrong_now", {"about": "temperature sensors floor 2"}),
        ),
        ("Are the PM10 sensors working?", ("what_is_wrong_now", {"about": "PM10 sensors"})),
        (
            "Is the CO2 sensor in Room 2.14 working?",
            ("read_now", {"place": "Room 2.14", "quantity": "CO2"}),
        ),
        ("Which readings can I not trust?", ("what_is_wrong_now", {"about": "sensors"})),
        ("Is the lift working?", ("what_is_wrong_now", {})),
    ],
)
def test_whether_the_sensors_work_begins_with_the_silent_and_the_stuck(question, lookup):
    from orchestrator.services.agent.first_attempt import lookups_known

    assert lookups_known(question, [])[0] == lookup


def test_the_sensors_of_one_kind_on_one_floor_are_the_ones_counted():
    sent = {
        "co2.1": _ago(TEN, hours=5),
        "co2.2": _ago(TEN, minutes=2),
        "noise.1": _ago(TEN, days=2),
    }
    tools = _tools(sent)
    held = asyncio.run(tools._map())
    asked = []

    async def _specs(what):
        asked.append(what)
        return [what] if what == "CO2" else []

    tools._specs = _specs
    floors = {"co2.1": 2, "co2.2": 3, "noise.1": 2}
    held.sensors = lambda specs: [
        (p, SimpleNamespace(floor=floors[u]))
        for u, p in held.by_uuid.items()
        if not specs or u.startswith("co2")
    ]
    got = asyncio.run(wrong_now.sensors(tools, "CO2 sensors floor 2"))
    assert asked == ["CO2"] and got["asked_about"] == "CO2 sensors on floor 2"
    assert got["sensors_of_these"] == 1 and got["stopped_sending"] == 1
    got = asyncio.run(wrong_now.sensors(tools, "sensors"))
    assert got["stopped_sending"] == 2 and "asked_about" not in got
    assert asyncio.run(wrong_now.sensors(tools, "CO2 sensors on floor 9"))["status"] == (
        tb.NOTHING_MATCHED
    )
