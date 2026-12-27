# -*- coding: utf-8 -*-
"""What people ask of a building on an ordinary day, and the lookups that were missing for it.

Forty plain questions nobody had tuned for were asked on 26 December 2026, and about half were
answered well. Each test here pins one cause (BUG-1979 to BUG-1990). The graph is the small one of
``test_agent_toolbox``; nothing depends on which building is active.
"""

import asyncio
from datetime import datetime, timedelta

import pytest

from orchestrator.services.agent import about, closures, complete
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import held, measured
from orchestrator.services.agent import question_notes as qn
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import usual
from orchestrator.services.agent.readings import Bucket
from tests.test_agent_toolbox import (  # noqa: F401  (fixtures)
    DAY,
    NOW,
    NS,
    TTL,
    WINDOW,
    Log,
    Reader,
    box,
    call,
    fresh_copies,
    graph,
    stat,
)

pytestmark = pytest.mark.unit


# --- what is usual ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "said, kind, weekdays",
    [
        ("Wednesday", "one weekday", [2]),
        ("a normal Wednesday", "one weekday", [2]),
        ("weekdays", "weekdays", [0, 1, 2, 3, 4]),
        ("weekends", "weekends", [5, 6]),
        ("every day", "every day", list(range(7))),
        ("", "every day", list(range(7))),
    ],
)
def test_the_kind_of_day_is_read_from_the_words(said, kind, weekdays):
    assert usual._which(said) == (kind, weekdays)


def test_what_is_usual_is_not_read_from_one_day(box):  # noqa: F811
    """BUG-1979: "on a normal Wednesday" was answered from the Wednesday before Christmas."""
    reader = Reader(stats={"00000001": stat(22.0), "00000003": stat(24.0)})
    got = call(box(reader), "what_is_usual", quantity="temperature", days="Wednesday")
    assert got["status"] == tb.OK and len(got["days"]) == 4
    assert all(datetime.fromisoformat(d).weekday() == 2 for d in got["days"])
    assert [r["room"] for r in got["rooms"]] == ["Room 7.32", "Room 7.31"]
    assert "last 4 such days" in got["usual_is"]
    low = call(box(reader), "what_is_usual", quantity="temperature", days="Wednesday", lowest=True)
    assert low["rooms"][0]["room"] == "Room 7.31"


@pytest.mark.parametrize(
    "said, is_usual",
    [
        ("Which labs are busiest on a normal Wednesday?", True),
        ("How long do plumbing jobs usually take?", True),
        ("Is it warm at weekends?", True),
        ("What was the temperature on Wednesday?", False),
        ("What is the average temperature of room 7.31 today?", False),
        ("Is this a normal reading?", False),
    ],
)
def test_a_kind_of_day_is_not_given_a_date(said, is_usual):
    assert qn.asks_what_is_usual(said) is is_usual
    assert ("what is usual" in qn.cautions(said)) is is_usual
    if "Wednesday" in said:
        assert bool(qn.dates_named(said, datetime(2026, 8, 12, 10))) is not is_usual


def test_a_day_the_building_was_closed_is_no_usual_day(box, monkeypatch):  # noqa: F811
    shut = {"closed": "the whole building", "from": "2026-08-05 00:00", "to": "2026-08-06 00:00",
            "_whole": True, "_floor": None}  # fmt: skip

    async def between(_tools, _start, _end):
        return [shut]

    monkeypatch.setattr(closures, "between", between)
    reader = Reader(stats={"00000001": stat(22.0)})
    got = call(box(reader), "what_is_usual", quantity="temperature", days="Wednesday")
    assert "2026-08-05" not in got["days"] and len(got["days"]) == 4
    assert got["days_passed_over_because_the_building_was_closed"] == ["2026-08-05"]


def test_a_place_has_its_usual_hours_and_a_night_runs_into_the_next_day(box):  # noqa: F811
    reader = Reader(
        stats={"00000001": stat(22.0)},
        buckets={"00000001": [Bucket(i, 6, 20.0 + i) for i in range(5)]},
    )
    ask = {"quantity": "temperature", "days": "weekdays", "place": "Room 7.31"}
    got = call(box(reader), "what_is_usual", **ask)
    assert got["usual"] == 22.0 and got["highest_hour"] == "04:00" and got["lowest_hour"] == "00:00"
    night = call(box(reader), "what_is_usual", from_time="22:00", to_time="06:00", **ask)
    assert night["hours"] == "22:00 to 06:00" and night["highest_hour"] == "02:00"


