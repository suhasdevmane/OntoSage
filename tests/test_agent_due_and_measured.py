# -*- coding: utf-8 -*-
"""What is to be done and by when, what is measured and since when, and sums worked out here.

Forty everyday questions were asked of the running building. "What needs doing this week?" had
no lookup of its own, "what data do you have, and how far back?" had none either, a spend was
added up by the model (three different sums in three runs), and a car park was called not full
for the one person in the rooms whose names fit "parking".
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime

import pytest

from orchestrator.services import record_registry as rr
from orchestrator.services.agent import complete
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import question_notes
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest
from orchestrator.services.referent_resolver import detect_space_deixis
from tests.building_files import runner
from tests.test_agent_toolbox import Reader

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
NOW = datetime(2026, 8, 12, 9, 0)
TTL = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix o: <http://ontosage.org/capabilities#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:t1 a brick:Sensor . b:o1 a brick:Sensor . b:o2 a brick:Sensor .
b:Tower a brick:Building ; rdfs:label "The Tower" .
b:L7 a brick:Floor ; rdfs:label "Level 7" ; brick:isPartOf b:Tower .
b:Room7.31 a brick:Conference_Room ; rdfs:label "Room 7.31" ; brick:isPartOf b:L7 .
b:Parking a brick:Space ; rdfs:label "Parking area" ; brick:isPartOf b:L7 .
b:t1 a brick:Air_Temperature_Sensor ; rdfs:label "Room 7.31 temperature" ; brick:hasLocation b:Room7.31 ;
  ref:hasExternalReference b:r1 . b:r1 ref:hasTimeseriesId "00000001" ; ref:storedAt b:s .
b:o1 a brick:Occupancy_Count_Sensor ; rdfs:label "L7 people" ; brick:hasLocation b:Parking ;
  ref:hasExternalReference b:r2 . b:r2 ref:hasTimeseriesId "00000002" ; ref:storedAt b:s .
b:o2 a brick:Occupancy_Count_Sensor ; rdfs:label "building parking_free [bays]" ; brick:isPointOf b:Tower ;
  ref:hasExternalReference b:r3 . b:r3 ref:hasTimeseriesId "00000003" ; ref:storedAt b:s .
b:f1 a o:FireSafetyAsset ; rdfs:label "Dry riser" ; o:recordId "F1" ; o:nextTestDue "2026-05-05" ; o:lastTestedOn "2025-05-05" .
b:f2 a o:FireSafetyAsset ; rdfs:label "Extinguishers" ; o:recordId "F2" ; o:nextTestDue "2026-08-14" .
b:f3 a o:FireSafetyAsset ; rdfs:label "Hose reel" ; o:recordId "F3" ; o:nextTestDue "2026-08-01" ; o:lastTestedOn "2026-08-03" .
b:f4 a o:FireSafetyAsset ; rdfs:label "Panel" ; o:recordId "F4" ; o:nextTestDue "2026-09-30" .
b:p1 a o:AssetProfile ; rdfs:label "Air handler" ; o:recordId "P1" ; o:lastVisited "2026-05-16" ; o:inspectionIntervalDays "90" .
b:c1 a o:CostLine ; rdfs:label "Lifts" ; o:recordId "C1" ; o:actualAmount "9000.0" ; o:spendCategory "fixed" ; o:unitRate "2" .
b:c2 a o:CostLine ; rdfs:label "Boilers" ; o:recordId "C2" ; o:actualAmount "24000.0" ; o:spendCategory "fixed" ; o:unitRate "3" .
b:c3 a o:CostLine ; rdfs:label "Callouts" ; o:recordId "C3" ; o:actualAmount "6800.5" ; o:spendCategory "reactive" ; o:unitRate "4" .
"""


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


def call(tool, reader=None, question="", **arguments):
    from rdflib import Graph

    graph = Graph()
    graph.parse(data=TTL, format="turtle")

    async def classes():
        return [
            rr.RecordClass(n, label, 3, rr._terms_for(n, label, ""))
            for n, label in (
                ("FireSafetyAsset", "Fire safety asset"),
                ("AssetProfile", "Asset profile"),
                ("CostLine", "Cost line"),
                *([("BuildingFunction", "Building function")] if "BuildingFunction" in TTL else []),
            )
        ]

    box = tb.Toolbox(
        sparql=runner(graph),
        reader=reader or Reader(),
        record_classes=classes,
        namespace=NS,
        building_id="bx",
        tz="Europe/London",
        now=lambda: NOW,
        question=question,
    )
    return asyncio.run(box.call(tool, arguments))


