"""CAVEAT-2518: the generated head counts follow the building's calendar, not only the clock.

At noon on 28 December the publisher reported about 1,500 people in a building its own register
calls closed until 4 January, and arrivals at its door on Boxing Day. The orchestrator now writes
the opening hours and closures from the graph, and the publisher keeps a closed building empty.
No graph and no database is touched.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
_PUB_DIR = REPO / "mysql-dummy-publish-dev"
pytest.importorskip("pymysql", reason="the publisher imports pymysql at module scope")
for _p in (str(_PUB_DIR), str(REPO / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import empty_while_closed  # noqa: E402
import mysql_dummy_publisher as pub  # noqa: E402
import sensor_signal  # noqa: E402

from orchestrator.services import building_calendar  # noqa: E402

HOURS = (
    "Standard building hours: Monday\u2013Friday 07:00\u201322:00; Saturday\u2013Sunday 08:00\u2013"
    "18:00. The building may open earlier or close later during exam periods."
)
CLOSED = {"from": "2026-12-23T00:00:00", "to": "2027-01-04T07:00:00"}
CALENDAR = building_calendar.calendar_of(HOURS, [CLOSED], "Europe/London")


@pytest.fixture(autouse=True)
def fresh():
    sensor_signal.reset_state()
    pub._NARROW_LAST.clear()
    pub._CALENDAR_READ = (None, None)
    yield
    sensor_signal.set_calendar(None)
    sensor_signal.reset_state()
    pub._CALENDAR_READ = (None, None)


def _count(when, hi=30):
    return sensor_signal.next_value("room", "occupancy", 0, hi, 0, when)[0]


def test_the_hours_are_read_from_a_record_that_says_more_than_the_hours():
    assert CALENDAR["hours"]["0"] == [[7 * 60, 22 * 60]]
    assert CALENDAR["hours"]["6"] == [[8 * 60, 18 * 60]]
    assert CALENDAR["closures"] == [{"from": "2026-12-23T00:00", "to": "2027-01-04T07:00"}]


@pytest.mark.parametrize("said", ["", "Ask at reception.", "Open most days, usually from nine."])
def test_hours_that_are_not_understood_are_not_guessed(said):
    assert building_calendar.calendar_of(said, [], "UTC")["hours"] is None


def test_nobody_is_in_a_closed_building_at_noon_and_somebody_is_in_an_open_one():
    sensor_signal.set_calendar(CALENDAR)
    assert _count(datetime(2026, 12, 22, 13, 0)) > 0  # the day before it closed
    assert _count(datetime(2026, 12, 28, 12, 0)) == 0
    assert _count(datetime(2027, 1, 4, 6, 59)) == 0
    for minute in range(60):
        last = _count(datetime(2027, 1, 4, 12, minute))
    assert last > 0  # it fills again once it is open


def test_nobody_is_in_it_out_of_hours_by_the_building_s_own_clock():
    sensor_signal.set_calendar(CALENDAR)
    assert sensor_signal.shut(datetime(2026, 10, 6, 21, 30))  # 22:30 in Cardiff, in summer time
    assert not sensor_signal.shut(datetime(2026, 10, 6, 20, 30))
    assert not sensor_signal.shut(datetime(2026, 11, 10, 21, 30))  # 21:30 in winter
    assert sensor_signal.shut(datetime(2026, 11, 14, 18, 0))  # a Saturday


def test_a_building_without_a_calendar_is_as_it_was():
    sensor_signal.set_calendar(None)
    assert not sensor_signal.shut(datetime(2026, 12, 28, 12, 0))
    sensor_signal.set_calendar(building_calendar.calendar_of("", [], "UTC"))
    assert not sensor_signal.shut(datetime(2026, 12, 28, 3, 0))


def test_only_people_are_gone_other_readings_go_on():
    sensor_signal.set_calendar(CALENDAR)
    noon = datetime(2026, 12, 28, 12, 0)
    assert sensor_signal.next_value("t", "temp_c", 18, 26, 1, noon)[0] >= 18
    assert sensor_signal.next_value("c", "co2_ppm", 400, 1200, 0, noon)[0] >= 400


def test_a_floor_s_counter_and_a_room_s_flag_agree_with_the_empty_rooms(monkeypatch):
    point = {"table": "occupancy_data", "value_col": "occupancy", "lo": 0, "dec": 0, "derive": None}
    monkeypatch.setattr(
        pub,
        "NARROW_SENSORS",
        [
            {**point, "uuid": "r0", "hi": 10},
            {**point, "uuid": "r1", "hi": 10},
            {**point, "uuid": "f", "hi": 20, "derive": {"op": "sum", "of": ["r0", "r1"]}},
            {**point, "uuid": "p", "hi": 1, "derive": {"op": "present", "of": ["r0"]}},
        ],
    )
    sensor_signal.set_calendar(CALENDAR)
    sink = {}
    pub.publish_narrow(None, at=datetime(2026, 12, 28, 12, 0), sink=sink)
    assert [v for _u, _t, v in sink["occupancy_data"]] == [0, 0, 0, 0]


def test_nobody_arrives_at_a_closed_door():
    class Gen:
        @staticmethod
        def access_events_for_day(_b, _r, day):
            return [
                {
                    "event_type": "access",
                    "start_dt": day + timedelta(hours=h),
                    "end_dt": day + timedelta(hours=h, minutes=10),
                }
                for h in (3, 12)
            ]

        @staticmethod
        def to_row(e):
            return (e["start_dt"],)

    spec = {"building_id": "b", "rooms": ["r"]}
    now = datetime(2026, 12, 28, 23, 0)
    sensor_signal.set_calendar(CALENDAR)
    rows = pub.event_rows_for_window(
        Gen, spec, "access", datetime(2026, 12, 22), datetime(2026, 12, 23), now
    )
    assert rows == [(datetime(2026, 12, 22, 12, 0),)]


def test_the_publisher_reads_the_calendar_again_only_when_it_is_new(tmp_path):
    path = tmp_path / "b_calendar.json"
    assert pub.load_calendar(str(path)) is False  # none written yet: a first boot
    assert building_calendar.write(CALENDAR, path) is True
    assert pub.load_calendar(str(path)) is True
    assert sensor_signal.shut(datetime(2026, 12, 28, 12, 0))
    assert pub.load_calendar(str(path)) is False
    assert building_calendar.write(CALENDAR, path) is False  # the same again is not written


def test_the_calendar_is_made_from_the_graph(tmp_path, monkeypatch):
    def select(query):
        if "ClosurePeriod" in query:
            row = {"from": {"value": CLOSED["from"]}, "to": {"value": CLOSED["to"]}}
            return {"results": {"bindings": [row, {"from": {"value": "2026-01-01"}}]}}
        row = {"s": {"value": "urn:b#hours"}, "of": {"value": "topic"}, "hours": {"value": HOURS}}
        return {"results": {"bindings": [row]}}

    (tmp_path / "input").mkdir()
    monkeypatch.setattr(building_calendar, "_select", select)
    monkeypatch.setattr(building_calendar, "_REPO", tmp_path)
    got = asyncio.run(building_calendar.refresh_calendar("b", "urn:b#"))
    assert got == {"hours": True, "closures": 1, "written": True}
    told = json.loads((tmp_path / "input" / "b_calendar.json").read_text(encoding="utf-8"))
    assert told["hours"]["0"] == [[420, 1320]] and told["closures"] == CALENDAR["closures"]


def test_the_correction_stays_inside_the_closures_and_the_generated_tables():
    now = datetime(2026, 12, 28, 15, 0)
    both = building_calendar.calendar_of(
        "", [CLOSED, {"from": "2026-06-24T00:00", "to": "2026-06-25T00:00"}], "Europe/London"
    )
    assert empty_while_closed.windows(both, "2026-12-01", now) == [(datetime(2026, 12, 23), now)]
    summer = empty_while_closed.windows(both, "2026-01-01", now)[0]
    assert summer == (datetime(2026, 6, 23, 23, 0), datetime(2026, 6, 24, 23, 0))
    points = {
        "a": {"table": "occupancy_data", "value_col": "occupancy"},
        "b": {"table": "co2_data", "value_col": "co2_ppm"},
    }
    assert empty_while_closed.head_counts(points) == [("a", "occupancy_data")]
    with pytest.raises(SystemExit):
        empty_while_closed.head_counts({"w": {"table": "sensor_data", "value_col": "occupancy"}})