def test_a_question_for_the_time_of_day_is_answered_by_the_hours(box):  # noqa: F811
    """ "When does the building use the least power?" came out as the lowest of seven days."""
    reader = Reader(
        stats={"00000001": stat(22.0)},
        buckets={"00000001": [Bucket(i, 6, 20.0 + i) for i in range(5)]},
    )
    ask = {"quantity": "temperature", "days": "every day", "place": "Room 7.31"}
    tools = box(reader)
    tools.question = "When is Room 7.31 the coldest?"
    got = call(tools, "what_is_usual", **ask)
    assert got["lowest_hour"] == "00:00" and "lowest_hour" in got["asked_for"]
    assert not {"lowest_day", "highest_day", "each_day"} & set(got)
    tools.question = "What is usual in Room 7.31?"
    assert "each_day" in call(tools, "what_is_usual", **ask)


def test_a_kind_of_room_that_does_not_exist_is_said(box):  # noqa: F811
    got = call(
        box(Reader()), "what_is_usual", quantity="temperature", days="weekdays", kind="sauna"
    )
    assert got["status"] == tb.NOTHING_MATCHED and "sauna" in got["note"]


# --- the building itself ------------------------------------------------------------------------


def test_the_building_gives_its_own_facts_and_what_can_be_counted(monkeypatch):
    """BUG-1980: "how big is this building?" was answered with "which building do you mean?"."""
    from rdflib import Graph

    from orchestrator.services import building_metrics
    from tests.building_files import runner

    g = Graph()
    more = 'b:Tower o:area "4,200 sq m" ; o:yearBuilt "1998" ; o:epcRating "UNKNOWN" .'
    g.parse(data=TTL + more, format="turtle")
    monkeypatch.setattr(
        building_metrics, "_default_area_provider", lambda _b: [(7, 900.4, 3)], raising=True
    )

    async def none():
        return []

    held_box = tb.Toolbox(sparql=runner(g), reader=Reader(), record_classes=none, namespace=NS,
                          building_id="bx", tz="Europe/London", now=lambda: NOW)  # fmt: skip
    got = call(held_box, "about_this_building")
    assert got["recorded"]["area"] == "4,200 sq m" and got["recorded"]["year built"] == "1998"
    assert "epc rating" not in got["recorded"]  # "UNKNOWN" is no fact
    assert got["counted_here"]["rooms"] == 3
    assert got["counted_here"]["area_of_the_rooms_drawn_on_the_floor_plans_m2"]["in_all"] == 900
    assert about._in_words("http://x#buildingArea") == "area"


@pytest.mark.parametrize(
    "said, asks",
    [
        ("How big is this building?", True),
        ("How many floors does it have?", True),
        ("How many floors have toilets?", False),
        ("Who owns the building?", True),
        ("How old is the boiler?", False),
        ("How big is room 7.31?", False),
    ],
)
def test_a_question_about_the_building_itself_begins_with_its_facts(said, asks):
    assert (fa.lookups_known(said, []) == [("about_this_building", {})]) is asks


def test_asking_back_what_was_asked_is_sent_back():
    assert "one" in sa.asks_what_was_asked("How big is it?", "Which building do you mean?")
    back = "I'm not sure. Which entrance do you mean?"
    assert "which entrance" in sa.asks_what_was_asked("Which entrance should I use?", back)
    # Another thing asked for is a fair question, and an answer that ends with an offer is one.
    assert not sa.asks_what_was_asked("Which lift is out?", "Which floor are you on?")
    assert not sa.asks_what_was_asked("Which entrance is open?", "The main entrance is open.")


# --- what is held -------------------------------------------------------------------------------


def test_the_registers_a_question_fits_are_named_with_their_fields(box):  # noqa: F811
    """BUG-1981: "are we over budget?" got "no source holds a budget", with a register of it."""
    told = asyncio.run(held.in_words(box(), "Which turnstiles were tested?"))
    assert "Door hardware" in told and "lastTestedOn" in told and "recordOwner" not in told
    assert asyncio.run(held.in_words(box(), "Is it raining?")) == ""


def test_a_register_is_found_by_the_first_word_of_its_title():
    titles = {"RiskAssessment": "Risk assessment", "RoomResource": "Room resource"}
    assert held._by_first_word("Which risks should I worry about?", titles) == ["RiskAssessment"]
    assert held._by_first_word("Which rooms are free?", titles) == []


# --- registers ----------------------------------------------------------------------------------