# ------------------------------------------------------------------ what is due
@pytest.mark.parametrize(
    "question, about",
    [
        ("Which assets are overdue for maintenance?", "maintenance"),
        ("What inspections are due this month?", "inspect"),
        ("Which extinguishers are overdue for their servicing?", "extinguishers servic"),
        ("What fire safety checks are overdue?", "fire safety checks"),
        ("What checks are overdue?", None),
        ("Is anything overdue?", None),
    ],
)
def test_the_kind_of_work_that_is_due_is_what_is_looked_up(question, about):
    (tool, given), *_ = fa.lookups_known(question, [])
    assert tool == "what_is_due" and given.get("about") == about


def test_what_is_overdue_and_what_is_due_soon_over_every_register():
    got = call("what_is_due", days_ahead=7)
    assert got["status"] == tb.OK
    assert (got["overdue_in_all"], got["due_soon_in_all"]) == (1, 2)
    assert {r["what"] for r in got["due_soon"]} == {"Extinguishers", "Air handler"}  # 14 August
    late = {line["register"]: line.get("longest_overdue") for line in got["registers"]}
    # Tested after it was due: done. Its next date was simply not moved on.
    assert [r["what"] for r in late["Fire safety asset"]] == ["Dry riser"]
    # Asked what needs doing next month, the one two weeks late was not named.
    assert "whatever month" in got["what_is_overdue_needs_it_too"]


def test_what_peoples_safety_hangs_on_is_named_apart_from_what_is_latest(monkeypatch):
    """Asked which to deal with first, the thing overdue longest was named: a fan."""
    fan = """b:p2 a o:AssetProfile ; rdfs:label "Extract fan" ; o:recordId "P2" ; o:lastVisited "2026-01-10" ;
 o:inspectionIntervalDays "30" .
"""
    monkeypatch.setattr(sys.modules[__name__], "TTL", TTL + fan)
    got = call("what_is_due", days_ahead=7)
    assert got["the_longest_overdue_of_all"]["what"] == "Extract fan"
    first = got["overdue_and_peoples_safety_hangs_on_it"]
    assert first["in_all"] == 1 and first["longest_overdue_first"][0]["what"] == "Dry riser"


def test_what_a_row_answers_with_yes_is_said_of_it(monkeypatch):
    """A service marked statutory was not among the statutory ones: the word names the field."""
    boiler = """b:p3 a o:AssetProfile ; rdfs:label "Boiler" ; o:recordId "P3" ; o:isStatutory true ;
 o:lastVisited "2026-07-20" ; o:inspectionIntervalDays "30" .
"""
    monkeypatch.setattr(sys.modules[__name__], "TTL", TTL + boiler)
    got = call("what_is_due", days_ahead=30, about="statutory inspection")
    assert [r["what"] for r in got["due_soon"]] == ["Boiler"]


def test_what_is_late_is_said_with_what_is_still_to_come():
    """Of the inspections due in January one was given, and not the one two weeks late."""
    got = call("what_is_due", days_ahead=60, about="fire")
    steps = [{"tool": "what_is_due", "status": "ok", "result": got}]
    told = complete.still_to_be_said("The extinguishers are due on 14 August.", steps)
    assert told.startswith("Overdue already, and still to be done: Dry riser (due ")
    assert not complete.still_to_be_said("The dry riser is overdue.", steps)


def test_one_subject_is_kept_and_a_longer_period_reaches_further():
    got = call("what_is_due", days_ahead=60, about="fire")
    assert [line["register"] for line in got["registers"]] == ["Fire safety asset"]
    assert [r["what"] for r in got["due_soon"]] == ["Extinguishers", "Panel"]
    # A row says "Dry riser" and its register "fire": neither says safety, check or servicing.
    for said in ("fire safety checks", "fire servic"):
        assert call("what_is_due", days_ahead=60, about=said)["overdue_in_all"] == 1
    # Looked up for one subject, what is late about others is counted beside it (BUG-2427).
    of_one = call("what_is_due", days_ahead=60, about="extinguishers")
    assert of_one["overdue_about_other_things"] == 1 and "extinguishers" in of_one["counts_only"]
    assert "overdue_about_other_things" not in call("what_is_due", days_ahead=60)
    none = call("what_is_due", about="plumbing")
    assert none["status"] == tb.NOTHING_MATCHED and "Fire safety asset" in none["note"]
    assert call("what_is_due", days_ahead="soon")["status"] == tb.BAD_ARGUMENTS


