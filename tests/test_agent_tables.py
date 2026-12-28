# -*- coding: utf-8 -*-
"""Questions no single lookup could put: two fields compared, the oldest, the same thing again.

A third set of forty plain questions, asked once on 26 December 2026, was answered well about a
third of the time. The commonest cause was a question the lookups had no way to put ("what stock
do I need to reorder?" was answered "nothing"). Each test pins one cause of that set (BUG-1997 on).
The building here is made up; nothing depends on which one is active.
"""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from orchestrator.services import record_registry as rr
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import closures
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import held, loop
from orchestrator.services.agent import question_notes as qn
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import suitable, tables
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import usual
from tests.building_files import runner
from tests.test_agent_loop import Model, Tools
from tests.test_agent_toolbox import DAY, NOW, Log, Reader, call, fresh_copies, stat  # noqa: F401

pytestmark = pytest.mark.unit

NS = "http://example.org/by#"
O = "http://ontosage.org/capabilities#"


def _stock(n, name, on_hand, least):
    return (
        f'b:S-{n} a o:StockItem ; rdfs:label "{name}" ; o:recordId "S-{n}" ; '
        f'o:recordStatus "active" ; o:quantityOnHand "{on_hand}" ; o:minimumLevel "{least}" .'
    )


TTL = "\n".join(
    [
        f"@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .",
        f"@prefix ref: <https://brickschema.org/schema/Brick/ref#> . @prefix o: <{O}> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        'b:Tower a brick:Building ; rdfs:label "The Tower" .',
        'b:L1 a brick:Floor ; rdfs:label "Level 1" ; brick:isPartOf b:Tower .',
        'b:L2 a brick:Floor ; rdfs:label "Level 2" ; brick:isPartOf b:Tower .',
        'b:Comms_1 a brick:Room ; rdfs:label "Comms Room \u2014 Level 1 (Room 1.9)" ; brick:isPartOf b:L1 .',
        'b:Comms_2 a brick:Room ; rdfs:label "Comms Room \u2014 Level 2 (Room 2.9)" ; brick:isPartOf b:L2 .',
        'b:Store_1 a brick:Room ; rdfs:label "Store" ; brick:isPartOf b:L1 .',
        'b:Store_2 a brick:Room ; rdfs:label "Store" ; brick:isPartOf b:L2 .',
        'b:Room1.1 a brick:Laboratory ; rdfs:label "Room 1.1 \u2014 Laboratory" ; brick:isPartOf b:L1 ; o:roomCapacity "12" .',
        'b:Room2.1 a brick:Office ; rdfs:label "Room 2.1 \u2014 Office" ; brick:isPartOf b:L2 .',
        'b:t11 a brick:Air_Temperature_Sensor ; rdfs:label "T11" ; brick:hasLocation b:Room1.1 ; ref:hasExternalReference b:r1 .',
        'b:t21 a brick:Air_Temperature_Sensor ; rdfs:label "T21" ; brick:hasLocation b:Room2.1 ; ref:hasExternalReference b:r2 .',
        'b:r1 ref:hasTimeseriesId "00000001" ; ref:storedAt b:main_store .',
        'b:r2 ref:hasTimeseriesId "00000002" ; ref:storedAt b:main_store .',
        _stock(1, "Hand soap", "4", "10"),
        _stock(2, "Paper towels", "30", "10"),
        _stock(3, "Lamp tubes", "9", "20"),
        'b:FS-1 a o:FireSafetyAsset ; rdfs:label "Fire evacuation drill - whole building" ; o:recordId "FS-1" ; o:recordStatus "active" ; o:lastTestedOn "2026-06-02" .',
        'b:FS-2 a o:FireSafetyAsset ; rdfs:label "Extinguishers - Level 1" ; o:recordId "FS-2" ; o:recordStatus "active" ; o:lastTestedOn "2026-05-02" .',
        'b:TS-1 a o:TimetabledSession ; rdfs:label "Applied Things" ; o:recordId "TS-1" ; o:recordStatus "active" ; o:heldInSpace b:Room1.1 ; o:sessionDate "2026-08-12" .',
    ]
)


@pytest.fixture(scope="module")
def graph():
    from rdflib import Graph

    g = Graph()
    g.parse(data=TTL, format="turtle")
    return g


