# -*- coding: utf-8 -*-
"""When people come, how clean the air is, what the safety systems report, and two more shapes
whose lookup is known (30 December 2026)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

import pytest

from orchestrator.services.agent import arrivals_air_alerts as shapes
from orchestrator.services.agent import closures
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import running, savings, tables
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import wrong_now
from tests.test_agent_toolbox import NOW, Log, box, call, graph  # noqa: F401

pytestmark = pytest.mark.unit

THEN = datetime(2026, 8, 12, 10, 0)


@pytest.mark.parametrize(
    "question, tool, given",
    [
        ("What is the average time people arrive?", "query_events", {"kind": "arrivals"}),
        ("When do most staff come in?", "query_events", {"kind": "arrivals"}),
        ("By what time have half of the people arrived?", "query_events", {"kind": "arrivals"}),
        (
            "Is the time by which half of the people have arrived different on Mondays?",
            "query_events",
            {"kind": "arrivals"},
        ),
        ("What is the typical arrival time?", "query_events", {"kind": "arrivals"}),
        ("Is the arrival pattern different on Mondays?", "query_events", {"kind": "arrivals"}),
        ("Are pollutant levels within safe limits?", "read_now", {"place": "the building"}),
        ("Is there any harmful gas detected on floor 3?", "read_now", {"place": "floor 3"}),
        ("How much indoor pollution is a problem?", "read_now", {"quantity": "air quality"}),
        ("Are there any alerts from the safety system?", "what_is_wrong_now", {}),
        ("Any active fire alarms?", "what_is_wrong_now", {}),
    ],
)
def test_the_lookup_is_known_from_the_question(
    question: str, tool: str, given: Dict[str, Any]
) -> None:
    known = shapes.lookups(question, THEN)
    assert [t for t, _ in known] == [tool]
    assert given.items() <= known[0][1].items()
    assert fa.lookups_known(question, [])[0][0] == tool


@pytest.mark.parametrize(
    "question",
    [
        "What time should I arrive?",
        "When does the delivery arrive?",
        "How many people arrived in Room 7.31 yesterday?",
        "Are indoor pollution trends tracked over weeks or months?",
        "How do pollutants get into the rooms?",
        "What is the noise pollution level now?",
        "Is the pollution in 2.01 high?",
        "When was the last fire alarm test?",
        "What happens if the fire alarm sounds?",
        "How do I get an alert about security?",
        "",
    ],
)
def test_another_question_with_the_same_words_is_left_alone(question: str) -> None:
    assert shapes.lookups(question, THEN) == []


def _came(days_back: int, hour: int, how_many: int) -> Dict[str, Any]:
    at = NOW.replace(hour=hour, minute=0) - timedelta(days=days_back)
    attrs = json.dumps({"count": how_many})
    return {"subject_uuid": "x", "start_dt": at, "end_dt": None, "status": "done", "attrs": attrs}


def test_the_time_of_day_people_come_is_in_the_log(box: Any) -> None:  # noqa: F811
    """It was called not recorded, of a log with a time in every line."""
    log = [_came(d, h, n) for d in (1, 2, 3) for h, n in ((7, 10), (8, 60), (12, 30))]
    days = {"start": "2026-08-08", "end": "2026-08-12"}
    got = call(box(events=Log(log)), "query_events", kind="arrivals", **days)["time_of_day"]
    first = got["busiest_hours"][0]
    assert first["percent_of_all"] == 60
    assert first["hour"].startswith(got["half_had_come_by"][:2])
    middle, average = (int(got[k][:2]) for k in ("half_had_come_by", "average_time"))
    assert average == middle + 1  # 60 of 100 at eight, 30 at noon: a little after nine


def test_the_morning_and_each_day_of_the_week_have_their_own_figures() -> None:
    """ "When do most people get here in the morning?" was told the average, after eleven, and "is
    it different on Mondays?" that the building is closed."""
    monday, tuesday = "2026-08-10", "2026-08-11"
    log = [(f"{monday} 09:10:00", 50), (f"{monday} 13:00:00", 40)]
    log += [(f"{tuesday} 08:20:00", 40), (f"{tuesday} 13:00:00", 30)]
    got = tb._times_of_day(log)["time_of_day"]
    assert list(got)[0] == "busiest_hour_of_the_morning"
    assert got["busiest_hour_of_the_morning"]["hour"] == "09:00 to 10:00"
    assert got["busiest_hours"][0]["hour"] == "13:00 to 14:00"
    assert "not the time at which most come" in got["average_time_is"]
    by_day = got["by_day_of_the_week"]
    assert by_day["Monday"] == {"half_had_come_by": "09:10", "people_a_day": 90, "days": 1}
    assert by_day["Tuesday"]["half_had_come_by"] == "08:20"