@pytest.mark.parametrize(
    "text, tool",
    [
        ("What needs doing this week?", "what_is_due"),
        ("Is anything overdue?", "what_is_due"),
        ("What maintenance is due?", "what_is_due"),
        ("Which assets are overdue for maintenance?", "what_is_due"),
        (
            "How warm is room 7.31, and are there any open faults on that floor?",
            "what_is_wrong_now",
        ),
        ("What faults are open on floor 7?", "what_is_wrong_now"),
        ("Which issues are still outstanding?", "what_is_wrong_now"),
        ("How long has the inspection been overdue?", None),
        ("What is the high CO2 due to?", None),
        ("What data do you have, and how far back does it go?", "what_is_measured"),
        ("What data is recorded for room 7.31?", None),
        ("What did we spend on maintenance this year?", "query_records"),
        # The state of the lift, and then the way.
        ("How do I get to room 7.31 from the main entrance?", "what_is_wrong_now"),
        ("How long do people spend in the building?", None),
        ("How much time do students spend on floor 7?", None),
        ("Is the wifi down on floor 7?", "what_is_wrong_now"),
        ("When will the lift be fixed?", "what_is_wrong_now"),
        ("Was the lift broken last week?", None),
        ("Who do I tell that the tap on floor 7 is dripping?", "find_facility_or_topic"),
    ],
)
def test_the_lookup_a_plain_question_starts_from(text, tool):
    known = fa.lookups_known(text, [])
    assert (known[0][0] if known else None) == tool
    if tool == "find_facility_or_topic":
        assert known[1][1] == {"text": "report a fault"}  # the desk, and not only the tap


def test_the_subject_of_the_question_goes_with_the_lookup():
    data = fa.lookups_known("What air quality data do you have?", [])
    assert data == [("what_is_measured", {"about": "air quality"})]
    data = fa.lookups_known("What data do you have on air quality and how far back is it?", [])
    assert data == [("what_is_measured", {"about": "air quality"})]
    spent = fa.lookups_known("What did we spend on lift maintenance this year?", [])
    assert spent == [
        ("query_records", {"register": "Cost line", "where": {"name": "lift maintenance"}})
    ]


@pytest.mark.parametrize(
    "text, said",
    [
        (
            "Are there any events in January?",
            "the next January is 2027-01 and the last was 2026-01",
        ),
        ("What happened on 5 November?", "the next November is 2027-11 and the last was 2026-11"),
        ("What is due in December?", "December is this month, 2026-12"),
        ("What changed since last Friday?", "the Friday before today was 2026-12-25"),
        ("Is it open on Saturday?", "today is a Saturday"),
        ("Are there events in January 2028?", ""),
        ("May I open the window?", ""),
    ],
)
def test_a_weekday_or_a_month_without_a_year_is_given_its_dates(text, said):
    """BUG-1974: "events in January", asked at the end of December, was read as last January."""
    got = question_notes.dates_named(text, datetime(2026, 12, 26, 0, 30))
    assert (said in got) if said else got == ""


def test_what_an_answer_must_not_claim_is_said_for_its_shape_of_question():
    assert "turns of a corridor" in question_notes.cautions("How do I get to room 7.31?")
    assert "not how many are counted" in question_notes.cautions("How many people work here?")
    assert "rota" in question_notes.cautions("Who is the first aider today?")
    assert question_notes.cautions("How many people are in room 7.31?") == ""


