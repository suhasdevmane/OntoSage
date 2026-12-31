"""One lookup reads every record that says something is wrong now, and sets disagreements out.

BUG-1905: an overview of the building rested on whichever two or three records the model chose.
One run said that no lift is out of service while the outage log held two open faults of it.
"""

import asyncio
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from orchestrator.services import fault_overview
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import wrong_now

pytestmark = pytest.mark.unit

NS = "http://example.org/bx#"
NOW = datetime(2026, 8, 11, 9, 0)


def _rows(*rows):
    return {"results": {"bindings": [{k: {"value": v} for k, v in r.items()} for r in rows]}}


def _status(asset, label, value, at):
    return {"s": f"{NS}st_{asset}_{at}", "asset": NS + asset, "label": label, "v": value, "at": at}


ALARM = {
    "a": NS + "A1", "label": "Frost trip - Air handler", "id": "ALM-1", "prio": "HIGH",
    "status": "open", "from": "2026-08-10T07:00:00",
}  # fmt: skip
STATUSES = (
    _status("Lift_1", "Passenger lift 1", "out_of_service", "2026-08-01T08:00:00"),
    _status("Lift_1", "Passenger lift 1", "operational", "2026-08-09T08:00:00"),
    _status("Entrance", "Step-free entrance", "out_of_service", "2026-08-05T08:00:00"),
)


def _outage(asset, kind, why, since):
    attrs = f'{{"asset": "{asset}", "asset_kind": "{kind}", "reason": "{why}"}}'
    return ("e", "asset_outage", "u", since, None, "open", attrs)


LIFT = _outage("lift_Main", "lift", "door fault", "2026-08-07 08:00:00")
SCREENS = [
    _outage(f"av_Room7.{i}", "av", "no signal", f"2026-08-0{i} 08:00:00") for i in range(1, 4)
]


class Events:
    def __init__(self, outages=(), stuck=(), broken=False):
        self.outages, self.stuck, self.broken = list(outages), list(stuck), broken
        self.asked = {}

    def build_active_now(self, kind, **_):
        return f"ACTIVE {kind}"

    def build_overlap_window(self, kind, start, end, **more):
        self.asked[kind] = more
        return f"OVERLAP {kind}"

    def build_count_by_status(self, kind, **_):
        return f"COUNT {kind}"

    async def execute_query(self, sql):
        if self.broken:
            raise RuntimeError("the store is down")
        rows = {"ACTIVE asset_outage": self.outages, "OVERLAP anomaly:stuck": self.stuck}
        return SimpleNamespace(rows=rows.get(sql, []), success=True, data=[])


class Box:
    """What ``look`` uses of the toolbox."""

    namespace = NS

    def __init__(self, events, alarms=(ALARM,), statuses=STATUSES, incidents=(), orders=None,
                 registers=()):  # fmt: skip
        self._events, self._alarms, self._statuses = events, alarms, statuses
        self._incidents, self._orders = incidents, orders or {}
        self._registers = reg.Registers()
        for row in registers:
            self._registers.rows.setdefault(row.register, []).append(row)
            self._registers.titles[row.register] = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", row.register)

    async def _book(self):
        return self._registers, []

    def _now(self):
        return NOW

    def _to_local(self, at):
        return at.strftime("%Y-%m-%d %H:%M:%S") if at else ""

    async def _sparql(self, query):
        return _rows(*(self._alarms if "AlarmEvent" in query else self._statuses))

    async def query_events(self, kind, start, end, count_by="", place=""):
        self.asked_at = place
        return self._orders

    async def _map(self):
        room = cat.Place(f"{NS}Room7.31", "room", "Room 7.31 — Studio", floor=7)
        return SimpleNamespace(places={room.iri: room})

    async def query_records(self, register, where):
        if self._incidents is None:
            return {"status": tb.NOTHING_MATCHED, "registers": ["Permit"]}
        return {"register": register, "matched": len(self._incidents), "rows": self._incidents}


def look(box, about=""):
    return asyncio.run(wrong_now.look(box, about))


def _row(register, name, **fields):
    return reg.Record(f"{NS}{name}", register, name, fields)