def _incidents():
    def one(n, category, begun, done=""):
        fields = {"incidentCategory": category, "effectiveFrom": begun}
        fields.update({"completedDate": done} if done else {})
        return reg.Record(f"x#{n}", "Incident", f"Incident {n}", fields)

    return [
        one(1, "injury", "2026-09-09", "2026-09-16"),
        one(2, "near miss", "2026-09-18"),
        one(3, "near miss", "2026-09-24", "2026-09-25"),
        one(4, "service failure", "2026-10-02"),
    ]


def test_date_is_any_date_and_not_the_only_field_with_the_word_in_it():
    """BUG-1982: the two incidents still open have no completedDate and were not counted."""
    rows = _incidents()
    assert reg.Registers.date_field(rows, "date") == "effectiveFrom"
    assert reg.Registers.date_field(rows, "completed date") == "completedDate"
    assert reg.Registers.field_named(rows, "type") == "incidentCategory"
    assert reg.Registers.field_named(rows, "colour") == ""


def test_a_period_is_not_applied_to_a_date_that_open_records_lack(box):  # noqa: F811
    """The model named completedDate itself, and got the finished two of four as all of them."""
    rows, held_box, notes = _incidents(), box(), []
    held_box.question = "How many incidents have there been since September?"
    of = reg.Registers
    assert held_box._date_that_all_have(of, rows, "completedDate", notes) == "effectiveFrom"
    assert "2 of the 4 rows" in notes[0]
    held_box.question = "Which incidents were completed in September?"
    assert held_box._date_that_all_have(of, rows, "completedDate", []) == "completedDate"


# --- the live log -------------------------------------------------------------------------------


def _jobs():
    from orchestrator.services.datasource_registry import derive_point_uuid

    at = {n: derive_point_uuid("bx", "evt_subject", n) for n in ("Room7.31", "Room7.32")}

    def job(room, hours, status="done", trade="plumbing"):
        return {
            "subject_uuid": at[room],
            "start_dt": DAY,
            "end_dt": DAY + timedelta(hours=hours) if hours else None,
            "status": status,
            "attrs": {"trade": trade, "priority": "high"},
        }

    return [
        job("Room7.31", 10),
        job("Room7.31", 20),
        job("Room7.32", 60),
        job("Room7.32", 0, "open"),
        job("Room7.32", 0, "assigned"),
        job("Room7.31", 0, "open"),
        job("Room7.31", 5, "done", "electrical"),
    ]


def test_the_log_says_how_long_the_finished_ones_took(box):  # noqa: F811
    """BUG-1983: "how long do plumbing jobs take?" got "not recorded"."""
    ask = {"kind": "work order", "where": {"trade": "plumbing"}, **WINDOW}
    got = call(box(events=Log(_jobs())), "query_events", **ask)
    assert got["how_long_the_finished_ones_took"] == {
        "finished": 3, "median_hours": 20.0, "shortest_hours": 10.0, "longest_hours": 60.0,
    }  # fmt: skip
    few = call(box(events=Log(_jobs()[:2])), "query_events", **ask)
    assert "how_long_the_finished_ones_took" not in few  # two are no usual


def test_the_log_counts_by_room_and_names_every_room_with_open_ones(box):  # noqa: F811
    """BUG-1984: of sixty open jobs in fifty-one rooms, five rooms were named."""
    ask = {"kind": "work order", "count_by": "room", **WINDOW}
    got = call(box(events=Log(_jobs())), "query_events", **ask)
    assert got["counts"] == {"room 7.31": 4, "room 7.32": 3} or got["counts"] == {
        "Room 7.31": 4,
        "Room 7.32": 3,
    }
    assert got["unfinished_by_room"] == {"Room 7.32": 2, "Room 7.31": 1}
    one = call(box(events=Log(_jobs())), "query_events", kind="work order",
               where={"room": "7.32"}, **WINDOW)  # fmt: skip
    assert one["started_in_the_period"] == 3
    floor = call(box(events=Log(_jobs())), "query_events", kind="work order",
                 where={"floor": "7"}, **WINDOW)  # fmt: skip
    assert floor["started_in_the_period"] == 7


# --- rooms with sensors -------------------------------------------------------------------------


@pytest.fixture
def typed_box(graph):  # noqa: F811
    from rdflib import Graph

    from tests.building_files import runner

    g = Graph()
    typed = " ".join(f"b:{n} a brick:Sensor ." for n in ("t31", "t31b", "t32", "t33", "o31"))
    g.parse(data=TTL + typed, format="turtle")

    async def none():
        return []

    return tb.Toolbox(sparql=runner(g), reader=Reader(), record_classes=none, namespace=NS,
                      building_id="bx", tz="Europe/London", now=lambda: NOW)  # fmt: skip