def test_the_people_counted_now_are_not_the_people_who_work_here():
    asked = "How many people work here?"
    assert "belong here" in question_notes.left_out(asked, "There are 23 people in the building.")
    said = "No record gives the number of staff. 23 people are counted now."
    assert question_notes.left_out(asked, said) == ""
    assert question_notes.left_out(asked, "The directory lists 140 staff.") == ""
    assert question_notes.left_out("How many are in now?", "23 people are in now.") == ""
    assert "belong here" in second_attempt.objection_to(
        "There are 23 people in the building.",
        [{"tool": "read_now", "status": tb.OK, "arguments": {}, "result": {"value": 23.0}}],
        asked,
    )


# ------------------------------------------------------------------ what is measured
def test_what_is_measured_and_since_when():
    first = Reader(beside=(None, datetime(2025, 1, 1, 0, 5)))
    got = call("what_is_measured", reader=first)
    line = next(q for q in got["quantities"] if q["quantity"] == "temperature")
    assert line == {
        "quantity": "temperature", "sensors": 1, "rooms": 1, "unit": "°C", "floors": "7",
        "readings_since": "2025-01-01",
    }  # fmt: skip
    assert got["sensors_in_all"] == 3
    only = call("what_is_measured", reader=first, about="temperature")
    assert [q["quantity"] for q in only["quantities"]] == ["temperature"]


# ------------------------------------------------------------------ sums
def test_money_is_added_up_here_and_a_rate_is_not():
    got = call("query_records", register="Cost line", count_by="spendCategory")
    assert got["totals"] == {"actualAmount": 39800.5, "of_rows": 3}
    assert got["totals_by_group"]["fixed"] == {"actualAmount": 33000.0}
    one = call("query_records", register="Cost line", where={"spendCategory": "reactive"})
    assert "totals" not in one
    assert reg.Registers.totals([]) == {}


# ------------------------------------------------------------------ how full a car park is
def test_a_car_park_is_read_from_its_free_bays_and_not_from_people():
    read = Reader(newest={"00000002": Newest(1.0, NOW), "00000003": Newest(4.0, NOW)})
    for place, quantity in (("parking", "occupancy"), ("Parking area", "free spaces")):
        got = call("read_now", reader=read, place=place, quantity=quantity)
        assert (got["value"], got["quantity"]) == (4.0, "parking free"), (place, quantity)
    room = Reader(newest={"00000001": Newest(21.0, NOW)})
    assert call("read_now", reader=room, place="Room 7.31", quantity="temperature")["value"] == 21.0


# ------------------------------------------------------------------ what an answer may say
def test_the_time_it_is_may_be_said():
    """BUG-1975: sent back for the time it was given, the answer lost what the count means."""
    step = {"tool": "read_now", "status": tb.OK, "arguments": {}, "result": {"value": 23.0}}
    said = "At 00:27, 23 people are counted in the building."
    now = "2026-12-26 00:27 (Saturday)"
    assert not second_attempt.bind(said, [step], "How many work here?", now)["unbound_figures"]
    assert second_attempt.bind(said, [step], "How many work here?")["unbound_figures"]


def test_the_two_ends_of_a_day_are_no_figures():
    step = {"tool": "what_is_due", "status": tb.OK, "arguments": {}, "result": {"due": "x"}}
    bound = second_attempt.bind("From 00:00 to 23:59 nothing is due.", [step], "What is due?")
    assert not bound["unbound_figures"]


@pytest.mark.parametrize(
    "answer, held",
    [
        ("There are microwaves on floors 2, 3 and 4.", True),
        ("The kitchens on levels 2-4 have microwaves.", True),
        ("There are microwaves on floors 2, 3 and 6.", False),
    ],
)
def test_a_list_of_floors_the_record_gives_may_be_repeated(answer, held):
    """BUG-1971: the record's own words, "floors 2, 3 and 4", were refused as a figure."""
    result = {"facts": [{"answer": "kitchens on floors 2, 3 and 4 have microwaves"}]}
    step = {"tool": "find_facility_or_topic", "status": tb.OK, "arguments": {}, "result": result}
    bound = second_attempt.bind(answer, [step], "Is there a microwave I can use?")
    assert (not bound["unbound_figures"]) is held


# ------------------------------------------------------------------ who, and which "here"
@pytest.mark.parametrize(
    "text, post",
    [
        ("Who is the first aider today?", True),
        ("Who is the building manager?", True),
        ("Who is in room 7.31 right now?", False),
        ("Who is the person sitting in room 7.31?", False),
        ("Where is the building manager right now?", False),
    ],
)
def test_a_post_with_a_published_contact_is_not_a_person_tracked(monkeypatch, text, post):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"capability"}))
    assert fa.wanted("privacy_refusal", "privacy_refusal", text, {})[0] is post