@pytest.fixture(autouse=True)
def no_copies():
    tables.forget()
    yield
    tables.forget()


@pytest.fixture
def box(graph):
    def make(reader=None, **kw):
        async def classes():
            return [
                rr.RecordClass(n, label, k, rr._terms_for(n, label, ""))
                for n, label, k in (
                    ("StockItem", "Stock item", 3),
                    ("FireSafetyAsset", "Fire safety asset", 2),
                    ("TimetabledSession", "Timetabled session", 1),
                )
            ]

        return tb.Toolbox(
            sparql=runner(graph),
            reader=reader or Reader(),
            record_classes=classes,
            namespace=NS,
            building_id="by",
            tz="Europe/London",
            now=lambda: NOW,
            **kw,
        )

    return make


def _at(local):
    from orchestrator.services.datasource_registry import derive_point_uuid

    return derive_point_uuid("by", "evt_subject", local)


def _job(room, began, ended=None, status="done", trade="hvac"):
    return {"subject_uuid": _at(room), "start_dt": began, "end_dt": ended, "status": status,
            "attrs": f'{{"trade": "{trade}", "priority": "high"}}'}  # fmt: skip


JOBS = [
    _job("Room1.1", DAY - timedelta(days=40), None, "open"),
    _job("Room1.1", DAY - timedelta(days=20), DAY, "done"),
    _job("Comms_1", DAY - timedelta(days=5), DAY + timedelta(hours=1), "done", "power"),
    _job("Comms_2", DAY, DAY + timedelta(hours=2), "done", "power"),
    _job("Comms_2", DAY, DAY + timedelta(hours=2), "cancelled", "power"),
]


# --- one SELECT over the records ----------------------------------------------------------------


def test_two_fields_of_a_row_are_compared(box):
    """BUG-1997: five lines were below their minimum, and "nothing needs reordering" was said."""
    sql = "SELECT id, name FROM stock_item WHERE quantityOnHand < minimumLevel ORDER BY id"
    got = call(box(), "query_tables", sql=sql)
    assert got["status"] == tb.OK
    assert [r["name"] for r in got["rows"]] == ["Hand soap", "Lamp tubes"]


def test_the_oldest_open_job_is_found_in_the_log(box):
    sql = "SELECT place, started FROM work_order_log WHERE finished = 0 ORDER BY started LIMIT 1"
    got = call(box(events=Log(JOBS)), "query_tables", sql=sql)
    assert got["rows"] == [{"place": "Room 1.1", "started": "2026-07-02 09:00:00"}]
    assert got["the_log_begins"] == "2026-07-02" and got["_series"] == ["events"]


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE stock_item",
        "SELECT 1 FROM stock_item; DELETE FROM stock_item",
        "WITH x AS (SELECT 1) DELETE FROM stock_item",
        "SELECT load_extension('x') FROM stock_item",
        "ATTACH DATABASE 'x' AS y",
        "",
    ],
)
def test_only_one_select_is_run(box, sql):
    got = call(box(), "query_tables", sql=sql)
    assert got["status"] == tb.BAD_ARGUMENTS and not got.get("rows")


def test_a_wrong_table_or_column_is_answered_with_the_right_ones(box):
    no_table = call(box(), "query_tables", sql="SELECT * FROM stock")
    assert no_table["status"] == tb.BAD_ARGUMENTS
    assert {"stock_item", "rooms"} <= set(no_table["tables"])
    no_column = call(box(), "query_tables", sql="SELECT minimum FROM stock_item")
    shown = no_column["tables"]["stock_item"]["columns_with_an_example"]
    assert no_column["status"] == tb.BAD_ARGUMENTS and "minimumLevel" in shown


def test_a_word_no_row_has_is_not_counted_as_none(box):
    """BUG-1998: "how many did we close?" counted the status 'closed' of a log that says 'done'."""
    sql = "SELECT COUNT(*) AS n FROM work_order_log WHERE status = 'closed'"
    got = call(box(events=Log(JOBS)), "query_tables", sql=sql)
    assert got["status"] == tb.BAD_ARGUMENTS
    assert set(got["the_column_holds"]["status"]) == {"done", "open", "cancelled"}


def test_no_row_is_no_proof_that_there_is_none(box):
    got = call(box(), "query_tables", sql="SELECT id FROM stock_item WHERE quantityOnHand > 900")
    assert got["status"] == tb.NOTHING_MATCHED and "before saying" in got["note"]