MARKED = (
    _row("DoorHardware", "West corridor door", recordStatus="defective",
         note="Does not close by itself", locationText="Level 7 corridor"),
    _row("DoorHardware", "Plant room door", recordStatus="active"),
    _row("EvacuationProvision", "Refuge point, level 7", recordStatus="defective",
         provisionState="Intercom FAULTY - no audio", effectiveFrom="2026-07-01"),
    _row("ScreenReadiness", "Screen 7.31", recordStatus="failed", faultNoted="Lamp gone"),
    _row("RouteRecord", "Route to level 7", recordStatus="open", liftStatus="out_of_service"),
    _row("CheckRecord", "Weekly test", recordStatus="overdue"),
    _row("WorkOrder", "Mend the gate", recordStatus="failed"),
)  # fmt: skip


def test_a_fault_that_was_to_end_on_a_day_gone_by_says_so_and_stands_last():
    """In December a lift "out of service to 12 September" was told as what stands in the way."""
    gone = (NOW - timedelta(days=30)).strftime("%Y-%m-%d")
    ahead = (NOW + timedelta(days=30)).strftime("%Y-%m-%d")
    rows = (
        _row("RouteRecord", "Route A", liftStatus="out_of_service", note=f"Lift out to {gone}"),
        _row("RouteRecord", "Route B", liftStatus="out_of_service", note=f"Lift out to {ahead}"),
        _row("RouteRecord", "Route C", recordStatus="defective", effectiveTo=gone),
    )
    lines = look(Box(Events(), registers=rows))["marked_defective_in_other_registers"]
    assert [line["what"] for line in lines] == ["Route B", "Route A", "Route C"]
    assert "was_to_end_on" not in lines[0]
    assert all(line["was_to_end_on"].startswith(gone) for line in lines[1:])


def test_what_was_to_end_by_now_is_apart_from_what_is_wrong_now():
    """ "The lift is currently out of service" was told twice from a row that ended in September."""
    gone = (NOW - timedelta(days=30)).strftime("%Y-%m-%d")
    over = _row("RouteRecord", "Route A", liftStatus="out_of_service", note=f"Lift out to {gone}")
    still = _row("RouteRecord", "Route B", liftStatus="out_of_service", note="Lift out")
    got = look(Box(Events(), registers=(over, still)), "lift")
    assert [x["what"] for x in got["wrong_now"]] == ["Route B"]
    assert [x["what"] for x in got["recorded_earlier_and_may_be_over"]] == ["Route A"]
    assert "Never call one out of service" in got["about_what_may_be_over"]
    # Alone, it is not a list of what is wrong now at all.
    alone = look(Box(Events(), registers=(over,)), "lift")
    assert isinstance(alone["wrong_now"], str) and alone["recorded_earlier_and_may_be_over"]
    # And in the overview the note stands beside the rows.
    assert "when_the_end_date_has_passed" in look(Box(Events(), registers=(over, still)))
    assert "when_the_end_date_has_passed" not in look(Box(Events(), registers=(still,)))


def test_a_row_whose_own_register_calls_it_defective_is_wrong_now():
    """BUG-2137: a dead refuge intercom stood in no log of outages, and nothing was said of it."""
    got = look(Box(Events(), registers=MARKED))
    assert got["counts"]["marked_defective_in_other_registers"] == 4
    lines = got["marked_defective_in_other_registers"]
    # What harms people is first; what is only late, and a register read already, are not here.
    assert [line["what"] for line in lines] == [
        "Refuge point, level 7", "West corridor door", "Route to level 7", "Screen 7.31",
    ]  # fmt: skip
    assert lines[0]["why"] == "Intercom FAULTY - no audio" and lines[0]["recorded"] == "2026-07-01"
    assert lines[1]["why"] == "Does not close by itself" and lines[1]["where"] == "Level 7 corridor"
    assert lines[2]["state"] == "lift status: out of service"
    assert lines[3]["why"] == "Lamp gone"