@pytest.mark.parametrize(
    "text, space",
    [
        ("How many people work here?", None),
        ("Which research groups work here?", None),
        ("Is it too warm to work here?", "here"),
        ("Should I stay here?", "here"),
        ("How many people work in this room?", "this room"),
    ],
)
def test_here_is_the_building_when_others_work_in_it(text, space):
    assert detect_space_deixis(text) == space


@pytest.mark.parametrize(
    "said, phrase",
    [
        ("I start working here on Monday, what do I need to do first?", None),
        ("I'm new here, who do I talk to?", None),
        ("I have worked here for two years, is there a pension?", None),
        ("We both work here, can we share a desk?", None),
        ("Is it safe to stay here?", "here"),
        ("I'm sitting here and it is cold", "here"),
        ("Can I keep working here tonight?", "here"),
    ],
)
def test_where_somebody_is_employed_is_the_building_and_no_room(said, phrase):
    """BUG-2141: a new starter was asked which room they mean by "here"."""
    from orchestrator.services.referent_resolver import detect_space_deixis

    assert detect_space_deixis(said) == phrase


@pytest.mark.parametrize(
    "said, loose",
    [
        ("It began 2026-09-17T13:19:01.", []),
        ("It began 2026\u201109\u201117T13:19:01.", []),  # the dash that does not break
        ("It began 2026-09-17 13:19.", []),
        ("It began 2026-09-17T13:24:01.", ["13:24"]),
    ],
)
def test_a_moment_copied_from_a_row_is_that_moment(said, loose):
    """Its minutes and seconds were read as a time of day, and a list of alarms was sent back
    twice for figures no lookup gave: 106 seconds."""
    rows = [{"id": "ALM-1", "effectiveFrom": "2026-09-17T13:19:01"}]
    step = {"tool": "query_records", "arguments": {}, "result": {"status": "ok", "rows": rows}}
    assert second_attempt.bind(said, [step], "What alarms were there?")["unbound"] == loose


def test_a_moment_is_shown_as_people_write_it():
    said = second_attempt.moments_in_words
    assert said("from 2026-09-17T13:19:01 to 2026-09-18T08:00") == (
        "from 2026-09-17 13:19 to 2026-09-18 08:00"
    )
    assert said("at 2026-09-17T13:19:01Z") == "at 2026-09-17 13:19 UTC"
    assert said("ALM-T13:19 and T12") == "ALM-T13:19 and T12"


def test_rows_marked_as_overdue_come_with_what_is_overdue_by_its_date():
    """Two assets were said to be overdue, because two rows were marked so; the day of others had
    passed in registers that keep no such mark (BUG-959)."""
    got = call("query_records", register="Fire safety asset", where={"status": "overdue"})
    assert got["overdue_by_their_dates"] == {"Fire safety asset": 1}
    assert "what_is_due" in got["read_first"]
    plain = call("query_records", register="Fire safety asset")
    assert "overdue_by_their_dates" not in plain


@pytest.mark.parametrize(
    "question, dates",
    [
        ("Which contracts end in the next year?", "2026-12-27 to 2027-12-27"),
        ("What runs out over the coming quarter?", "2026-12-27 to 2027-03-28"),
        ("What is due in the next two weeks?", "2026-12-27 to 2027-01-10"),
        ("What is planned next year?", "2027-01-01 to 2027-12-31"),
    ],
)
def test_a_period_to_come_begins_today_unless_the_calendar_is_meant(question, dates):
    """A contract that ends in two days was no contract that ends "in the next year"."""
    from datetime import datetime

    from orchestrator.services.agent import question_notes

    assert dates in " ".join(question_notes.spans_named(question, datetime(2026, 12, 27, 8)))


def test_the_coming_years_are_no_one_period():
    from datetime import datetime

    from orchestrator.services.agent import question_notes

    asked = "What will change over the coming years?"
    assert question_notes.spans_named(asked, datetime(2026, 12, 27, 8)) == []