def test_the_rooms_have_their_kind_and_never_a_type_every_room_has(box):
    got = call(box(), "query_tables", sql="SELECT room, kind, holds_people FROM rooms")
    kinds = {r["room"]: r["kind"] for r in got["rows"]}
    assert kinds["Room 1.1"] == "Laboratory" and kinds["Room 2.1"] == "Office"
    assert "Room" not in kinds.values() and "Space" not in kinds.values()


def test_a_log_that_cannot_be_read_is_a_failed_lookup(box):
    got = call(
        box(events=Log([], ok=False)), "query_tables", sql="SELECT COUNT(*) FROM work_order_log"
    )
    assert got["status"] == tb.FAILED


# --- rooms that are called the same -------------------------------------------------------------


def test_rooms_with_one_name_are_told_apart_and_still_found(box):
    """BUG-2000: six comms rooms on six floors were one room in every count by room."""
    book = asyncio.run(box()._map())
    said = {p.local: p.said for p in book.places.values()}
    assert said["Comms_1"] == "Comms Room, Level 1 (Room 1.9)"
    assert said["Store_2"] == "Store, Floor 2"  # nothing in the label tells it apart
    assert said["Room1.1"] == "Room 1.1"  # only one is called that
    for local in ("Comms_1", "Store_2", "Room1.1"):
        assert book.resolve(said[local]).main.local == local


# --- filters that compare -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "value, kept",
    [
        ({"$lt": "minimumLevel"}, {"S-1", "S-3"}),
        ("< minimumLevel", {"S-1", "S-3"}),
        ("<10", {"S-1", "S-3"}),
        ({"gte": 9, "lt": 30}, {"S-3"}),
        ({"$ne": "4"}, {"S-2", "S-3"}),
        (["4", "30"], {"S-1", "S-2"}),
        ("4", {"S-1"}),
    ],
)
def test_a_filter_may_compare_with_a_value_or_with_another_field(box, value, kept):
    got = call(box(), "query_records", register="Stock item", where={"quantityOnHand": value})
    assert {r["id"] for r in got["rows"]} == kept


def test_a_comparison_that_cannot_be_read_is_refused(box):
    got = call(
        box(), "query_records", register="Stock item", where={"quantityOnHand": {"$near": 4}}
    )
    assert got["status"] == tb.BAD_ARGUMENTS and "query_tables" in got["error"]
    log = call(
        box(events=Log(JOBS)), "query_events", kind="work order", start="2026-08-01",
        end="2026-08-12", where={"priority": {"$near": 4}},
    )  # fmt: skip
    assert log["status"] == tb.BAD_ARGUMENTS


@pytest.mark.parametrize(
    "held_, how, operand, yes",
    [
        ("2026-05-02", "<", "2026-05-03T10:00", True),
        ("2026-05-02", ">", "2026-05-02", False),
        ("1,200", ">", 900, True),
        ("12 pcs", ">=", "12", True),
        ("open", "<", "5", False),  # a word is not less than a figure
        ("", "!=", "open", False),  # an empty field meets nothing
        ("In Progress", "=", "in-progress", True),
        ("Air handling unit", "contains", "%handling%", True),
        ("open", "not in", ["closed", "done"], True),
    ],
)
def test_values_are_compared_as_figures_dates_or_words(held_, how, operand, yes):
    assert reg.passes(held_, how, operand) is yes


# --- closed jobs --------------------------------------------------------------------------------


def test_what_was_closed_in_a_period_is_counted_by_the_day_it_ended(box):
    ask = {"kind": "work order", "start": "2026-08-11", "end": "2026-08-11"}
    got = call(box(events=Log(JOBS)), "query_events", **ask, where={"status": "closed"})
    # Three ended that day, one of them begun that day; the cancelled one was not closed.
    assert got["closed_in_the_period"] == 3 and "started_in_the_period" not in got
    off = call(box(events=Log(JOBS)), "query_events", **ask, where={"status": "cancelled"})
    assert off["started_in_the_period"] == 1 and off["finished_in_the_period"] == 0