def test_the_rooms_with_a_sensor_are_all_there_in_few_words(typed_box):
    """BUG-1985: 234 rooms have a CO2 sensor, and the first eighty were given as all of them."""
    got = call(typed_box, "find_places", text="temperature sensors")
    assert got["rooms_by_floor"] == {"floor 7": "all 3 rooms"}
    some = call(typed_box, "find_places", text="occupancy sensors")
    assert some["rooms_by_floor"] == {"floor 7": "1 of 3 rooms: 7.31"}


def test_rooms_with_both_sensors_are_those_with_each_of_them(typed_box):
    got = call(typed_box, "find_places", text="rooms with a temperature and an occupancy sensor")
    assert got["matched"] == 1 and got["rooms_by_floor"] == {"floor 7": "1 of 3 rooms: 7.31"}
    assert sorted(got["rooms_with_one_of_them"].values()) == [1, 3]


@pytest.mark.parametrize(
    "said, begun",
    [
        ("Which rooms have both a CO2 sensor and an occupancy sensor?",
         {"text": "both a CO2 sensor and an occupancy sensor"}),
        ("Which rooms have CO2 sensors on floor 5?", {"text": "CO2 sensors", "floor": "floor 5"}),
        ("Which rooms have no working sensors?", None),
        ("Which rooms have a projector?", None),
    ],
)  # fmt: skip
def test_rooms_with_a_sensor_are_looked_up_as_that(said, begun):
    got = fa.lookups_known(said, [])
    assert got == ([("find_places", begun)] if begun else got) and bool(begun) is (
        bool(got) and got[0][0] == "find_places"
    )


# --- how often it is recorded -------------------------------------------------------------------


def test_how_often_a_quantity_is_recorded_is_measured(typed_box):
    """BUG-1986: "how often is temperature recorded?" got "every hour", from hourly averages."""
    typed_box._reader = Reader(
        beside=(NOW, None),
        buckets={"00000001": [Bucket(i, n, 21.0) for i, n in enumerate((2, 6, 6, 6, 1))]},
    )
    typed_box.question = "How often is temperature recorded?"
    got = call(typed_box, "what_is_measured", about="temperature")
    assert got["quantities"][0]["a_reading_is_stored"] == "about every 10 minutes"
    typed_box.question = "What data do you have?"
    plain = call(typed_box, "what_is_measured", about="temperature")
    assert "a_reading_is_stored" not in plain["quantities"][0]
    assert measured._HOW_OFTEN_RE.search("at what interval is CO2 stored?")


@pytest.mark.parametrize(
    "said, of",
    [
        ("How often is temperature recorded?", "temperature"),
        ("how often are the CO2 levels measured", "CO2"),
        ("How often is my office cleaned?", None),
    ],
)
def test_how_often_it_is_recorded_begins_with_what_is_measured(said, of):
    begun = fa.lookups_known(said, [])
    assert begun == ([("what_is_measured", {"about": of})] if of else [])


# --- the answer ---------------------------------------------------------------------------------


def _read(total, covers=""):
    result = {"status": "ok", "total": total, **({"total_covers": covers} if covers else {})}
    return [{"tool": "read_period", "status": "ok", "arguments": {}, "result": result}]


def test_the_total_of_a_part_is_not_given_as_the_total_of_the_period():
    """BUG-1987: the electricity of 29 % of November, called November's."""
    part = _read(16295.4, "29% of the period; the rest has no reading")
    assert "29%" in complete.part_given_as_whole("November used 16,295.4 kWh.", part)
    assert "29%" in complete.part_given_as_whole("November used 16 295 kWh.", part)
    said = "16,295 kWh were recorded, which covers 29 % of November."
    assert complete.part_given_as_whole(said, part) == ""
    assert complete.part_given_as_whole("November used 16,295 kWh.", _read(16295.0)) == ""
    assert complete.part_given_as_whole("There are 40 rooms.", part) == ""


def test_what_a_part_of_a_period_cost_is_not_given_as_the_cost_of_the_period():
    part = _read(16295.4, covers="29% of the period; the rest has no reading")
    part[0]["result"]["cost"] = {"amount": 4657.55, "rate": 0.2847}
    assert "29%" in complete.part_given_as_whole("November cost £4,657.55.", part)
    assert complete.part_given_as_whole("The rate is £0.2847.", part) == ""
    said = "£4,657.55, for the 29 % of November that has readings."
    assert complete.part_given_as_whole(said, part) == ""