def test_an_overview_of_the_building_says_what_it_is_and_how_it_is_now():
    from orchestrator.services.agent import first_attempt as fa

    of = [t for t, _ in fa.lookups_known("Give me an overview of this building", [])]
    assert of[0] == "about_this_building" and of[-1] == "what_is_wrong_now"
    now = [t for t, _ in fa.lookups_known("How is the building doing today?", [])]
    assert "about_this_building" not in now and now[-1] == "what_is_wrong_now"


@pytest.mark.parametrize(
    "question, tool",
    [
        ("Are the lights on in rooms with nobody in them?", "find_rooms"),
        ("Which empty rooms on floor 2 have the lights on?", "find_rooms"),
        ("Are the lights left on at night in empty rooms?", "what_is_usual"),
    ],
)
def test_lights_in_empty_rooms_are_two_readings_of_every_room(question, tool):
    """One room was read, and "at least one room has its lights on" was the answer."""
    from orchestrator.services.agent import first_attempt as fa

    [(name, asked)] = fa.lookups_known(question, [])
    assert name == tool
    if "floor 2" in question:
        assert asked["floor"] == "floor 2"


def test_a_floor_read_from_one_room_of_many_says_so():
    from orchestrator.services.agent import toolbox as tb

    def read(rooms, unread):
        detail = {"read_as": f"{rooms} rooms, one sensor each", "rooms_without_a_reading": unread}
        return tb._Read(tb.OK, "floor 1", "temperature", detail=detail)

    assert tb._most_rooms_unread(read(1, 19)) == {"rooms_with_a_sensor_and_no_reading": 19}
    assert tb._most_rooms_unread(read(15, 1)) == {}


# ------------------------------------------------------------------ checks that are overdue
def test_the_overdue_checks_are_counted_over_all_the_sensors():
    """BUG-2381: added up a quantity at a time in the answer, and handed on for it."""
    from types import SimpleNamespace

    from orchestrator.services.agent import instruments

    sensors = [SimpleNamespace(iri=n) for n in ("a", "b", "b", "c", "d")]
    checks = {
        "a": {"on": "2025-01-10", "due": "2026-01-10"},
        "b": {"on": "2025-01-10", "due": "2026-01-11"},
        "c": {"on": "2026-01-10", "due": "2027-01-10"},
        "z": {"on": "2020-01-10", "due": "2021-01-10"},
    }
    got = instruments.in_all(sensors, checks, "2026-12-27")
    assert got == {"next_calibration_overdue_in_all": "2 of 3 sensors with a date"}
    assert instruments.in_all(sensors, {"a": {"on": "2025-01-10"}}, "2026-12-27") == {}
    whole = instruments.in_all(None, checks, "2026-12-27")
    assert whole == {"next_calibration_overdue_in_all": "3 of 4 sensors with a date"}


def test_the_quantity_map_is_made_once_for_a_lookup(monkeypatch):
    """BUG-2382: made anew for each sensor, "what do you measure?" held the server for a minute."""
    made = []
    real = tb.Toolbox._known_specs
    monkeypatch.setattr(tb.Toolbox, "_known_specs", lambda self: made.append(1) or real(self))
    first = Reader(beside=(None, datetime(2025, 1, 1, 0, 5)))
    assert call("what_is_measured", reader=first)["sensors_in_all"] == 3
    assert len(made) <= 2  # once for the building's map and once for the units


def test_the_age_of_a_thing_is_not_that_of_the_register_it_is_in(monkeypatch):
    """ "The boiler was installed 27 days ago" was counted from the day the register was issued."""
    rows = "\n".join(
        f'b:bf{n} a o:BuildingFunction ; rdfs:label "Boiler {n}" ; o:recordId "BF-{n}" ; '
        f'o:functionInPlace "yes" ; o:effectiveFrom "2026-07-16" .'
        for n in range(6)
    )
    monkeypatch.setitem(globals(), "TTL", TTL + rows)
    got = call(
        "query_records",
        question="How old is boiler 3?",
        register="Building function",
        where={"id": "BF-3"},
    )
    assert got["matched"] == 1 and got["register_is_dated"] == "2026-07-16"
    assert "effectiveFrom" not in str(got["rows"]) and "so_long_ago" not in got["rows"][0]