def test_a_value_the_log_does_not_hold_is_answered_with_those_it_does(box):
    ask = {"kind": "work order", "start": "2026-08-11", "end": "2026-08-11"}
    got = call(box(events=Log(JOBS)), "query_events", **ask, where={"trade": "electrical"})
    assert set(got["the_log_holds_then"]["trade"]) == {"hvac", "power"}


# --- rooms taught in, and how full a record is --------------------------------------------------


def test_teaching_rooms_are_those_the_timetable_names(box):
    """BUG-2001: no room is typed a teaching room, and one seminar room stood for all of them."""
    t = box()
    assert suitable.TEACHING_RE.search("teaching rooms") and suitable.TEACHING_RE.search(
        "classroom"
    )
    assert not suitable.TEACHING_RE.search("meeting room")
    listed = asyncio.run(t._rooms_listed_as("teaching rooms"))
    assert {cat.local_name(i) for i in listed} == {"Room1.1"}
    assert asyncio.run(t._rooms_listed_as("meeting rooms")) == {}


def test_usual_figures_are_ranked_for_the_rooms_taught_in(box):
    reader = Reader(stats={"00000001": stat(21.0), "00000002": stat(25.0)})
    got = call(
        box(reader), "what_is_usual", quantity="temperature", of="rooms", kind="teaching rooms"
    )
    assert [r["room"] for r in got["rooms"]] == ["Room 1.1"]


def test_rooms_are_ranked_by_how_many_readings_they_have(box):
    reader = Reader(stats={"00000001": stat(21.0, n=700), "00000002": stat(25.0, n=300)})
    ask = {"quantity": "temperature", "statistic": tb._HOW_MANY_READ, "order": "highest first"}
    got = call(box(reader), "rank_places", **ask, start="2026-08-01", end="2026-08-10")
    assert [(r["room"], r["value"]) for r in got["rooms"]] == [("Room 1.1", 700), ("Room 2.1", 300)]
    assert got["unit"] == "readings" and "recommended_range" not in got
    assert call(box(reader), "rank_places", **ask)["status"] == tb.BAD_ARGUMENTS


# --- hints from the rows ------------------------------------------------------------------------


def test_a_row_that_holds_two_words_of_the_question_is_named(box):
    """BUG-2002: the drill is a fire-safety asset, and the register's name says nothing of it."""
    book, _ = asyncio.run(box()._book())
    said = held.rows_saying("When was the last evacuation drill and how long did it take?", book)
    assert len(said) == 1 and "FS-1" in said[0] and "Fire safety asset" in said[0]
    # One word in one row's name is chance; words of how it is asked name nothing.
    assert held.rows_saying("Is the soap any good?", book) == []
    assert held.rows_saying("What is there on each floor of the building?", book) == []


# --- which questions the loop is asked first ----------------------------------------------------


@pytest.mark.parametrize(
    "question, usual_",
    [
        ("What time of day do we use the most electricity?", True),
        ("Which hours of the day are the noisiest?", True),
        ("When is the building busiest?", True),
        ("What time of day was it warmest yesterday?", False),
        ("Which hour of the day was busiest last week?", False),
        ("When is the next fire drill?", False),
        ("When does the building close?", False),
    ],
)
def test_an_hour_of_every_day_is_a_question_about_what_is_usual(question, usual_):
    assert qn.asks_what_is_usual(question) is usual_


@pytest.mark.parametrize(
    "question, cautioned",
    [
        ("Why is the light flickering in the corridor?", True),
        ("What is causing the smell in room 1.1?", True),
        ("Why is it so warm in room 1.1?", False),
        ("Is there a leak in the kitchen?", False),
    ],
)
def test_no_reading_is_the_cause_of_what_no_sensor_records(question, cautioned):
    """BUG-2003: the number of people was given as the cause of a flickering light."""
    assert ("records a flicker" in qn.cautions(question)) is cautioned


@pytest.fixture
def first_on(monkeypatch):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"analytics", "capability", "sensor_data"}))


def test_a_ranking_the_weighing_lane_was_given_is_looked_up(first_on):
    """BUG-2004: "the most complete CO2 data" was weighed until the request timed out."""
    said = "Which rooms have the most complete CO2 data for November?"
    assert fa.wanted("deliberate", "deliberate", said, {})[0]
    # So is a question of which place suits a person: find_rooms orders over several needs, and
    # the weighing lane is what answers when no lookup does (BUG-1796).
    suits = "Which office would be better for someone who needs calm?"
    assert fa.wanted("deliberate", "deliberate", suits, {})[0]
    pending = {"user_context": {"deliberate_pending": {"question": "x"}}}
    assert not fa.wanted("deliberate", "deliberate", said, pending)[0]