@pytest.mark.parametrize(
    "about, named",
    [
        # The lift is at fault by its door: named, and after the doors themselves.
        ("doors", ["West corridor door", "door closer adjustment", "lift, Main"]),
        ("faulty doors", ["West corridor door", "door closer adjustment", "lift, Main"]),
        ("lifts", ["lift, Main", "Route to level 7"]),
        ("evacuation equipment", ["Refuge point, level 7"]),
        ("air handling units", ["Frost trip - Air handler"]),  # not by every word, so by any
    ],
)
def test_one_kind_of_thing_is_picked_out_of_every_record(about, named):
    orders = {"counts": {"door closer adjustment": 3, "tap dripping": 5, "(not recorded)": 1}}
    got = look(Box(Events([LIFT, *SCREENS]), orders=orders, registers=MARKED), about)
    # What nothing speaks against, and then what a later record calls working.
    lines = [*got["wrong_now"], *got.get("recorded_earlier_and_may_be_over", [])]
    assert got["status"] == tb.OK and sorted(x["what"] for x in lines) == sorted(named)
    assert "alarms_most_urgent_first" not in got and got["wrong_in_the_whole_building"]


@pytest.mark.parametrize("about", ["", "everything"])
def test_what_the_question_names_comes_first_in_the_overview(about):
    box = Box(Events([LIFT]), registers=MARKED)
    box.question = "Are any doors reported faulty?"
    got = look(box, about)
    assert [x["what"] for x in got["named_in_the_question"]] == ["West corridor door"]
    assert list(got)[2] == "named_in_the_question" and got["counts"]


FILLING = {
    **_status(
        "WaterPoint_Floor2_b", "Bottle-filling station", "out_of_service", "2026-08-06T08:00"
    ),
    "reason": "supply isolated",
    "lay": "water, tap water, refill my bottle",
}


@pytest.mark.parametrize("about", ["water", "water supply", "water points", "bottle filling"])
def test_a_thing_is_found_by_what_else_it_is_called(about):
    """A water point out of service is labelled "Bottle-filling station" (BUG-2690).

    "Nothing that names 'water' is marked as wrong" was told beside it.
    """
    got = look(Box(Events([LIFT]), statuses=(*STATUSES, FILLING), registers=MARKED), about)
    assert got["status"] == tb.OK
    (line,) = got["wrong_now"]
    assert line["what"] == "Bottle-filling station" and line["why"] == "supply isolated"
    # Found by its other names, which are not told.
    assert not any("tap water" in str(v) for v in line.values())


def test_one_everyday_word_of_several_is_no_reason_to_name_a_thing():
    box = Box(Events(), statuses=(*STATUSES, FILLING), registers=MARKED)
    assert look(box, "tap dripping in the kitchen")["status"] == tb.NOTHING_MATCHED
    marked = look(box)["assets_marked_out_of_service_or_degraded"]
    assert len(marked) == 2 and not any(k.startswith("_") for line in marked for k in line)
    box.question = "Is the bottle station all right?"
    named = look(box)["named_in_the_question"]
    assert named and not any(k.startswith("_") for line in named for k in line)


def test_what_is_wrong_on_one_floor_is_of_that_floor_only():
    """BUG-2194: "level" stands in the names of things on every level, and all of them were told."""
    elsewhere = _row("DoorHardware", "Door, level 6", recordStatus="defective")
    orders = {
        "not_finished_now_whenever_it_began": {"in_all": 2},
        "most_urgent_unfinished": [{"place": "Room 7.31", "priority": "high"}],
    }
    box = Box(Events([LIFT, *SCREENS]), orders=orders, registers=[*MARKED, elsewhere])
    got = look(box, "level 7")
    names = [x["what"] for x in got["wrong_now"]]
    # Screen 7.31 and the AV of that room name no level: the map knows which one it is on.
    assert {"West corridor door", "Refuge point, level 7", "Screen 7.31"} <= set(names)
    assert "Door, level 6" not in names and "lift, Main" not in names
    assert got["work_orders_not_finished_there"] == 2 and box.asked_at == "floor 7"
    only = [x["what"] for x in look(box, "doors on level 7")["wrong_now"]]
    assert only == ["West corridor door"]


def test_what_is_wrong_upstairs_is_of_every_upper_floor(monkeypatch):
    """Of floor 3 alone, "and upstairs?" was told what is wrong in the whole building."""

    async def above(_tools):
        return [6, 7]

    monkeypatch.setattr(wrong_now.upstairs, "floors", above)
    rows = [
        _row("DoorHardware", "Door, level 6", recordStatus="defective"),
        _row("DoorHardware", "Door, level 2", recordStatus="defective"),
    ]
    orders = {
        "not_finished_now_whenever_it_began": {"in_all": 2},
        "most_urgent_unfinished": [{"place": "Room 7.31", "priority": "high"}],
    }
    box = Box(Events([LIFT, *SCREENS]), orders=orders, registers=[*MARKED, *rows])
    got = look(box, "upstairs")
    names = [x["what"] for x in got["wrong_now"]]
    assert {"Door, level 6", "West corridor door"} <= set(names) and "Door, level 2" not in names
    assert got["work_orders_not_finished_there"] == 4 and "6, 7" in got["read_as"]
    only = [x["what"] for x in look(box, "doors upstairs")["wrong_now"]]
    assert sorted(only) == ["Door, level 6", "West corridor door"]


