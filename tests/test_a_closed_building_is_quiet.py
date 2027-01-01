"""CAVEAT-2579: in a recorded closure the generated readings are those of an empty building.

The people were taken out of the closures first. The lights, the CO2, the noise and the electricity
beside them still followed an ordinary week, and rooms were still booked, so two questions about one
day got answers that could not both be true. No graph and no database is touched.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
pytest.importorskip("pymysql", reason="the publisher imports pymysql at module scope")
for _p in (str(REPO / "mysql-dummy-publish-dev"), str(REPO / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import mysql_dummy_publisher as pub  # noqa: E402
import quiet_while_closed as quiet  # noqa: E402
import sensor_signal as signal  # noqa: E402

CALENDAR = {
    "timezone": "Europe/London",
    "hours": {str(d): [[420, 1320]] for d in range(7)},
    "closures": [{"from": "2026-12-23T00:00", "to": "2027-01-04T07:00"}],
}
NOON_BEFORE, NOON_IN = datetime(2026, 12, 22, 13, 0), datetime(2026, 12, 28, 13, 0)
NIGHT_BEFORE = datetime(2026, 12, 21, 23, 30)  # out of hours, in no closure


@pytest.fixture(autouse=True)
def fresh():
    signal.reset_state()
    signal.set_calendar(CALENDAR)
    yield
    signal.set_calendar(None)
    signal.reset_state()


def _settled(col, lo, hi, dec, when, quantity=None):
    """The reading after the point has had three hours at ``when`` to come to rest."""
    for _ in range(40):
        value = signal.next_value("p", col, lo, hi, dec, when, quantity=quantity)[0]
    return value


@pytest.mark.parametrize(
    "col,lo,hi,dec,most",
    [
        ("co2_ppm", 400, 1200, 0, 450),
        ("noise_db", 30, 70, 1, 36),
        ("voc", 0, 500, 0, 70),
        ("kwh", 0, 8, 2, 2.0),
        ("temp_c", 18, 28, 2, 19.5),
        ("pm25", 2, 35, 0, 10),
        ("lux", 0, 1000, 0, 80),
        ("water_l", 0, 600, 1, 20),
        ("flow_lpm", 0, 50, 1, 0),
        ("contact", 0, 1, 0, 0),
    ],
)
def test_a_reading_that_people_make_falls_in_a_closure(col, lo, hi, dec, most):
    assert lo <= _settled(col, lo, hi, dec, NOON_IN) <= most
    if col != "contact":  # a window is open or shut on any day
        assert _settled(col, lo, hi, dec, NOON_BEFORE) > most


@pytest.mark.parametrize("col,lo,hi", [("rh_pct", 30, 70), ("generic", 229, 243)])
def test_a_reading_that_does_not_depend_on_people_goes_on(col, lo, hi):
    assert signal.closed_level(col, NOON_IN) is None
    assert lo <= _settled(col, lo, hi, 1, NOON_IN) <= hi


def test_an_ordinary_night_is_not_a_closure():
    assert signal.shut(NIGHT_BEFORE) and not signal.closed_for_days(NIGHT_BEFORE)
    assert signal.closed_level("kwh", NIGHT_BEFORE) is None


def test_the_lights_are_off_and_the_sun_still_rises():
    assert signal.next_value("l", "lux", 0, 1000, 0, datetime(2026, 12, 28, 2, 0))[0] == 0
    assert _settled("lux", 0, 1000, 0, datetime(2026, 12, 28, 12, 0)) > 0


def test_a_building_without_a_calendar_is_as_it_was():
    signal.set_calendar(None)
    assert signal.closed_level("co2_ppm", NOON_IN) is None


@pytest.mark.parametrize(
    "col,name,quantity",
    [
        ("generic", "CO2_Level_Sensor_2.59", "co2_ppm"),
        ("voc", "CO2_Sensor_Floor3", "co2_ppm"),
        ("voc", "Floor2_sat_carbon_monoxide", ""),
        ("generic", "Outdoor_CO2_Sensor", ""),
        ("flow_lpm", "WasteBin_Fill_F2_Kitchen", ""),
        ("kwh", "EV_Charger_3_Power_Sensor", "unused"),
        ("kwh", "Lift_1_Power_Sensor", "standby"),
        ("vib_mm_s", "Door_Sensor_Main_Entrance", "contact"),
        ("lux", "Room 2.14 illuminance", "lux"),
        ("kwh", "", "kwh"),
    ],
)
def test_a_point_is_read_by_its_own_name_where_its_column_holds_a_family(col, name, quantity):
    assert signal.quantity_of(col, name) == quantity


def test_the_publisher_hands_on_what_the_point_measures(monkeypatch):
    point = {"table": "t_data", "value_col": "generic", "lo": 400, "hi": 1200, "dec": 0}
    monkeypatch.setattr(
        pub,
        "NARROW_SENSORS",
        [
            {**point, "uuid": "in", "quantity": "co2_ppm", "derive": None},
            {**point, "uuid": "out", "quantity": "", "derive": None},
        ],
    )
    for minute in range(0, 180, 5):
        sink = {}
        pub.publish_narrow(None, at=NOON_IN + timedelta(minutes=minute), sink=sink)
    last = {u: v for u, _t, v in sink["t_data"]}
    assert last["in"] < 450 < last["out"]


def test_no_room_is_booked_and_no_rubbish_arrives_while_it_is_closed():
    class Gen:
        @staticmethod
        def bookings_for_building_day(_b, _r, day, _now):
            return [{"event_type": "booking", "start_dt": day + timedelta(hours=10)}]

        @staticmethod
        def to_row(e):
            return (e["start_dt"],)

    rows = pub.event_rows_for_window(
        Gen,
        {"building_id": "b", "rooms": ["r"]},
        "booking",
        datetime(2026, 12, 22),
        datetime(2027, 1, 4),
        NOON_IN,
    )
    assert rows == [(datetime(2026, 12, 22, 10),), (datetime(2027, 1, 4, 10),)]
    assert pub._occupancy_factor(NOON_IN) == 0.0 < pub._occupancy_factor(NOON_BEFORE)


def test_the_stored_readings_are_written_again_by_the_same_rule():
    """Every reading keeps its time, and the first settles from the last one before the closure."""
    point = {"uuid": "x", "value_col": "generic", "quantity": "co2_ppm"}
    point.update(lo=400.0, hi=1200.0, dec=0)
    begins = datetime(2026, 12, 23)
    rows = [(begins + timedelta(minutes=5 * i), 900) for i in range(200)]
    new = quiet.written_again(point, 1000, rows)
    assert [t for t, _v in new] == [t for t, _v in rows]
    assert 850 < new[0][1] < 960
    assert new[-1][1] < 450


def test_the_wide_table_is_never_opened(tmp_path):
    (tmp_path / "b_narrow_publish_map.json").write_text(
        '{"u": {"uuid": "u", "table": "sensor_data", "value_col": "co2_ppm", "lo": 1, "hi": 2}}',
        encoding="utf-8",
    )
    with pytest.raises(SystemExit):
        quiet.followers(tmp_path)