def test_the_way_to_a_room_is_no_floor_plan(first_on):
    way = "How do I get to 1.1 from the second floor?"
    assert fa.wanted("floor_plan", "floor_plan", way, {})[0]
    assert not fa.wanted("floor_plan", "floor_plan", "Show me the plan of floor 1", {})[0]


@pytest.mark.parametrize(
    "question, tools",
    [
        ("What are the three things I should spend money on first?", ["what_is_due", "what_is_wrong_now"]),
        ("What should we fix first?", ["what_is_due", "what_is_wrong_now"]),
        ("When was the last evacuation drill and how long did it take?", ["find_record"]),
        ("What should I do in a fire?", []),
    ],
)  # fmt: skip
def test_the_lookups_known_from_the_shape_of_a_question(question, tools):
    assert [name for name, _ in fa.lookups_known(question, [])] == tools


# --- a loose figure -----------------------------------------------------------------------------


def _twice_wrong(third):
    script = [
        {"tool_calls": [{"id": "1", "function": {"name": "read_now", "arguments": "{}"}}]},
        {"content": "It is 21 and 44."},
        {"content": "It is 21 and 45."},
        {"content": third},
    ]
    model, tools = Model(*script), Tools(read_now={"status": tb.OK, "newest": 21})

    def check(text, _steps):
        return "it states 44, which no result above gives" if "4" in text else ""

    return asyncio.run(
        loop.answer("How warm is it?", tools, model, "2026-08-12 10:00 (Wednesday)", check=check)
    )


def test_an_answer_with_one_loose_figure_is_asked_for_without_it():
    """BUG-1999: one figure too many threw the answer away, and the lane took minutes over it."""
    assert _twice_wrong("It is 21.")["answer"] == "It is 21."


def test_it_is_told_so_once_more_and_not_for_ever():
    out = _twice_wrong("It is 21 and 46.")
    assert out["answer"] == "It is 21 and 46." and out["model_calls"] == 4


# --- power, units and size ----------------------------------------------------------------------


def test_the_power_drawn_now_stands_beside_what_a_meter_counted(box, monkeypatch):
    """BUG-2005: "in kilowatts, right now" was answered with the kWh of the last interval."""
    t = box()

    async def measure(place, quantity, *_a):
        power = "power" in quantity
        detail = {
            "newest": 9.5 if power else 13.3,
            "time": "2026-08-12 10:00",
            "_series": [quantity],
        }
        return tb._Read(tb.OK, place, quantity, "kW" if power else "kWh", 1.0, detail)

    monkeypatch.setattr(t, "_measure", measure)
    got = call(t, "read_now", place="the building", quantity="electricity")
    assert got["newest"] == 13.3
    assert got["power_now"] == {"newest": 9.5, "unit": "kW", "time": "2026-08-12 10:00"}
    assert "power_now" not in call(t, "read_now", place="the building", quantity="electric power")


def test_a_room_says_the_unit_of_each_thing_it_measures(box):
    got = call(box(), "find_places", text="Room 1.1")
    assert got["places"][0]["units"] == {"temperature": "\u00b0C"}


def test_floors_are_set_against_their_size(box, monkeypatch):
    from orchestrator.services import building_metrics

    monkeypatch.setattr(
        building_metrics, "_default_area_provider", lambda _b: [(1, 100.0, 3), (2, 50.0, 2)]
    )
    book = asyncio.run(box()._map())
    result = {"unit": "kWh", "floors": [{"floor": "Level 1", "value": 60.0}, {"floor": "Level 2", "value": 40.0}]}  # fmt: skip
    t = box()
    t._for_their_size(result, book.floors())
    assert [f["for_each_m2"] for f in result["floors"]] == [0.6, 0.8]
    assert result["most_for_its_size_first"] == ["Level 2", "Level 1"]
    assert "Level 2 uses the MOST (0.8 kWh" in result["for_their_size"]
    warm = {"unit": "\u00b0C", "floors": [{"floor": "Level 1", "value": 21.0}]}
    t._for_their_size(warm, book.floors())
    assert "area_m2" not in warm["floors"][0]