def test_a_floor_with_nothing_wrong_is_said_to_have_nothing():
    got = look(Box(Events([LIFT]), registers=MARKED), "floor 2")
    assert got["status"] == tb.NOTHING_MATCHED and got["wrong_elsewhere_in_the_building"]


def test_nothing_wrong_with_a_kind_says_what_was_read():
    got = look(Box(Events([LIFT]), registers=MARKED), "taps")
    assert got["status"] == tb.NOTHING_MATCHED and "'taps'" in got["note"]
    assert "every register" in got["note"] and got["wrong_elsewhere_in_the_building"]


@pytest.mark.parametrize("about", ["everything", "", "the building", "any faulty equipment"])
def test_words_that_name_no_kind_ask_of_the_whole_building(about):
    assert not wrong_now.names_a_kind(about)
    assert "wrong_now" not in look(Box(Events(), registers=MARKED), about)


def test_every_kind_of_record_is_counted_and_named():
    incidents = [{"name": "Blocked fire route", "effectiveFrom": "2026-06-08", "id": "INC-7"}]
    orders = {
        "not_finished_now_whenever_it_began": {"in_all": 9},
        "unfinished_by_priority": {"high": 2, "low": 7},
        "most_urgent_unfinished": [{"place": "Room 7.31", "priority": "high", "seed": 1}],
    }
    got = look(Box(Events([LIFT, *SCREENS]), incidents=incidents, orders=orders))
    assert got["status"] == tb.OK
    assert got["counts"] == {
        "equipment_with_an_outage_not_closed": 4,
        "assets_marked_out_of_service_or_degraded": 1,
        "alarms_not_cleared": 1,
        "alarms_by_priority": {"high": 1},
        "incidents_open": 1,
        "work_orders_not_finished": 9,
        "work_orders_by_priority": {"high": 2, "low": 7},
    }
    # The one lift is not the fourth line, after three screens.
    assert got["equipment_with_an_outage_not_closed"][0]["what"] == "lift, Main"
    assert got["incidents_open"] == [{"what": "Blocked fire route", "since": "2026-06-08"}]
    assert got["work_orders_most_urgent"] == [{"place": "Room 7.31", "priority": "high"}]


def test_a_later_status_record_that_says_otherwise_is_put_beside_the_outage():
    line = look(Box(Events([LIFT])))["equipment_with_an_outage_not_closed"][0]
    assert line["but_the_status_records_say"] == "operational on 2026-08-09: Passenger lift 1"
    after = _outage("lift_Main", "lift", "door fault", "2026-08-10 08:00:00")
    line = look(Box(Events([LIFT, after])))["equipment_with_an_outage_not_closed"][0]
    assert line["since"] == "2026-08-07" and "but_the_status_records_say" not in line


def test_a_list_cut_short_says_how_many_follow():
    incidents = [{"name": f"Incident {i}"} for i in range(9)]
    listed = look(Box(Events(), incidents=incidents))["incidents_open"]
    assert len(listed) == 7 and listed[-1] == "and 3 more, not listed here"


def test_an_assets_newest_status_is_how_it_is():
    marked = look(Box(Events()))["assets_marked_out_of_service_or_degraded"]
    assert [m["what"] for m in marked] == ["Step-free entrance"]


def test_a_source_that_could_not_be_read_is_named_and_not_counted_as_nothing():
    got = look(Box(Events(broken=True)))
    assert got["status"] == tb.OK and "the events log" in got["could_not_be_read"]
    assert "equipment_with_an_outage_not_closed" not in got["counts"]


def test_a_building_that_keeps_none_of_these_records_says_so():
    got = look(Box(None, alarms=(), statuses=(), incidents=None))
    assert got["counts"] == {} and "no record" in got["note"]