def test_one_paragraph_is_one_paragraph():
    ask = "Give me a one-paragraph summary of the building."
    assert "one paragraph" in qn.form_asked(ask) and qn.form_asked("Summarise the building") == ""
    assert qn.not_in_the_form(ask, "It is warm.\n- CO2 is low\n- Noise is low")
    assert qn.not_in_the_form(ask, "It is warm.\n\nCO2 is low.")
    assert qn.not_in_the_form(ask, "It is warm. CO2 is low.") == ""
    assert qn.not_in_the_form("Summarise it", "- a\n- b") == ""


def test_boiling_is_how_it_felt_and_saving_is_a_comparison():
    assert "not temperatures of 100" in qn.cautions("It was boiling in there, was it really?")
    assert qn.cautions("Is there a boiling water tap?") == ""
    assert "comparison" in qn.cautions("Did shutting early save any energy?")


def test_a_later_sentence_with_a_figure_of_its_own_is_left_out():
    text = "It was 21.4 °C at 09:00. That is 3.7 above usual. The range is 20 to 26 °C."
    assert sa.without_the_loose(text, ["3.7"]) == (
        "It was 21.4 °C at 09:00. The range is 20 to 26 °C."
    )
    assert sa.without_the_loose(text, ["21.4"]) == ""  # the answer itself
    assert sa.without_the_loose("These are:\n- A 3.7\n- B 4.1", ["3.7"]) == ""  # a short list
    assert sa.without_the_loose("It is 3.7.", ["3.7"]) == ""
    assert sa.without_the_loose("Yes. It is 3.7 above. It was read today.", ["3.7"]) == ""


def test_a_list_loses_one_line_and_says_so():
    listed = "The goals are:\n- less gas\n- less waste\n- half by 2029\n- more solar"
    kept = sa.without_the_loose(listed, ["2029"])
    assert "2029" not in kept and "- more solar" in kept and "One line is left out" in kept
    assert sa.without_the_loose(listed + "\n- all by 2029", ["2029"]) == ""  # two lines
    assert sa.without_the_loose(listed, ["2029", "17"]) == ""  # a figure that is not found
    table = "Goals:\n\n| Goal | By |\n|---|---|\n| gas | 2027 |\n| waste | 2028 |\n| sun | 2029 |"
    kept = sa.without_the_loose(table, ["2029"])
    assert "| sun |" not in kept and "| waste | 2028 |" in kept
    assert sa.without_the_loose(table.replace("| By |", "| By 2029 |"), ["By 2029"]) == ""


def test_the_log_is_named_where_a_register_lists_only_some(box):  # noqa: F811
    told = asyncio.run(held.in_words(box(events=Log([])), "How long do maintenance jobs take?"))
    assert "query_events" in told and "Work order" in told and "rows, with" not in told
    # Without a log the register is what there is.
    alone = asyncio.run(held.in_words(box(), "How long do maintenance jobs take?"))
    assert "query_events" not in alone and "rows, with" in alone


def test_a_log_with_no_register_of_its_name_is_named_too(box):  # noqa: F811
    """BUG-2273: "how many work orders were raised that week?" was told that none are kept."""
    asked = "How many bookings were made for that week?"
    told = asyncio.run(held.in_words(box(events=Log([])), asked))
    assert "- the live log of bookings (query_events)" in told and "count or list them" in told
    assert "query_events" not in asyncio.run(held.in_words(box(), asked))


def test_a_period_still_to_come_has_no_readings_and_says_so(box):  # noqa: F811
    """BUG-1989: "at night" was read for the night to come, and "is not recorded" was the answer."""
    ahead = {"start": "2026-08-12T22:00", "end": "2026-08-13T06:00"}
    got = call(box(Reader()), "rank_places", quantity="temperature", order="highest first", **ahead)
    assert got["status"] == tb.BAD_ARGUMENTS and "what_is_usual" in got["error"]
    sides = [{"place": "Room 7.31", **ahead}, {"place": "Room 7.31", **WINDOW}]
    both = call(box(Reader()), "compare", quantity="temperature", sides=sides)
    assert both["status"] == tb.BAD_ARGUMENTS
    # A period that has begun is read up to now, and a booking may be still to come.
    today = {"start": "2026-08-12T00:00", "end": "2026-08-12T23:59"}
    reader = Reader(stats={"00000001": stat(22.0)})
    assert (
        call(box(reader), "read_period", place="Room 7.31", quantity="temperature", **today)[
            "status"
        ]
        == tb.OK
    )
    booked = call(box(events=Log([])), "query_events", kind="booking", place="Room 7.32", **ahead)
    assert booked["status"] == tb.OK