def test_a_row_of_the_arrivals_is_a_count_and_not_one_arrival(box: Any) -> None:  # noqa: F811
    """62 arrivals were told of a Monday on which 4,172 people came."""
    cols = ["started", "door", "count"]
    rows = [{"started": f"2026-08-1{d} 08:00", "door": "main", "count": 40} for d in (0, 1)]
    held = {"arrivals_log": (cols, rows)}
    for sql in ("SELECT door, COUNT(*) AS arrivals FROM arrivals_log GROUP BY door",):
        why = tables.rows_that_count(sql, held)
        assert "2 rows hold 80" in why and 'SUM("count")' in why
    for sql in (
        'SELECT door, SUM("count") FROM arrivals_log GROUP BY door',
        "SELECT SUM(a.count), COUNT(*) FROM arrivals_log a",
        "SELECT COUNT(DISTINCT door) FROM arrivals_log",
        "SELECT started FROM arrivals_log",
    ):
        assert tables.rows_that_count(sql, held) == ""
    jobs = {"work_order_log": (["trade"], [{"trade": "hvac"}])}
    assert tables.rows_that_count("SELECT COUNT(*) FROM work_order_log", jobs) == ""

    log = [_came(d, h, n) for d in (1, 2) for h, n in ((8, 60), (12, 30))]
    days = {"start": "2026-08-08", "end": "2026-08-12"}
    got = call(box(events=Log(log)), "query_events", kind="arrivals", count_by="status", **days)
    assert got["arrivals"] == 180 and list(got["counts"].values()) == [180]


def test_a_few_arrivals_or_one_day_say_nothing_of_the_usual_time() -> None:
    assert tb._times_of_day([("2026-08-10 08:00:00", 5), ("2026-08-11 08:00:00", 5)]) == {}
    assert tb._times_of_day([("2026-08-10 08:00:00", 500)]) == {}


@pytest.mark.parametrize("period", [None, {"start": "2026-08-12", "end": "2026-08-12"}])
def test_a_log_asked_without_a_period_is_read_and_says_which(
    box: Any, period: Optional[Dict[str, str]]  # noqa: F811
) -> None:
    """The call was refused, and the lane behind it told that everybody arrives at 0.00."""
    got = call(box(events=Log([_came(0, 8, 30)])), "query_events", kind="arrivals", **period or {})
    assert got["status"] == tb.OK and got["arrivals"] == 30
    assert ("period_taken" in got) is (period is None)


@pytest.mark.parametrize(
    "question, what",
    [
        ("What is the current HVAC status?", "HVAC"),
        ("What's the status of the boilers?", "boilers"),
        ("Show me the ventilation system status on floor 2", "ventilation floor 2"),
        ("How is the status of our heat pump now?", "heat pump"),
        ("What's the status of the lifts?", "lifts"),
        ("What is the current status of the goods lift?", "goods lift"),
    ],
)
def test_the_status_of_a_machine_is_whether_it_runs_and_what_is_wrong(
    question: str, what: str
) -> None:
    assert running.asked(question) == what
    assert [t for t, _ in running.lookups(question)] == ["is_it_running", "what_is_wrong_now"]


@pytest.mark.parametrize(
    "question",
    ["What was the HVAC status last week?", "What is the status of work order 12?", "HVAC?"],
)
def test_another_status_is_another_question(question: str) -> None:
    assert running.asked(question) == ""


@pytest.mark.parametrize(
    "question, bears",
    [
        ("Is the air in the building free of anything harmful?", False),
        ("Any fire or security alarms open at the moment?", False),
        ("By what time have half of the people arrived?", False),
        ("When do most staff usually arrive at the building?", False),
        ("What is the average arrival time?", False),
        ("Is there a free room this afternoon?", True),
        ("Is the building open at the moment?", True),
        ("Can I come in on Saturday?", True),
        ("I arrive at seven, is anybody there?", True),
    ],
)
def test_a_holiday_is_told_where_it_changes_the_answer(question: str, bears: bool) -> None:
    """Three answers of a building that is closed began with the holiday, and one was only that."""
    assert closures.change_the_answer(question) is bears


def _lines() -> Any:
    defect = {"what": "Fire door of the laboratory", "state": "defective"}
    alarm = {"what": "Smoke detector contamination", "priority": "medium", "since": "2026-08-01"}
    return [("a register", defect), ("the alarm log", alarm)]


def test_how_long_an_alarm_has_been_open_is_read_from_the_open_ones() -> None:
    """The question after "any fire alarms open?" was told that no such record was found."""
    asked = "How long has the oldest fire or security alarm been open?"
    assert shapes.lookups(asked, THEN)[0][0] == "what_is_wrong_now"
    assert "fire" in shapes.lookups(asked, THEN)[0][1]["about"]
    assert shapes.lookups("How long has the oldest alarm been active?", THEN) == [
        ("what_is_wrong_now", {})
    ]
    assert shapes.lookups("How long do alarms usually stay open?", THEN) == []
    assert shapes.lookups("How long was the fire alarm on last week?", THEN) == []


def test_open_alarms_stand_first_for_a_question_on_alarms() -> None:
    """Two of them stood fifth and sixth of fourteen lines, and "none is open" was the answer."""
    out = {"counts": {"closed_now": "the whole building", "alarms_not_cleared": 8}}
    got = wrong_now._narrowed("fire, smoke", out, _lines(), question="Any fire alarms open?")
    assert got["open_in_the_alarm_log"] == 1
    assert [x["from"] for x in got["wrong_now"]] == ["the alarm log", "a register"]
    assert got["wrong_in_the_whole_building"] == {"alarms_not_cleared": 8}
    other = wrong_now._narrowed("fire, smoke", out, _lines(), question="What is wrong with fire?")
    assert "open_in_the_alarm_log" not in other


def test_the_most_cost_effective_upgrades_are_the_open_ones_by_payback() -> None:
    """One that was done a year before was recommended."""
    tool, given = savings.lookups("Can the system recommend the most cost-effective upgrades?")[0]
    assert tool == "query_records" and given["sort_by"] == "payback"
    assert given["where"]["status"] == list(savings.STILL_OPEN)