# --- a closure and the day asked about ----------------------------------------------------------


def test_a_closure_is_not_said_of_a_day_after_it(monkeypatch):
    """BUG-2006: a room for 12 January came with "the building is closed until 4 January"."""

    async def shut(_tools, _a, _b):
        return [{"_whole": True, "to": "2027-01-04 07:00", "why": "", "from": "2026-12-24 18:00"}]

    monkeypatch.setattr(closures, "between", shut)
    tools = SimpleNamespace(_to_local=str, _now=lambda: datetime(2026, 12, 26, 9))
    ask = "Can we have a room for ten?"

    def word(day):
        steps = [{"tool": "find_rooms", "status": "ok", "arguments": {"free_from": day}}]
        return asyncio.run(closures.last_word(tools, ask, "Room 1.1 is free.", steps))

    assert word("2027-01-12T10:00") == ""
    assert "closed until 4 January" in word("2026-12-28T10:00")
    assert closures.change_the_answer("Can I stay in the building overnight?")


def test_the_words_the_day_is_named_in_do_not_reach_the_kind_of_day():
    assert usual._which("weekdays")[0] == "weekdays"


def _sized(*sizes):
    rows = [{"room": f"R{i}", "area_m2": a} for i, a in enumerate(sizes, 1)]
    return {"rooms": (["room", "area_m2"], rows)}


@pytest.mark.parametrize(
    "sql, more",
    [
        ("SELECT room, area_m2 FROM rooms ORDER BY area_m2 DESC LIMIT 1", 2),
        ("SELECT room FROM rooms ORDER BY area_m2 DESC LIMIT 1", 2),
        ("SELECT room FROM rooms r ORDER BY r.area_m2 DESC LIMIT 3", 0),
        ("SELECT room, area_m2 FROM rooms ORDER BY area_m2 LIMIT 1", 0),
        ("SELECT room, area_m2 FROM rooms ORDER BY area_m2 DESC", 0),
    ],
)
def test_the_first_of_several_equal_rows_is_not_the_biggest(sql, more):
    """RM129 was "the largest free room" where every room is drawn with 20 m2."""
    held = _sized(20, 20, 20, 12)
    _cols, rows, _many = tables._run(held, sql)
    got = tables.tied(held, sql, rows)
    assert (got.get("others_equal_to_the_last_row") or {}).get("how_many_more", 0) == more


def test_a_row_that_only_shares_a_word_is_not_named_once_meaning_can_tell():
    """ "During cold and flu season" was told of the cold water tank."""
    drill = reg.Record("x#1", "FireSafetyAsset", "Evacuation drill, whole building", {})
    tank = reg.Record("x#2", "HazardControl", "Cold water tank drill record", {})
    book = reg.Registers()
    book.rows = {"FireSafetyAsset": [drill], "HazardControl": [tank]}
    asked = "When was the last evacuation drill record made?"
    assert len(held.rows_saying(asked, book)) == 2
    [only] = held.rows_saying(asked, book, {drill.id}.__contains__)
    assert "Evacuation drill" in only
    assert held.rows_saying(asked, book, set().__contains__) == []


@pytest.mark.parametrize(
    "power, counted, told", [(12.1, 58.9, 58.9), (50.0, 58.9, 50.0), (12.1, None, 12.1)]
)
def test_power_sensors_that_cover_a_part_are_not_the_building(
    box, monkeypatch, power, counted, told
):
    """12.07 kW was told as the building's use, and its meters had counted 59 kWh in that hour."""
    t = box()

    async def measure(place, quantity, window, *_a):
        is_power = "power" in quantity
        detail = {"newest": power if is_power else 15.5, "time": "2026-08-12 10:00", "_series": []}
        if window:
            detail = {"total": counted, "total_unit": "kWh"} if counted else {}
        return tb._Read(tb.OK, place, quantity, "kW" if is_power else "kWh", 1.0, detail)

    monkeypatch.setattr(t, "_measure", measure)
    got = call(t, "read_now", place="the building", quantity="energy")
    assert got["power_now"]["newest"] == told
    asked = call(t, "read_now", place="the building", quantity="electric power")
    assert (asked.get("by_the_meter") or {}).get("value", power) == told