def test_a_few_days_are_not_given_as_what_is_usual():
    """BUG-1979: beside the right lookup, the answer gave the average of Christmas week."""

    def step(tool, value, **given):
        rows = [{"place": "Room 4.06", "value": value}]
        return {"tool": tool, "status": "ok", "arguments": given, "result": {"rows": rows}}

    asked = "Which computer labs have the most people in them on a normal Wednesday?"
    week = step("rank_places", 13.56, start="2026-12-20T00:00", end="2026-12-26T00:00")
    usual_ones = step("what_is_usual", 21.4, days="Wednesday")
    of_the_week, of_the_kind = "Room 4.06, with 13.56 people.", "Room 4.06, with 21.4 people."
    said = sa.one_period_given_as_usual(asked, of_the_week, [week, usual_ones])
    assert "which you already have" in said
    assert "call what_is_usual" in sa.one_period_given_as_usual(asked, of_the_week, [week])
    assert sa.one_period_given_as_usual(asked, of_the_kind, [week, usual_ones]) == ""
    both = "Room 4.06 has 13.56 people now and 21.4 on a normal Wednesday."
    assert sa.one_period_given_as_usual(asked, both, [week, usual_ones]) == ""
    # A month of days does show it, and a question about one day is answered from that day.
    month = step("rank_places", 13.56, start="2026-11-20T00:00", end="2026-12-20T00:00")
    assert sa.one_period_given_as_usual(asked, of_the_week, [month]) == ""
    assert sa.one_period_given_as_usual("How busy was it?", of_the_week, [week]) == ""


def test_which_rooms_is_answered_with_all_of_them():
    """BUG-1984, BUG-1985: "233 rooms", and five of the rooms with open jobs."""
    floors = {"floor 0": "17 of 21 rooms: all but Fire Exit", "floor 1": "all 13 rooms"}
    sensed = [{"tool": "find_places", "status": "ok", "result": {"rooms_by_floor": floors}}]
    asked = "Which rooms have both a CO2 sensor and an occupancy sensor?"
    added = complete.rooms_left_out(asked, "There are 30 rooms.", sensed)
    assert "- Floor 0: 17 of 21 rooms: all but Fire Exit\n- Floor 1: all 13 rooms" in added
    assert complete.rooms_left_out(asked, "Floor 0: 17; floor 1: all.", sensed) == ""
    assert complete.rooms_left_out("How many rooms have both?", "30 rooms.", sensed) == ""

    held = {"not_finished_now": {"how_many_in_each_room": {"Room 0.19": 2, "Room 3.2": 1}}}
    jobs = [{"tool": "query_events", "status": "no_rows_in_window", "result": held}]
    asked = "Which rooms have open high priority jobs?"
    left = complete.rooms_left_out(asked, "Room 0.19 has two, and Room 3.21 none.", jobs)
    assert left.startswith("All 2 rooms") and "Room 0.19 (2); Room 3.2" in left
    assert complete.rooms_left_out(asked, "Rooms 0.19 (two) and 3.2 (one).", jobs) == ""


@pytest.mark.parametrize(
    "said, chooses",
    [
        ("is there anywhere quiet i can revise after new year", True),
        ("Is there somewhere cool to sit?", True),
        ("Are there any free spaces on floor 2?", True),
        ("How should we cut the heating bill?", False),
    ],
)
def test_a_place_wished_for_is_looked_up_and_not_advised_on(said, chooses):
    assert fa._read_and_not_advised(said) is chooses


def test_a_passed_date_is_not_the_next_one_because_another_row_is_overdue():
    said = "The next due dates are:\n\n* ST-1 - 22 Sep 2026\n\nOther bins are overdue."
    assert "have passed" in qn.next_is_gone(said, ["2026-09-22"], "2026-12-26")
    honest = "The next due dates have all passed:\n\n* ST-1 - 22 Sep 2026"
    assert qn.next_is_gone(honest, ["2026-09-22"], "2026-12-26") == ""


def test_a_line_written_again_and_again_is_kept_once():
    """Asked to name 34 rooms, the model wrote one of them twenty-nine times."""
    lines = ["Open jobs:", "", "1. Room 0.07"] + [f"{n}. Room 0.29" for n in range(2, 31)]
    said = "\n".join(lines)
    assert "over and over" in sa.says_a_line_again_and_again(said)
    assert sa.without_repeated_lines(said).split("\n") == lines[:4]
    fine = "- Room 1: 2\n- Room 2: 2\n\n\n\n\n- Room 3: 2"
    assert sa.says_a_line_again_and_again(fine) == ""