def test_a_sensor_fault_is_looked_for_among_recent_episodes_only():
    """BUG-1904: 141,448 old episodes were read to find none of the last day."""
    events = Events()
    asyncio.run(fault_overview._sensor_faults(events, NOW))
    assert events.asked["anomaly:dropout"]["began_after"] == "2026-07-12 09:00:00"


@pytest.mark.parametrize(
    "swept, standing, over",
    [
        (None, {"u-1", "u-4"}, 1),  # seen in the last hours
        (datetime(2026, 8, 11, 8, 30), {"u-1", "u-4"}, 1),
        (datetime(2026, 8, 10, 20, 0), {"u-1", "u-2", "u-4"}, 0),  # no sweep since the evening
    ],
)
def test_a_fault_the_last_sweep_no_longer_saw_is_over(monkeypatch, swept, standing, over):
    """BUG-2061: 101 sensors were broken, 88 of them until the afternoon of the day before."""

    async def _last():
        return swept

    monkeypatch.setattr(fault_overview, "_last_sweep", _last)
    stuck = [
        ("e1", "anomaly:stuck", "u-1", "2026-08-10 08:00:00", "2026-08-11 08:05:00", "open", "{}"),
        ("e2", "anomaly:stuck", "u-2", "2026-08-10 08:00:00", "2026-08-10 19:55:00", "open", "{}"),
        ("e3", "anomaly:stuck", "u-1", "2026-08-10 01:00:00", "2026-08-10 04:00:00", "open", "{}"),
        ("e4", "anomaly:stuck", "u-4", "2026-08-10 01:00:00", None, "open", "{}"),
    ]
    got = asyncio.run(fault_overview._sensor_faults(Events(stuck=stuck), NOW))
    assert {i["uuid"] for i in got.items} == standing and got.over == over and got.as_of == swept


def test_the_sensors_with_a_fault_are_named_with_their_place():
    """FEAT-1939: "which sensors can I not rely on?" was answered with how many there are."""
    stuck = [
        ("e1", "anomaly:stuck", "u-1", "2026-08-09 08:00:00", None, "open", "{}"),
        ("e2", "anomaly:stuck", "u-1", "2026-08-10 08:00:00", None, "open", "{}"),
        ("e3", "anomaly:stuck", "u-9", datetime(2026, 8, 10, 8, 0), None, "open", "{}"),
    ]
    box = Box(Events(stuck=stuck))
    point = SimpleNamespace(label="CO2 sensor 7.31", local="CO2_7.31", at=("b#r",))
    held = SimpleNamespace(
        by_uuid={"u-1": point, "u-2": point},
        places={"b#r": SimpleNamespace(said="Room 7.31")},
        quantities_of=lambda p: frozenset({"co2"}),
    )

    async def _map():
        return held

    box._map = _map
    got = asyncio.run(wrong_now.sensors(box))
    assert got["status"] == tb.OK and got["sensors_with_a_fault_now"] == 2
    assert got["by_quantity"] == {"co2": 1, "another quantity": 1}
    assert {"place": "Room 7.31", "measures": "co2", "sensor": "CO2 sensor 7.31",
            "fault": "stuck on one value", "since": "2026-08-09"} in got["sensors"]  # fmt: skip
    box._events = Events()
    assert asyncio.run(wrong_now.sensors(box))["status"] == tb.NOTHING_MATCHED
    box._events = Events(broken=True)
    assert asyncio.run(wrong_now.sensors(box))["status"] == tb.FAILED


@pytest.mark.parametrize(
    "question, about",
    [
        ("Which sensors are stuck?", "sensors"),
        ("What meters can we not rely on?", "sensors"),
        ("Which faulty temperature sensors are there?", "sensors"),
        ("Is anything wrong with the building?", None),
        ("Which infrastructure components are unavailable now?", None),
        ("Is any equipment out of service?", None),
        ("Why was the equipment out of service last week?", ""),
        ("Which systems are down on floor 3?", ""),
        ("Which rooms have a CO2 sensor?", ""),
        ("Which sensors failed in Room 7.31?", ""),  # that room is looked up
    ],
)
def test_which_questions_begin_with_the_bad_sensors(question, about):
    from orchestrator.services.agent.first_attempt import lookups_known

    known = lookups_known(question, [])
    assert [a.get("about") for t, a in known if t == "what_is_wrong_now"] == (
        [] if about == "" else [about]
    )