def test_a_kind_of_room_is_compared_and_the_building_is_not_given_for_it(box):  # noqa: F811
    """The building's 821 people were given as those of its computer labs."""
    from orchestrator.services.agent import usual as us

    tools = box()
    tools.question, tools.alone = "Which labs are busiest at night?", True

    def meant(place, of, kind):
        return asyncio.run(us._meant(tools, place, of, kind))

    def days_of(days, *hours):
        return asyncio.run(us._when_meant(tools, days, *(hours or ("", ""))))[0]

    assert meant("the building", "computer lab", "") == ("", "rooms", "computer lab", None)
    assert meant("", "floors", "floor")[:3] == ("", "floors", "")
    assert days_of("weekends") == "every day"
    assert days_of("weekends", "22:00", "06:00") == "every day"
    tools.question = "Which labs are busiest on a normal Wednesday?"
    assert days_of("Wednesday") == "Wednesday"


def test_a_next_date_that_has_gone_by_is_said_to_have_passed():
    """BUG-1990: "the next emptying is on 22 September", said on 26 December."""
    today = "2026-12-26"
    assert "have passed" in qn.next_is_gone("The next one is 2026-09-22.", ["2026-09-22"], today)
    assert not qn.next_is_gone("The next one is 2027-01-05.", ["2027-01-05"], today)
    assert not qn.next_is_gone("It was due on 2026-09-22.", ["2026-09-22"], today)
    assert not qn.next_is_gone("The next one, 2026-09-22, has passed.", ["2026-09-22"], today)
    assert not qn.next_is_gone("It was tested on 2026-09-22.", ["2026-09-22"], today)
    # BUG-2364: "these dates have passed" under an answer that gave none as still to come.
    for said in (
        "The last visit was on 2026-09-22, so nothing is due now.",
        "The last one was 2026-09-01 and the next reading is on 2026-09-22.",
    ):
        assert not qn.next_is_gone(said, ["2026-09-01", "2026-09-22"], today)


def test_emissions_are_read_and_not_looked_for_among_targets():
    assert "read_period" in qn.cautions("How much carbon did we emit in November?")
    assert "read_period" not in qn.cautions("What is our carbon emissions target?")
    assert "read_period" not in qn.cautions("Is the CO2 high in room 7.31?")


@pytest.mark.parametrize(
    "said, lane, ran, sent",
    [
        ("Why does the third floor smell?", "metadata", 3, True),
        ("Why does the third floor smell?", "metadata", 1, False),
        ("Why does the third floor smell?", "", 3, False),
        ("What is the floor area of room 7.31?", "metadata", 3, False),
        ("Which rooms are next to 7.31?", "spatial_query", 3, False),
    ],
)
def test_what_several_lookups_did_not_find_is_said_and_not_guessed_at(said, lane, ran, sent):
    """BUG-1991: a lane blamed the smell on the CO2 sensors."""
    none = "The records I searched do not say why the floor smells."
    attempt = {"accepted": False, "declined_with": none, "established": {"lookups_ran": ran}}
    got = fa._says_what_it_looked_for(said, attempt, lane)
    assert got["accepted"] is sent
    if sent:
        assert got["text"] == none and got["kind"] == {
            "kind": "did_not_answer",
            "established": False,
            "why": got["reason"],
        }
    assert not fa._says_what_it_looked_for(said, {**attempt, "declined_with": ""}, lane)["accepted"]


# --- the closure ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "said, told, last",
    [
        ("Which rooms have open high priority jobs?", False, False),
        ("Which work permits are open?", False, False),
        ("whats the wifi called and how do i get on it", False, False),
        ("How many people can I fit in the biggest teaching room?", False, False),
        ("Can I get a coffee in the building?", False, True),
        ("Is there anywhere quiet I can study?", True, True),
        ("Is the building open today?", True, False),
    ],
)
def test_a_closure_is_said_where_it_changes_the_answer(said, told, last):
    """BUG-1988: the closure came with the wifi's name and a count of high-priority jobs."""
    assert closures.change_the_answer(said) is told
    goes = closures._FOR_THEMSELVES_RE.search(said) and closures._GOES_THERE_RE.search(said)
    assert bool(goes) is last


@pytest.mark.parametrize(
    "question, words",
    [
        ("I need CO2 data for a paper. What have you got?", "for a paper"),
        ("Three figures on water use for the board, please", "for the board"),
        ("How warm is it for the meeting room on floor 2?", ""),
        ("Where is the bin for paper?", ""),
        ("Is there a socket for a projector?", ""),
    ],
)
def test_what_an_answer_is_wanted_for_is_no_thing_in_the_building(question, words):
    """The CO2 of "a paper" was looked for four times, and none was found for recycled paper."""
    note = qn.what_it_is_for(question)
    assert (words in note) if words else note == ""
    assert (note in qn.cautions(question)) or not note


@pytest.mark.parametrize(
    "question, floor",
    [
        ("it's really dry up here on five, my eyes hurt", 5),
        ("Is anyone still up on 3?", 3),
        ("The heating here on three is off", 3),
        ("We checked it here on three occasions", None),
        ("The meeting is on the fifth", None),
        ("Three people work on two projects", None),
    ],
)
def test_a_floor_said_in_short_is_a_floor(question, floor):
    from orchestrator.services import usual_place
    from orchestrator.services.referent_resolver import floor_in_short, names_a_specific_space

    assert floor_in_short(question) == floor
    if floor is not None:
        assert names_a_specific_space(question)
        assert f"floor {floor}" in qn.cautions(question)
        assert not usual_place.unsaid(question.replace("up here", "in here"))


def test_the_floor_is_enough_for_here_and_not_for_my_office():
    from orchestrator.services import usual_place

    assert not usual_place.unsaid("Is it warm in here on the second floor?")
    assert usual_place.unsaid("Is it warm in here?")
    assert usual_place.unsaid("Is my office on the second floor warm?")
    assert usual_place.unsaid("Is this room on the second floor warm?")


def test_designed_to_a_standard_is_no_certificate():
    assert "is no certificate" in qn.cautions("do we have a certificate for that?")
    assert qn.cautions("How green is this building?") == ""


def test_quiet_after_busy_is_about_people():
    asked = "when does it get quiet on a day like that?"
    assert "few people" in qn.quiet_of_people(asked, "people")
    assert qn.quiet_of_people(asked, "noise") == ""
    assert qn.quiet_of_people("when is it quiet, in decibels?", "people") == ""


def test_what_a_floor_holds_is_not_who_is_on_it():
    for said in ("how many people does floor 4 hold", "How many can sit in the lecture theatre?"):
        assert "room for" in qn.cautions(said), said
    assert "room for" not in qn.cautions("How many people are on floor 4?")


@pytest.mark.parametrize(
    "question, place",
    [
        ("Was Room 5.01 used yesterday?", "Room 5.01"),
        ("Was the boardroom in use yesterday?", "the boardroom"),
        ("Did anyone use the seminar room yesterday?", "the seminar room"),
        ("Was the second floor lab empty yesterday?", "the second floor lab"),
    ],
)
def test_whether_a_room_was_used_reads_its_people_and_its_bookings(question, place):
    """BUG-2250: a room eight people had booked and sat in was "not used"."""
    known = fa.lookups_known(question, [])
    assert [name for name, _ in known] == ["query_events", "read_period"]
    assert all(args["place"] == place and args["start"] for _, args in known)
    # The follow-up as typed says no place; said in full it does.
    assert fa.lookups_known("Was it used yesterday?", [], question) == known


@pytest.mark.parametrize(
    "question",
    [
        "Was it used yesterday?",
        "Were any rooms used yesterday?",
        "Which rooms were used yesterday?",
        "Was Room 5.01 used?",
        "Has the water been used up?",
    ],
)
def test_of_no_one_place_or_no_day_nothing_is_read_beforehand(question):
    assert not fa._was_it_used(question)


def test_a_room_measured_by_its_zone_is_counted_and_a_node_id_is_no_area():
    """BUG-2251: a thermostat in the zone of each of 52 rooms was "temperature, in 2 rooms"."""
    from rdflib import Graph

    from tests.building_files import runner

    more = """
b:Zone3 a brick:HVAC_Zone ; brick:hasPart b:Room7.32 , b:Room7.33 .
b:c3 a brick:CO2_Sensor ; rdfs:label "C3" ; brick:hasLocation b:Zone3 ;
     ref:hasExternalReference b:r9 .
b:r9 ref:hasTimeseriesId "00000009" ; ref:storedAt b:main_store .
b:Tower o:area "n97aa69a002664d2abf8cf1f708a3b23fb1" , "18400" .
"""

    async def none():
        return []

    held_box = tb.Toolbox(sparql=runner(Graph().parse(data=TTL + more, format="turtle")),
                          reader=Reader(), record_classes=none, namespace=NS,
                          building_id="bx", tz="Europe/London", now=lambda: NOW)  # fmt: skip
    got = call(held_box, "what_is_measured", about="co2")
    assert (got["quantities"][0]["sensors"], got["quantities"][0]["rooms"]) == (1, 2)
    assert call(held_box, "about_this_building")["recorded"]["area"] == "18400"
