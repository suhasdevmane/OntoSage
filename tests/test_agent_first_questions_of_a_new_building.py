# -*- coding: utf-8 -*-
"""What went wrong when a building was put up from its files alone and asked twenty-eight things.

Harbour House was written as somebody else might write it: feet, Fahrenheit, a flow meter, a boiler,
notes for the maintenance crew, hours that differ on a Saturday. It was asked what its people would
ask, and about half came out right (27 December 2026, BUG-2303 to BUG-2318). Each test is one cause.
The building here is a smaller one of the kind; nothing depends on which building is active.
"""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from orchestrator.services import claim_binder as cb
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import closures
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import judgement, opening, passages
from orchestrator.services.agent import question_notes as qn
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import should_be, together
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent import usual
from orchestrator.services.agent.readings import Bucket, Newest, Stat
from tests.building_files import runner

pytestmark = pytest.mark.unit

NS = "http://example.net/pier#"
HOURS = "Monday to Friday 07:00-19:00, Saturday 08:00-13:00, Sunday closed"
TTL = f"""@prefix q: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> . @prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> . @prefix o: <http://ontosage.org/capabilities#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
q:Pier a brick:Building ; rdfs:label "Pier House" ; o:openingHours "{HOURS}" .
q:G a brick:Floor ; rdfs:label "Ground Floor" ; brick:isPartOf q:Pier .
q:One a brick:Floor ; rdfs:label "Level 1" ; brick:isPartOf q:Pier .
q:Cafe a brick:Cafeteria ; rdfs:label "Pier Cafe" ; brick:isPartOf q:G .
q:Srv a brick:Server_Room, brick:Room ; rdfs:label "Server Room" ; brick:isPartOf q:One .
q:ConfA a brick:Conference_Room, brick:Room ; rdfs:label "Conference Center A" ; brick:isPartOf q:One ;
  brick:area [ brick:value "800"^^xsd:decimal ; brick:hasUnit unit:FT2 ] .
q:ConfB a brick:Conference_Room, brick:Room ; rdfs:label "Conference Center B" ; brick:isPartOf q:One .
q:B1 a brick:Boiler, brick:Equipment ; rdfs:label "Boiler 1" ; brick:hasLocation q:G .
q:p1 a brick:Occupancy_Count_Sensor ; rdfs:label "Cafe people" ; brick:isPointOf q:Cafe ; ref:hasExternalReference q:r1 .
q:p2 a brick:Occupancy_Count_Sensor ; rdfs:label "A people" ; brick:isPointOf q:ConfA ; ref:hasExternalReference q:r2 .
q:t1 a brick:Zone_Air_Temperature_Sensor ; rdfs:label "Server Room temperature" ; brick:isPointOf q:Srv ; brick:hasUnit unit:DEG_F ; ref:hasExternalReference q:r3 .
q:t2 a brick:Zone_Air_Temperature_Sensor ; rdfs:label "A temperature" ; brick:isPointOf q:ConfA ; brick:hasUnit unit:DEG_F ; ref:hasExternalReference q:r4 .
q:t3 a brick:Hot_Water_Supply_Temperature_Sensor ; rdfs:label "Boiler 1 supply temperature" ; brick:isPointOf q:B1 ; brick:hasUnit unit:DEG_F ; ref:hasExternalReference q:r5 .
q:oat a brick:Outside_Air_Temperature_Sensor, brick:Temperature_Sensor ; rdfs:label "Roof temperature" ; brick:isPointOf q:Pier ; brick:hasUnit unit:DEG_F ; ref:hasExternalReference q:r6 .
q:kw a brick:Electric_Power_Sensor ; rdfs:label "Main demand" ; brick:isPointOf q:Pier ; brick:hasUnit unit:KiloW ; ref:hasExternalReference q:r7 .
q:fan a brick:Fan_On_Off_Status, brick:On_Off_Status ; rdfs:label "Supply fan status" ; brick:isPointOf q:B1 ; ref:hasExternalReference q:r8 .
""" + "".join(
    f'q:r{i} ref:hasTimeseriesId "S{i}" ; ref:storedAt q:readings .\n' for i in range(1, 9)
)
#: A Sunday, on which the building is closed.
NOW = datetime(2026, 12, 27, 16, 0)
NOTES = """Notes for the maintenance crew

AHU-1: filters MERV 13, twelve of them. Change every three months. Last changed November 3, 2026.
AHU-2: filters MERV 11, six of them. Last changed August 11, 2026.
Boiler 1: serviced each year. Normal supply temperature is 150 to 165 F on working days.
Server room: keep between 60 and 75 F. If it goes above 80 F call the building office at once.
"""


class Reader:
    """Every series holds its own mean; the people and the fan are what the test says."""

    def __init__(self, means=None, newest_at=None, only_before=None):
        self.means = {"S3": 61.4, "S4": 70.0, "S5": 155.0, "S6": 40.0, **(means or {})}
        self.newest_at, self.only_before = newest_at or NOW, only_before
        self.windows = []

    async def stats(self, points, start, end, above=None):
        self.windows.append((start, end))
        if self.only_before and start >= self.only_before:
            return {}, {}
        out = {}
        for p in points:
            mean = self.means.get(p.uuid, 0.0)
            mean = mean(start) if callable(mean) else mean
            low, high = (0.0, 1.0) if p.uuid == "S8" else (mean, mean)
            n = max(2, int((end - start).total_seconds() // 600) + 1)
            out[p.uuid] = Stat(n, low, high, mean, mean * n, start, start + timedelta(minutes=10 * (n - 1)), 0)  # fmt: skip
        return out, {}

    async def newest(self, points, start, end):
        at = self.newest_at
        return {p.uuid: Newest(self.means.get(p.uuid, 0.0), at) for p in points}, {}

    async def buckets(self, points, start, end, seconds, extremes=False):
        many = int((end - start).total_seconds() // seconds) + 1
        return {p.uuid: [Bucket(i, 6, self._at(p, i)) for i in range(many)] for p in points}, {}

    def _at(self, point, i):
        # The meter follows the hour, the rooms with it, and the roof goes the other way.
        return {"S6": -float(i % 24)}.get(point.uuid, float(i % 24))

    async def reached_at(self, point, value, start, end):
        return None

    async def beside(self, point, start, end):
        return None, None

    async def left_out(self, points, start, end):
        return 0


@pytest.fixture(autouse=True)
def _fresh():
    cat.invalidate()
    opening.invalidate()
    yield
    cat.invalidate()
    opening.invalidate()


@pytest.fixture(scope="module")
def graph():
    from rdflib import Graph

    return Graph().parse(data=TTL, format="turtle")


@pytest.fixture
def box(graph, monkeypatch):
    monkeypatch.setattr(
        should_be, "_read", lambda _b: passages.of_text(NOTES, "mechanical notes"), raising=True
    )

    def make(question="", reader=None):
        async def nothing(_q):
            return []

        made = tb.Toolbox(
            sparql=runner(graph), reader=reader or Reader(), concept_resolve=nothing, namespace=NS,
            building_id="pier", tz="America/New_York", now=lambda: NOW, question=question,
        )  # fmt: skip
        made.alone = True
        return made

    return make


def call(tools, tool, **given):
    return asyncio.run(tools.call(tool, given))


# ---------------------------------------------------------------- which days are meant
def _people(start):
    """Twenty at lunch on a weekday, two on a Saturday and nobody on a Sunday."""
    return {5: 2.0, 6: 0.0}.get((start - timedelta(hours=5)).weekday(), 20.0)


def test_lunchtime_is_not_averaged_with_the_days_the_place_is_shut(box):
    """14.3 people at lunch, of a cafe with about twenty: the weekend was counted in."""
    tools = box("How many people are usually in the cafe at lunchtime?", Reader({"S1": _people}))
    got = call(tools, "what_is_usual", quantity="people", days="weekdays",
               from_time="12:00", to_time="14:00", place="Pier Cafe")  # fmt: skip
    assert got["usual"] == 20.0 and got["days_read"] == 5
    assert {d["weekday"] for d in got["each_day"]} == {"Monday", "Tuesday", "Wednesday",
                                                       "Thursday", "Friday"}  # fmt: skip
    # Every day is meant by "every day" too, as long as the hours are those of an open day.
    assert call(tools, "what_is_usual", quantity="people", days="every day", from_time="12:00",
                to_time="14:00", place="Pier Cafe")["usual"] == 20.0  # fmt: skip
    # The night has no such days, and is read on all of them.
    tools.question = "How many people are in the cafe at night?"
    night = call(tools, "what_is_usual", quantity="people", days="weekdays", from_time="22:00",
                 to_time="06:00", place="Pier Cafe")  # fmt: skip
    assert "every day" in night["usual_is"]


@pytest.mark.parametrize(
    "question, given, read",
    [
        ("How much do we use on a normal Sunday?", "weekends", "Sundays"),
        ("How much do we use on a normal Sunday?", "Sunday", "Sundays"),
        ("How much do we use at weekends?", "weekends", "weekends"),
        ("Is a Sunday quieter than the rest of the week?", "weekdays", "weekdays"),
        ("How much do we use on Mondays and Fridays?", "weekdays", "Mondays, Fridays"),
    ],
)
def test_a_weekday_that_is_named_is_the_one_that_is_read(box, question, given, read):
    """ "A normal Sunday" was read from weekends, and a Saturday was told as a Sunday."""
    got = call(box(question), "what_is_usual", quantity="electric power", days=given)
    assert f"({read})" in got["usual_is"], got["usual_is"]


def test_during_the_day_is_the_hours_it_is_open(box):
    """ "Is Suite 101 stuffy during the day?", asked on a Sunday, was read for that Sunday."""
    asked = "Is Conference Center A warm during the day?"
    assert qn.asks_what_is_usual(asked) and not qn.asks_what_is_usual(asked[:-1] + " today?")
    got = call(box(asked), "what_is_usual", quantity="temperature", days="every day",
               place="Conference Center A")  # fmt: skip
    assert got["hours"] == "07:00 to 19:00" and got["days_read"] == 5
    assert "Saturday" not in {d["weekday"] for d in got["each_day"]}


def test_without_recorded_hours_the_kind_of_day_given_is_kept_for_the_daytime(box, monkeypatch):
    async def unknown(_tools):
        return opening.Hours()

    monkeypatch.setattr(opening, "of_the_building", unknown)
    tools = box("How many people are usually in the cafe at lunchtime?")

    def days(first, last):
        return asyncio.run(usual._when_meant(tools, "weekdays", first, last))[0]

    assert days("12:00", "14:00") == "weekdays" and days("22:00", "06:00") == "every day"


# ---------------------------------------------------------------- the weather
@pytest.mark.parametrize(
    "question, given, read",
    [
        ("Does our electricity use follow the weather?", ("electricity", "temperature"),
         ("electricity", "outside temperature")),
        ("Does our electricity use follow the weather?", ("temperature", "electricity"),
         ("outside temperature", "electricity")),
        ("Do we use more when it is cold outside?", ("electricity", "outside temperature"),
         ("electricity", "outside temperature")),
        ("Does the CO2 follow the temperature in there?", ("co2", "temperature"),
         ("co2", "temperature")),
        ("Does the lab warm up with the weather?", ("temperature", "temperature"),
         ("temperature", "outside temperature")),
    ],
)  # fmt: skip
def test_the_weather_is_read_outside(question, given, read):
    assert together._the_outsides(question, *given) == read


def test_the_meter_and_the_weather_are_compared_with_the_roof_sensor(box):
    """0.99 with the rooms' temperature, where the outside's gave 0.56."""
    tools = box("Does our electricity use follow the weather?")
    got = call(tools, "do_they_move_together", place="the building", quantity="electric power",
               other_quantity="temperature", start="2026-12-14", end="2026-12-18")  # fmt: skip
    assert got["quantities"][1] == "outside temperature" and got["correlation_r"] == -1.0


# ---------------------------------------------------------------- dates as other people write them
def test_a_date_in_the_american_order_is_the_same_date():
    assert cb.dates_in("Last changed November 3, 2026.") == {"2026-11-03"}
    assert cb.dates_in("on 11/15/2026") == {"2026-11-15"}
    assert cb.dates_in("by 11/03/2026") == {"2026-11-03", "2026-03-11"}
    assert cb.dates_in("2026\u201111\u201103 and 3 Nov 2026") == {"2026-11-03"}
    index = cb.build_evidence_index({"sql_result": {"rows": [{"t": "Last changed Nov 3, 2026"}]}})
    assert "2026-11-03" in index.iso_dates


def _step(**result):
    return [{"tool": "search_documents", "arguments": {}, "status": "ok", "result": result}]


def _loose(answer, step, question="q", today="2026-12-27"):
    return sa.bind(answer, step, question, "", today)["unbound"]


def test_what_a_manual_says_of_its_dates_is_not_sent_back():
    """The right answer was refused, and an old lane said that no record is kept."""
    lines = NOTES.splitlines()
    held = _step(passages=[{"text": lines[2]}, {"text": lines[3]}])
    said = "AHU-1's filters were last changed on 3 November 2026 and are due on 3 February 2027."
    assert _loose(said, held) == []
    assert _loose("They were last changed on 5 November 2026.", held)
    # The interval is that of the unit it is written beside.
    assert _loose("AHU-2's are due on 11 November 2026.", held)


def test_a_month_a_record_names_without_a_year_is_the_next_one():
    held = _step(
        text="The last drill was on October 14, 2026. Drills are held in April and October."
    )
    assert _loose("The next fire drill is due in April 2027.", held) == []
    assert _loose("The next fire drill is due in June 2027.", held)
    assert _loose("The next fire drill is due in April 2029.", held)


# ---------------------------------------------------------------- what a reading should be
def test_a_room_for_machines_is_judged_by_its_own_document(box):
    """61.4 °F was "below the recommended safe range", which is the range for people."""
    tools = box("Is the server room at a safe temperature?")
    got = call(tools, "read_now", place="server room", quantity="temperature")
    assert got["value"] == 61.4 and "recommended_range" not in got
    [said] = got["the_buildings_documents_say"]
    assert said["document"] == "mechanical notes" and "60 and 75 F" in said["says"]
    assert "80 F" in said["says"] and "Boiler" not in said["says"]
    # A room for people keeps the range for people, and nobody wrote anything of it.
    got = call(tools, "read_now", place="Conference Center A", quantity="temperature")
    assert "recommended_range" in got and "the_buildings_documents_say" not in got


def test_a_machine_is_judged_by_what_the_notes_say_of_it(box):
    tools = box("Is the boiler running hotter than normal?")
    got = call(tools, "read_now", place="Boiler 1", quantity="supply temperature")
    assert "150 to 165 F" in got["the_buildings_documents_say"][0]["says"]
    tools.question = "What is the boiler's supply temperature?"  # asked for the figure alone
    assert "the_buildings_documents_say" not in call(
        tools, "read_now", place="Boiler 1", quantity="supply temperature"
    )


def test_notes_a_line_for_each_thing_are_cut_at_their_lines():
    [only] = passages.of_text(NOTES, "mechanical notes")
    assert len(only.blocks) == 5 and only.blocks[-1].startswith("Server room")
    # A page of a PDF is one long text with lines that end anywhere, and is cut as before.
    page = "The fan starts at six\nin the morning. It stops\nat seven in the evening\nor later."
    assert len(passages.of_text(page, "x")[0].blocks) == 1


def test_an_order_of_rooms_does_not_put_the_comfort_range_on_a_room_for_machines(box):
    got = call(box("Which room is the coldest?"), "rank_places", quantity="temperature",
               order="lowest first")  # fmt: skip
    assert got["rooms"][0]["room"] == "Server Room"
    assert "Server Room" in got["recommended_range_is_not_for"]


def test_a_floor_that_nobody_named_is_not_searched_alone(box):
    """ "Which room was warmest?" was looked up on one floor, and the warmest was on another."""

    def rooms(question, alone=True, **ask):
        tools = box(question)
        tools.alone = alone
        given = {"quantity": "temperature", "order": "highest first", **ask}
        got = call(tools, "rank_places", **given)
        return [r["room"] for r in got.get("rooms", [])]

    everywhere = rooms("Which room was warmest on 16 December at 14:00?")
    assert everywhere
    asked = "Which room was warmest on 16 December at 14:00?"
    assert rooms(asked, floor="ground floor") == everywhere
    assert rooms("Which room was warmest this week?", floor="floor 0") == everywhere
    # Named, pointed at, or said in a turn before: the floor stands.
    assert rooms("Which room is warmest on the ground floor?", floor="floor 0") != everywhere
    assert rooms("Which room around here is warmest?", floor="floor 0") != everywhere
    assert rooms("Which room is as warm as the Pier Cafe?", floor="floor 0") != everywhere
    assert rooms(asked, alone=False, floor="floor 0") != everywhere


def test_the_lookup_that_is_told_is_the_one_that_was_made(box):
    given = {"quantity": "temperature", "floor": "floor 0"}
    asyncio.run(box("Which room was warmest yesterday?").call("rank_places", given))
    assert "floor" not in given


def test_the_newest_reading_is_compared_when_there_is_none_of_the_last_hour(box):
    """The boiler had "no current reading": the newest one was six hours old."""
    six_hours_ago = NOW - timedelta(hours=6)
    reader = Reader(newest_at=six_hours_ago, only_before=NOW - timedelta(hours=3))
    got = call(box("Is the boiler hotter than normal?", reader), "compare_with_usual",
               place="Boiler 1", quantity="supply temperature")  # fmt: skip
    assert got["status"] == tb.OK and "2026-12-27 05:00" in got["newest_reading_is_of"]
    assert got["to"][:16] == "2026-12-27 05:00"


# ---------------------------------------------------------------- amounts, hours and equal figures
@pytest.mark.parametrize(
    "question, quantity",
    [
        ("How many gallons of water did the building use last week?", "water"),
        ("How much electricity did we use yesterday?", "electricity"),
        ("How many kWh did we use in November?", "electricity"),
        ("How much gas was used by the building last month?", "gas"),
        ("How much power is used by the lab?", ""),
        ("How much electricity do we use on Sundays?", ""),
        ("How much energy did we use last week compared to the week before?", ""),
        ("How many people used the gym last week?", ""),
        ("How much water did we use?", ""),
    ],
)
def test_what_the_building_used_in_a_period_is_read_from_its_meter(question, quantity):
    """The flow meter was named to the model, which said that no meter is recorded."""
    got = fa._used_by_the_building(question)
    assert [a["quantity"] for _t, a in got] == ([quantity] if quantity else [])
    if quantity:
        assert got[0][0] == "read_period" and {"start", "end"} <= set(got[0][1])
        assert fa.lookups_known(question, []) == got


@pytest.mark.parametrize(
    "question, quantity",
    [
        ("How much water is being used by the entire building?", "water"),
        ("How much electricity are we using right now?", "electricity"),
        ("How much power is the building currently using?", "electricity"),
        ("How much water is being used on floor 3?", ""),
        ("How much gas is being used by the boiler?", ""),
    ],
)
def test_what_is_being_used_is_today_so_far_beside_yesterday(question, quantity):
    """The litres of one quarter of an hour were told as those of half an hour."""
    got = fa._used_by_the_building(question)
    assert [a["quantity"] for _t, a in got] == [quantity] * (2 if quantity else 0)
    if quantity:
        (_a, today), (_b, before) = got
        assert today["start"].endswith("T00:00") and today["start"][:10] == today["end"][:10]
        assert before["start"] == before["end"] < today["start"]


def test_how_long_a_machine_ran_is_given_in_hours(box):
    """ "Half of the time", to somebody who asked for the hours; and 84 was refused."""
    tools = box("How many hours did the boiler's fan run last week?", Reader({"S8": 0.5}))
    got = call(tools, "read_period", place="Boiler 1", quantity="fan status", start="2026-12-14",
               end="2026-12-20")  # fmt: skip
    assert (got["hours_on"], got["hours_with_readings"]) == (84.0, 168.0)
    assert judgement.on_or_off(got)


def test_none_is_the_most_when_all_are_the_same(box):
    """ "The Ground Floor had the most people yesterday, with 0.0"."""
    ask = {"quantity": "people", "start": "2026-12-26", "end": "2026-12-26"}
    got = call(box("Which floor had the most people yesterday?"), "rank_places", of="floors", **ask)
    assert "nobody was counted" in got["none_stands_out"]
    busy = Reader({"S1": 3.0})
    got = call(box("Which floor had the most people?", busy), "rank_places", of="floors", **ask)
    assert "none_stands_out" not in got
    got = call(box("Which room had the most people?"), "rank_places", of="rooms", **ask)
    assert "all 2 rooms" in got["none_stands_out"]


class Uneven(Reader):
    """A room with two people through the day on average, and nine at its fullest."""

    async def stats(self, points, start, end, above=None):
        got, failed = await super().stats(points, start, end, above)
        return {
            u: replace(s, mean=2.0, high=9.0) if u == "S1" else s for u, s in got.items()
        }, failed


def test_a_room_with_the_most_people_is_ranked_by_how_many_were_in_it_together(box):
    """BUG-2359: "the rooms with the most people had 3.18 people", an average of day and night."""
    ask = {"of": "rooms", "quantity": "people", "start": "2026-12-26", "end": "2026-12-26"}
    got = call(box("Which rooms had the most people in them?", Uneven()), "rank_places", **ask)
    assert (got["statistic"], got["rooms"][0]["value"]) == ("highest", 9.0)
    got = call(box("Which rooms were busiest?", Uneven()), "rank_places", **ask)
    first = got["rooms"][0]
    assert (got["statistic"], first["value"], first["most_at_one_time"]) == ("average", 2.0, 9.0)
    assert "nights" in got["value_is"]


def test_an_age_is_said_in_hours_and_minutes():
    said = tb._age_in_words
    assert said(timedelta(minutes=393.8)) == "6 hours 34 minutes"
    assert said(timedelta(minutes=1)) == "1 minute" and said(timedelta(seconds=9)).startswith(
        "less"
    )
    assert said(timedelta(days=2, hours=1, minutes=5)) == "2 days 1 hour"


# ---------------------------------------------------------------- rooms
def test_a_size_nobody_recorded_is_not_a_room_that_is_too_small(box):
    """ "None of them can accommodate eight people", of a room of 800 square feet."""
    got = call(box("I need a meeting room for eight people"), "find_rooms", seats=8,
               kind="conference room")  # fmt: skip
    assert "do NOT meet" in got["note"]
    assert [(r["room"], r.get("area")) for r in got["rooms_there_are"]] == [
        ("Conference Center A", "800 ft²"), ("Conference Center B", None),
    ]  # fmt: skip


def test_an_area_is_given_in_the_unit_the_model_has_it_in(box):
    got = call(box(), "find_places", text="Conference Center A")
    assert got["places"][0]["area"] == "800 ft²" and "area_m2" not in got["places"][0]


# ---------------------------------------------------------------- days and closures
def test_the_weekend_the_clocks_changed_is_worked_out():
    """It was read as the weekend before the question was asked."""
    now = datetime(2026, 12, 27, 11, 0)
    [us] = qn.clocks_changed("electricity on the weekend when the clocks changed", now, "America/New_York")  # fmt: skip
    assert "back on Sunday 2026-11-01" in us and "2026-10-31 to 2026-11-01" in us
    [uk] = qn.clocks_changed("When do the clocks change next?", now, "Europe/London")
    assert "forward on Sunday 2027-03-28" in uk
    assert "do not change" in qn.clocks_changed("when did the clocks change?", now, "Asia/Tokyo")[0]
    assert qn.clocks_changed("What o'clock does it open?", now, "Europe/London") == []


def test_the_day_a_closure_ends_on_has_its_own_hours(box):
    """2 January 2027 is a Saturday, and was given the hours of Monday to Friday."""
    tools = box()
    new_year = {"to": "2027-01-02 08:00", "_whole": True}
    said = asyncio.run(closures._open_after(tools, new_year))
    assert said == "; Saturday 2027-01-02 is then open 08:00 to 13:00"
    said = asyncio.run(closures._open_after(tools, {"to": "2027-01-03 00:00", "_whole": True}))
    assert "next opens on Monday 2027-01-04 at 07:00" in said


@pytest.mark.parametrize(
    "question, goes",
    [
        ("Can we have food in Conference Center B?", False),
        ("Which filters do I need to order for the air handlers, and how many?", False),
        ("What do we need to do before drilling?", False),
        ("I need a room for six", True),
        ("Can I use the gym?", True),
        ("Where can I park?", True),
    ],
)
def test_the_opening_hours_are_added_for_somebody_who_goes_there(question, goes):
    assert bool(closures._GOES_THERE_RE.search(question)) is goes


# ---------------------------------------------------------------- the second round
def test_what_is_used_is_an_amount_and_not_the_average_power(box):
    """ "36.04 kWh on a normal Sunday": the kilowatts of the demand, called kilowatt hours."""
    tools = box("How much electricity do we use on a normal Sunday?", Reader({"S7": 36.0}))
    got = call(tools, "what_is_usual", quantity="electricity", days="Sunday", place="the building")
    assert got["unit"] == "kWh" and got["usual"] == pytest.approx(864, abs=1)
    assert got["average_rate"] == "36.0 kW" and got["usual_by_hour_is_in"] == "kW"
    rate = call(
        tools, "what_is_usual", quantity="electric power", days="Sunday", place="the building"
    )
    assert (rate["unit"], rate["usual"]) == ("kW", 36.0) and "average_rate" not in rate


def test_the_daily_use_of_a_power_meter_is_in_kilowatt_hours(box):
    """The day the clocks went back has 25 hours, and is not a day with too many readings."""

    class Even(Reader):
        async def buckets(self, points, start, end, seconds):
            n = (150, 144, 144)
            return {p.uuid: [Bucket(i, n[i], 36.0) for i in range(3)] for p in points}, {}

    tools = box("daily electricity use", Even())
    days = dict(place="the building", start="2026-11-01", end="2026-11-03", every="day")

    async def sliced(points, window, seconds, begins):
        return await tools._reader.buckets(points, *window, seconds)

    tools._sliced = sliced
    got = call(tools, "read_over_time", quantity="electricity", **days)
    assert got["unit"] == "kWh" and [r["total"] for r in got["slices"]] == [900.0, 864.0, 864.0]
    got = call(tools, "read_over_time", quantity="electric power", **days)
    assert got["unit"] == "kW" and [r["average"] for r in got["slices"]] == [36.0] * 3


def test_a_kind_of_day_the_model_gave_is_kept_among_the_open_ones(box):
    """Saturday morning is open here, and nobody is in the cafe then."""
    tools = box("How many people are usually in the cafe at midday?", Reader({"S1": _people}))
    got = call(tools, "what_is_usual", quantity="people", days="weekdays", from_time="12:00",
               to_time="13:00", place="Pier Cafe")  # fmt: skip
    assert got["usual"] == 20.0


@pytest.mark.parametrize(
    "question, what",
    [
        ("How many hours did the AHU-1 fan run last week?", "AHU-1 fan"),
        ("How long was the heating on yesterday?", "heating"),
        ("How long did it run last week?", ""),
        ("How long is the library open today?", ""),
        ("How long does the filter last?", ""),
        ("How many hours did the fan run?", ""),
    ],
)
def test_how_long_something_ran_is_read_from_its_status(question, what):
    got = fa._how_long_it_ran(question)
    assert [a["place"] for _t, a in got] == ([what] if what else [])


def test_the_status_is_known_by_its_sensor_whatever_it_is_asked_as(box):
    tools = box("How many hours did the boiler's fan run last week?", Reader({"S8": 0.5}))
    got = call(tools, "read_period", place="Boiler 1", quantity="supply fan", start="2026-12-14",
               end="2026-12-20")  # fmt: skip
    assert got["hours_on"] == 84.0 and "read_this" in got


def test_the_first_and_last_day_of_last_week_are_not_figures_to_find(monkeypatch):
    from orchestrator.services import requested_interval as ri

    monkeypatch.setattr(ri, "building_local_now", lambda *_a: datetime(2026, 12, 27, 11, 0))
    held = [{"tool": "read_period", "arguments": {}, "status": "ok", "result": {"hours_on": 84.0}}]
    said = "It ran for 84 hours from 2026-12-14 to 2026-12-20."
    assert _loose(said, held, "How many hours did the fan run last week?") == []
    assert _loose(said, held, "How many hours did the fan run?")


class _FanReader(Reader):
    """The fan is on from six to eight in the evening, and the café fills every open day alike."""

    def __init__(self):
        super().__init__({"S8": lambda start: 0.0 if start.weekday() == 6 else 14 / 24})
        self.low_at = datetime(2026, 12, 26, 23, 0)

    def _at(self, point, i):
        # The windows start at midnight in New York, which is five hours before it is in UTC.
        return float(6 <= i % 24 < 20) if point.uuid == "S8" else super()._at(point, i)

    async def reached_at(self, point, value, start, end):
        return self.low_at if value == 67.0 else datetime(2026, 12, 24, 22, 20)


def test_when_a_machine_runs_is_said_from_its_status(box):
    box = box("Does the fan of Boiler 1 run at night?", _FanReader())
    got = call(box, "what_is_usual", place="Boiler 1", quantity="on or off status")
    assert got["status"] == "ok"
    assert got["usually_on_between"] == ["06:00 and 20:00"]
    assert (
        "00:00" in got["hours_it_is_usually_off"] and "12:00" not in got["hours_it_is_usually_off"]
    )
    assert "usual" not in got and "usual_by_hour" not in got
    assert got["not_on_at_all_on"] == ["Sunday"]


@pytest.mark.parametrize(
    "question, what",
    [
        ("Does the fan of AHU-2 run at night?", "fan of AHU-2"),
        ("When does the boiler come on?", "boiler"),
        ("What time does AHU-1 start up?", "AHU-1"),
        ("Do the pumps run on weekends?", "pumps"),
        ("Does the meeting run at night?", None),
        ("Does the boiler run well?", None),
        ("When does the shuttle bus stop?", None),
    ],
)
def test_the_hours_of_a_machine_are_looked_up_in_its_readings(question, what):
    got = fa._when_it_runs(question)
    assert (got[0][1]["place"] if got else None) == what


def test_a_fault_status_is_not_whether_it_runs():
    state = tb._State("on or off status")
    assert state.matches(["Fan_On_Off_Status"], "AHU-1 SF-S")
    assert state.matches(["Run_Status"], "P-1")
    assert not state.matches(["Fault_Status"], "AHU-1 fault")
    assert not state.matches(["Filter_Status"], "AHU-1 filter")
    assert not state.matches(["Temperature_Sensor"], "AHU-1 supply air")


def test_the_lowest_reading_has_its_own_time(box):
    reader = _FanReader()
    reader.means["S4"] = 67.0
    asked = "What was the lowest temperature in Conference Center A yesterday?"
    given = {"place": "Conference Center A", "quantity": "temperature"}
    given.update(start="2026-12-26 00:00", end="2026-12-26 23:59")
    got = call(box(asked, reader), "read_period", **given)
    assert got["lowest"] == 67.0 and got["lowest_at"].startswith("2026-12-26 18:00")
    assert "lowest_at" not in call(box("How warm was it?", reader), "read_period", **given)


def test_a_usual_figure_is_held_against_the_range_itself_and_not_by_one_day():
    held = {"to": 1000.0, "unit": "ppm", "source": "s", "average_is": "inside it"}
    got = usual._held_against(held, {"usual": 1015.0, "lowest_day": 1012.0, "highest_day": 1016.4})
    assert got["usual_is"] == got["lowest_day_is"] == "above it" and "average_is" not in got
    assert usual._held_against(None, {"usual": 1.0}) == {}


@pytest.mark.parametrize(
    "question",
    ["Is that above the limit?", "Was it within the recommended range?", "is this over our target"],
)
def test_above_the_limit_is_asked_of_the_figure_just_given(question):
    before = {"tool": "what_is_usual", "arguments": {"place": "Suite 1", "quantity": "co2"}}
    assert fa._asks_to_judge_it(question, [before])
    assert not fa._asks_to_judge_it("Is that above the shop on the corner?", [before])


def test_the_days_and_hours_that_were_read_go_on_to_the_next_question(box):
    from orchestrator.services.agent import loop

    asked = "Which conference room is fullest in the afternoon?"
    given = {"kind": "conference", "quantity": "people", "days": "every day"}
    given.update(from_time="13:00", to_time="17:00")
    got = call(box(asked), "what_is_usual", **given)
    kept = loop.focus(
        [{"tool": "what_is_usual", "arguments": given, "status": "ok", "result": got}]
    )
    assert kept[0]["arguments"]["days"] == "monday tuesday wednesday thursday friday"


def test_an_annual_service_is_due_a_year_after_the_last():
    step = _step(text="Boiler 1: annual service, last done September 22, 2026.")
    assert not _loose("The next service is due on 22 September 2027.", step)
    assert _loose("The next service is due on 22 October 2027.", step)


def test_a_figure_with_its_last_digits_left_off_is_that_figure():
    assert not _loose("It used 113,886 gal.", _step(total=113886.6, unit="gal"))
    assert _loose("It used 113,880 gal.", _step(total=113886.6, unit="gal"))


def test_a_difference_is_one_of_two_figures_and_not_a_figure_that_happens_to_be_there():
    step = _step(now=3.43, before=3.47, all_now=30.85, all_before=31.27, least=0.44)
    said = "3.43 people per room against 3.47, about 0.44 fewer on average and 0.42 fewer in all."
    assert _loose(said, step) == ["0.44"]
    assert not _loose(said.replace("0.44", "0.04"), step)
    # A lookup that gives the difference itself is taken at its word.
    assert not _loose("0.44 fewer people.", _step(difference=0.44))


def test_somebody_with_a_leak_who_asks_whom_to_ring_is_answered_first():
    asked = "It's Friday and there's water dripping from the ceiling at 9 pm, who do I ring?"
    assert fa._asks_and_reports_nothing("maintenance", asked)
    assert not fa._asks_and_reports_nothing(
        "maintenance", "There's water dripping from the ceiling"
    )


def test_the_rooms_are_listed_in_the_unit_the_model_writes(box):
    got = call(
        box(), "query_tables", sql="SELECT room, area_m2 FROM rooms WHERE area_m2 IS NOT NULL"
    )
    assert got["rows"] == [{"room": "Conference Center A", "area_ft2": 800}]
    held = call(box(), "query_tables", sql="SELECT room, area_m2 FROM rooms WHERE area_m2 > 50")
    assert held["rows"] == [{"room": "Conference Center A", "area_m2": 74.3}]


def test_an_order_of_usual_figures_has_the_range_beside_it(box):
    given = {"kind": "conference", "quantity": "temperature", "days": "weekdays"}
    got = call(box("", Reader({"S4": 90.0})), "what_is_usual", **given)
    assert got["recommended_range"]["usual_of_Conference Center A_is"] == "above it"


@pytest.mark.parametrize(
    "question, asks",
    [
        ("A truck is bringing chillers on Wednesday. What do I need to arrange?", True),
        ("Can I bring a generator to the event?", True),
        ("Do we need a permit for welding?", True),
        ("What is the chiller's temperature?", False),
        ("How many chillers are there?", False),
        ("What should I do about the lift in 9.12?", False),
        ("Do I need to look at AHU-99?", False),
    ],
)
def test_what_to_arrange_is_looked_up_though_the_thing_is_not_in_the_model(question, asks):
    assert fa._asks_what_to_do(question) is asks


def test_the_notice_a_rule_asks_for_is_counted_back_from_the_day_named():
    step = _step(text="Trucks over 26 feet have to be booked one day before with the office.")
    asked = "A truck comes on Wednesday. What do I need to arrange?"
    said = "Book it by 2026-12-29 for the delivery on 2026-12-30."
    assert not _loose(said, step, asked)
    assert _loose("Book it by 2026-12-28 for the delivery on 2026-12-30.", step, asked)
    assert _loose("It comes on 2026-12-31.", step, asked)


def test_a_day_s_use_is_set_beside_the_usual_day_in_the_same_unit(box):
    """1,820 kWh on Christmas Day, and "is that normal for a Friday?" was answered 75.83 kW."""
    reader = Reader({"S7": lambda start: 30.0 if start.day == 25 else 36.0})
    day = {"place": "the building", "start": "2026-12-25 00:00", "end": "2026-12-25 23:59"}
    got = call(box("Is that normal?", reader), "compare_with_usual", quantity="electricity", **day)
    assert got["unit"] == "kWh" and got["total"] == pytest.approx(720, abs=1)
    assert got["usual_average"] == pytest.approx(864, abs=1) and "average" not in got
    got = call(box("", reader), "compare_with_usual", quantity="electric power", **day)
    assert (got["unit"], got["average"], got["usual_average"]) == ("kW", 30.0, 36.0)


@pytest.mark.parametrize(
    "question, in_it",
    [
        ("Will the doors be open at 6 pm on Saturday?", False),
        ("Can I come in on Friday?", True),
        ("Are you open on Saturday?", True),
        ("Are you open on Tuesday?", False),
        ("When are you open?", True),
    ],
)
def test_a_closure_that_the_time_asked_about_is_outside_of_is_no_reason(
    box, monkeypatch, question, in_it
):
    """The holiday ends on the Saturday morning, and was given as why it is shut at six."""
    holiday = {"closed": "the whole building", "from": "2026-12-31 17:00"}
    holiday.update(to="2027-01-02 08:00", why="federal holiday", _whole=True)

    async def closed(_tools, _start, _end):
        return [holiday]

    monkeypatch.setattr(closures, "between", closed)
    said = asyncio.run(closures.said(box(question), question=question))
    assert ("the time asked about is NOT in it" not in said) is in_it


@pytest.fixture
def sunday(monkeypatch):
    from orchestrator.services import requested_interval as ri

    monkeypatch.setattr(ri, "building_local_now", lambda *_a: datetime(2026, 12, 27, 11, 0))


@pytest.mark.parametrize(
    "question, start",
    [
        ("Give me three things I should know about how the building ran last week.", "2026-12-14"),
        ("How did the building do yesterday?", "2026-12-26"),
        ("Can you give me a recap of last month?", "2026-11-01"),
        ("How is the building doing?", ""),
        ("Write me a report on how the building ran last week.", ""),
        ("How did we do with recycling last week?", ""),
        ("How has the building been today?", ""),
    ],
)
def test_how_a_past_period_went_is_read_from_its_meters_and_logs(sunday, question, start):
    got = fa._how_it_went(question)
    assert bool(got) is bool(start)
    if got:
        assert got[0][0] == "compare_with_usual" and got[0][1]["start"][:10] == start
        assert got[-1][0] == "what_changed" and got[-1][1]["since"][:10] == start


@pytest.mark.parametrize(
    "question, asks",
    [
        ("Does the building actually do that?", True),
        ("Do the lights really go off at night?", True),
        ("Is it really cold in here or is it me?", False),
        ("Does the boiler come on at six?", False),
    ],
)
def test_what_is_written_is_no_proof_of_what_happens(question, asks):
    assert bool(fa._DOES_IT_REALLY_RE.search(question)) is asks


@pytest.mark.parametrize(
    "question, hours",
    [
        ("Compare the CO2 in A and B at midday on weekdays", ("12:00", "13:00")),
        ("How warm is it at night usually?", ("22:00", "06:00")),
        ("Which suite is stuffiest in the afternoon?", ("13:00", "17:00")),
        ("Is it warmer in the morning than in the afternoon?", ()),
        ("When in the afternoon is it fullest?", ()),
        ("How warm is it usually?", ()),
    ],
)
def test_the_part_of_the_day_a_question_names_is_the_one_that_is_read(question, hours):
    assert usual._part_of_the_day(question) == hours


def test_midday_is_read_though_the_model_gave_no_hours(box):
    tools = box("How many people are in the cafe at midday on weekdays?", Reader({"S1": _people}))
    got = call(tools, "what_is_usual", quantity="people", days="weekdays", place="Pier Cafe")
    assert got["hours"] == "12:00 to 13:00" and got["usual"] == 20.0


def test_the_sentence_with_the_figures_is_not_taken_for_a_norm_nobody_cited():
    from orchestrator.services.answer_wording import polish_answer

    asked = "Compare the CO2 in Conference Center A and B at midday on weekdays."
    said = (
        "At midday on weekdays, the usual CO2 level is 546 ppm in Conference Center A and 567 ppm "
        "in Conference Center B. These figures are averages over the last five weekdays."
    )
    assert polish_answer(said, asked, intent="sensor_data", evidence=said) == said
    # A lane whose figures nobody has compared with anything is treated as before.
    assert polish_answer(said, asked, intent="sensor_data").startswith("These figures")


def test_a_day_s_energy_is_not_given_as_power():
    step = _step(unit="kWh", highest={"when": "Thu", "total": 2000.83}, usual=81.64)
    step += _step(unit="kW", average=65.74)
    said = "Thursday had the highest demand of 2,000.83 kW, against a mean of 65.74 kW and 9 kW."
    assert sa.in_the_unit_read(said, step) == said.replace("2,000.83 kW", "2,000.83 kWh")
    both = _step(unit="kWh", a=5.0) + _step(unit="kW", b=5.0)
    assert sa.in_the_unit_read("It was 5.0 kW.", both) == "It was 5.0 kW."


def test_the_saturday_to_come_is_not_yesterday():
    step = _step(hours="Saturday 08:00 to 13:00")
    asked = "I have a meeting at 6 pm on Saturday, will the doors be open?"
    assert _loose("At 18:00 on 2026-12-26 it is closed.", step, asked)
    assert not _loose("At 18:00 on 2027-01-02 it is closed.", step, asked)
    assert not _loose(
        "On 2026-12-26 it was 67 F.", _step(average=67), "How warm was it on Saturday?"
    )


@pytest.mark.parametrize(
    "question, read",
    [
        ("Does the building actually set the heating to 64 °F when nobody's here?", "temperature"),
        ("Do the lights really go off at night?", "light level"),
        ("Does the building actually set the heating to 70 °F?", None),
        ("Does the lift really work?", None),
    ],
)
def test_what_a_building_does_when_it_is_empty_is_read_and_not_quoted(question, read):
    got = fa._what_would_show_it(question)
    assert (got[0][1]["quantity"] if got else None) == read


def test_a_day_is_a_day_of_the_calendar_whatever_the_hour_it_is_asked_from(box):
    """The coldest day of a week was its warmest: each 'day' ran from 07:35 to 07:35."""

    class Seen(Reader):
        async def buckets(self, points, start, end, seconds):
            self.windows.append((start, end))
            return {p.uuid: [Bucket(i, 144, 38.0) for i in range(8)] for p in points}, {}

    read = Seen()
    tools = box("How did it change over the last week?", read)
    what = dict(place="outside", quantity="temperature", end="2026-12-27 07:35")
    got = call(tools, "read_over_time", **what, start="2026-12-20 07:35", every="day")
    begins = tools._local_stamp(read.windows[-1][0], "%Y-%m-%d %H:%M")
    assert begins == "2026-12-20 00:00" and got["slices"][0]["when"] == "Sun 2026-12-20"
    call(tools, "read_over_time", **what, start="2026-12-20 07:35", every="hour")
    assert tools._local_stamp(read.windows[-1][0], "%H:%M") == "07:35"


def test_a_day_whose_evening_was_not_read_is_no_warmest_day(box):
    """Today is not over: its mean has no evening in it."""

    class Ends(Reader):
        def __init__(self, counts):
            super().__init__()
            self.counts = counts

        async def buckets(self, points, start, end, seconds):
            means = (38.0, 37.9, 37.6, 37.4, 40.0)
            return {
                p.uuid: [Bucket(i, n, means[i]) for i, n in enumerate(self.counts)] for p in points
            }, {}

    days = dict(place="outside", quantity="temperature", start="2026-12-22", end="2026-12-26")
    cut = box("Which day was the coldest?", Ends((144, 144, 144, 144, 98)))
    got = call(cut, "read_over_time", **days, every="day")
    assert got["highest"]["average"] == 38.0 and "in_part" in got["slices"][-1]
    assert got["change_from_first_to_last_third"] == pytest.approx(-0.6)
    # "0.66 less from the first to the last full day" was the change between the thirds.
    assert got["days_in_a_third"] == 1
    assert got["change_from_first_to_last_whole_day"] == pytest.approx(-0.6)
    whole = box("Which day was the coldest?", Ends((144, 140, 90, 144, 141)))
    got = call(whole, "read_over_time", **days, every="day")
    assert got["highest"]["average"] == 40.0
    assert got["change_from_first_to_last_whole_day"] == pytest.approx(2.0)
    assert not any("in_part" in r for r in got["slices"])


def test_how_much_is_it_then_is_not_of_the_day_it_is_asked_on(box):
    tools = box("How much is it then?")
    tools.alone, tools.asked_before = False, "At what time of day is our electricity use highest?"
    tools.in_full = "How much is the electricity demand at 10:00 am?"

    def days(given):
        return asyncio.run(usual._when_meant(tools, given, "10:00", "10:00"))[0]

    assert days("Sunday") == "every day" and days("weekdays") == "weekdays"
    tools.asked_before = "At what time on Sundays is it highest?"
    assert days("Sunday") == "Sunday"
    tools.asked_before, tools.question = "", "Is that normal for now?"
    assert days("Sunday") == "Sunday"


def test_a_month_in_progress_is_set_beside_as_much_of_the_last(monkeypatch):
    from orchestrator.services import requested_interval as ri

    monkeypatch.setattr(ri, "building_local_now", lambda *_a: datetime(2026, 12, 27, 11, 0))
    got = fa._so_far_against_before("Are we using more electricity this month than last month?")
    assert [(a["start"], a["end"]) for _, a in got] == [
        ("2026-12-01T00:00", "2026-12-27T11:00"),
        ("2026-11-01T00:00", "2026-11-27T11:00"),
    ]
    assert {a["quantity"] for _, a in got} == {"electricity"}
    for other in (
        "Is it warmer this week than last week?",
        "Did floor 3 use more electricity this month than last month?",
        "Did we use more electricity last month than the month before?",
    ):
        assert not fa._so_far_against_before(other), other


@pytest.mark.parametrize(
    "question, wanted",
    [
        ("Is it OK if I bring pizza to our meeting in Conference Center B?", True),
        ("Is it alright to leave the car there overnight?", True),
        ("Do I need a permit to hang a banner in the lobby?", True),
        ("What do I need to know this morning?", False),
        ("Can I have yesterday's readings for floor 7 as a file?", False),
        ("Is it ok in the building today?", False),
    ],
)
def test_what_is_allowed_is_looked_for_in_the_documents(question, wanted):
    assert fa._asks_what_to_do(question) is wanted


def test_asking_what_is_allowed_is_no_request_for_a_verdict_on_the_building():
    from orchestrator.services.report_statement import is_building_verdict_request as verdict

    assert not verdict("Is it OK if I bring pizza to our meeting?")
    assert verdict("Is the building safe?") and verdict("is everything ok?")


def test_what_was_read_is_not_said_to_be_unmeasured():
    asked = "Does the building actually keep the heating at 64 when nobody is here?"
    rooms = [{"room": "Pier Cafe", "usual": 67.7}, {"room": "Server Room", "usual": 61.3}]
    steps = [{"tool": "what_is_usual", "status": "ok", "result": {"rooms": rooms}}]
    said = "The notes state 64 °F. No sensor reading is available to confirm that it is held."
    told = sa.read_and_said_not_to_be(asked, said, steps)
    assert "61.3 to 67.7" in told and "2 rooms" in told
    assert not sa.read_and_said_not_to_be(asked, "No: the rooms are at 67 °F.", steps)
    assert not sa.read_and_said_not_to_be(asked, said, [])
    assert not sa.read_and_said_not_to_be("How warm is it?", said, steps)


def test_the_hour_of_the_highest_use_is_given_as_a_rate(box):
    tools = box("At what time of day is our electricity demand highest?", Reader({"S7": 36.0}))
    got = call(tools, "what_is_usual", quantity="electricity", place="the building")
    assert got["unit"] == "kW" and got["usual"] == 36.0
    tools = box("How much is it at 10:00?")
    at = dict(quantity="electricity", place="the building", days="Friday")
    got = call(tools, "what_is_usual", **at, from_time="10:00", to_time="10:00")
    assert got["unit"] == "kW"


def test_a_lane_meant_for_one_rule_is_answered_by_lookups_first(monkeypatch):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    asked = "It feels stuffy in the afternoons. Am I imagining it?"
    assert fa.wanted("comfort_history", "comfort_history", asked, {})[0]
    assert fa.keeps_its_answer("comfort_history", asked)


def test_a_series_numbered_by_day_does_not_break_the_unit_check():
    """Every answer from a daily series failed: the slices are numbered, and a number has no
    letters to look at."""
    step = _step(unit="kWh", slices=[{"total": 1959.12}], _every_slice={0: 1959.1, 1: 5.0})
    assert sa.in_the_unit_read("It was 1,959.12 kW.", step) == "It was 1,959.12 kWh."


def test_the_lowest_and_highest_of_each_day_come_with_its_average(box):
    class Ends(Reader):
        asked = None

        async def buckets(self, points, start, end, seconds, extremes=False):
            self.asked = extremes
            ends = (60.5, 67.25) if extremes else (None, None)
            return {p.uuid: [Bucket(i, 144, 63.0, *ends) for i in range(3)] for p in points}, {}

    days = dict(place="server room", quantity="temperature", start="2026-12-21", end="2026-12-23")
    read = Ends()
    tools = box("Average, lowest and highest server room temperature for each day?", read)
    first = call(tools, "read_over_time", **days, every="day")["slices"][0]
    assert read.asked and (first["lowest"], first["highest"]) == (60.5, 67.25)
    plain = box("How warm was the server room each day?", read)
    first = call(plain, "read_over_time", **days, every="day")["slices"][0]
    assert not read.asked and "lowest" not in first


def test_every_store_can_give_the_ends_of_a_slice():
    from types import SimpleNamespace

    from orchestrator.services import aggregate_lane as al

    window = al.Window("2026-12-21 00:00:00", "2026-12-23 00:00:00", "")
    narrow = {"table": "t", "uuid": "u", "ts": "at", "value": "v"}
    for layout, adapter in (
        ("mysql_narrow", SimpleNamespace(table="t")),
        ("mysql_wide", SimpleNamespace(table="t", _columns_cache=None)),
        ("pg_narrow", SimpleNamespace(_narrow=narrow)),
    ):
        for extremes in (False, True):
            (one,) = al.bucket_statements(
                layout, adapter, ["a-1"], window, 86400, extremes=extremes
            )
            assert ("MIN(" in one.sql and "MAX(" in one.sql) is extremes, layout
        i = "0" if layout == "mysql_wide" else ""
        row = {"uuid": "a-1", "b": 0, f"n{i}": 2, f"sm{i}": 5.0, f"lo{i}": 1.0, f"hi{i}": 4.0}
        (got,) = al.parse_buckets(one, [row])
        assert (got.low, got.high, got.total) == (1.0, 4.0, 5.0)


def test_at_ten_is_the_hour_from_ten(box):
    tools = box("How much is it at 10:00?")
    _, spans, _ = asyncio.run(usual._spans(tools, "Friday", "10:00", "10:00"))
    assert {(a[11:], b[11:]) for a, b in spans} == {("10:00", "11:00")}
    assert all(a[:10] == b[:10] for a, b in spans)


def test_a_wording_step_that_fails_leaves_the_answer_as_it_was():
    def fails(_text):
        raise AttributeError("'int' object has no attribute 'startswith'")

    assert sa._finished("It was 5.", fails, lambda t: t + " So.", lambda t: "") == "It was 5. So."
    assert sa._or_none(fails, "x") == ""


def test_a_question_that_names_no_place_is_of_the_whole_building(box):
    tools = box("How many people come in on a typical day?")
    got = call(tools, "what_is_usual", quantity="people", days="weekdays")
    assert got["place"] == "Pier House" and "rooms" not in got
    tools = box("Which room usually has the most people?")
    assert "rooms" in call(tools, "what_is_usual", quantity="people", days="weekdays")


def test_is_that_going_up_compares_two_weeks_with_the_two_before(monkeypatch):
    from orchestrator.services import requested_interval as ri

    monkeypatch.setattr(ri, "building_local_now", lambda *_a: datetime(2026, 12, 27, 11, 0))
    before = [{"tool": "what_is_usual", "arguments": {"quantity": "people", "days": "weekdays"}}]
    got = fa._is_it_changing("Is that going up?", before)
    assert [(a["start"], a["end"]) for _, a in got] == [
        ("2026-12-13", "2026-12-26"),
        ("2026-11-29", "2026-12-12"),
    ]
    assert {a["place"] for _, a in got} == {"the building"}
    assert not fa._is_it_changing("Is that going up?", [])
    assert not fa._is_it_changing("Is the lift going up?", before)
    now = [{"tool": "read_now", "arguments": {"quantity": "co2", "place": "the cafe"}}]
    assert not fa._is_it_changing("Is that going up?", now)


@pytest.mark.parametrize(
    "question, asked",
    [
        ("How often do the sensors in the Marine Lab record?", {"place": "Marine Lab"}),
        ("How often do the CO2 sensors record?", {"about": "CO2"}),
        ("How often do they record?", {"about": "co2"}),
        ("How often are the temperature sensors in the lobby read?",
         {"about": "temperature", "place": "lobby"}),
    ],
)  # fmt: skip
def test_how_often_the_sensors_of_a_place_record(question, asked):
    before = [{"tool": "read_now", "arguments": {"quantity": "co2", "place": "the cafe"}}]
    assert fa.lookups_known(question, before) == [("what_is_measured", asked)]


def test_what_is_measured_here_is_of_this_building(box):
    got = call(box("What do you measure?"), "what_is_measured", about="moonlight")
    assert got["status"] == tb.NOTHING_MATCHED and "temperature" in got["measured_here"]
    assert not {"noise", "parking free", "rainfall"} & set(got["measured_here"])
    of_a_place = call(box("How often do they record?"), "what_is_measured", about="server room")
    assert [q["quantity"] for q in of_a_place["quantities"]] == ["temperature"]


def test_what_is_used_while_closed_is_split_by_the_opening_hours(box, monkeypatch):
    """Seven whole days were given as 'the use at night', and a Friday as a Sunday (BUG-2339)."""
    from orchestrator.services.agent import out_of_hours

    asked = "How much electricity do we waste at night and on Sundays?"

    class Even(Reader):
        async def buckets(self, points, start, end, seconds):
            n = round((end - start).total_seconds() / seconds)
            return {p.uuid: [Bucket(i, 6, 10.0) for i in range(n)] for p in points}, {}

    tools = box(asked, Even({"S7": 10.0}))
    week = dict(place="the building", quantity="electricity", start="2026-12-14", end="2026-12-20")
    got = asyncio.run(out_of_hours.split(tools, **week))
    # Open 12 hours on five days and 5 on a Saturday: 65 of the week's 168 hours, at 10 kW.
    assert got["used_while_open"]["amount"] == 650 and got["used_while_closed"]["amount"] == 1030
    assert got["used_while_closed"]["share"] == "61% of all that was used"
    parts = got["used_while_closed"]["of_which"]
    assert parts["Sundays"] == "240 kWh in 24 hours"
    assert parts["before and after opening hours"] == "790 kWh in 79 hours"

    async def shut(*_a):
        return [{"from": "2026-12-18 00:00", "to": "2026-12-19 00:00", "_whole": True}]

    monkeypatch.setattr(out_of_hours.closures, "between", shut)
    got = asyncio.run(out_of_hours.split(tools, **week))
    assert got["used_while_closed"]["of_which"]["closures"] == "240 kWh in 24 hours"
    assert got["used_while_open"]["amount"] == 530


@pytest.mark.parametrize(
    "question, of",
    [
        ("How much electricity do we waste at night and on Sundays?", "electricity"),
        ("What does the building use in energy when it's closed?", "electricity"),
        ("How much water runs out of hours?", "water"),
        ("How warm is it at night?", None),
        ("How much electricity did Suite 101 use at night?", None),
        ("How much electricity did we use last week?", None),
    ],
)
def test_the_use_while_closed_is_known_from_the_question(question, of):
    got = fa._used_while_closed(question)
    assert (got[0][1]["quantity"] if got else None) == of


@pytest.mark.parametrize(
    "question, asks",
    [
        ("Did anybody use the building on Christmas Day?", True),
        ("Was there anyone in the Marine Lab last night?", True),
        ("Has anybody reported the leak?", False),
        ("Did we use more water last week?", False),
    ],
)
def test_whether_anybody_was_there_is_told_by_the_people_counters(question, asks):
    assert bool(fa._ANYBODY_THERE_RE.search(question)) is asks


@pytest.mark.parametrize(
    "question, spans",
    [
        ("If we closed the building at 5 instead of 7, how much electricity would that save?",
         [("17:00", "19:00"), ("19:00", "21:00")]),
        ("How much energy would we save by opening at 9 instead of 7?",
         [("07:00", "09:00"), ("05:00", "07:00")]),
        ("If we shut at 17:30 rather than 19:00, would we use less electricity?",
         [("17:30", "19:00"), ("19:00", "20:30")]),
        ("Could we meet at 5 instead of 7?", []),
        ("If we closed at 5 instead of 7, who would complain?", []),
    ],
)  # fmt: skip
def test_other_opening_hours_save_only_what_runs_because_it_is_open(question, spans):
    got = [(a["from_time"], a["to_time"]) for _, a in fa._other_hours(question)]
    assert got == spans


@pytest.mark.parametrize(
    "question, over_time",
    [
        ("What's the biggest tenant space we have, and how full does it get?", True),
        ("How hot does the server room get?", True),
        ("How busy will it get?", True),
        ("How busy does that floor get in the afternoon?", True),
        ("How do I get to the cafe?", False),
        ("How warm is it?", False),
        ("How long does it take to get there?", False),
        ("How many people can get in?", False),
    ],
)
def test_how_far_something_goes_is_asked_of_a_period(question, over_time):
    assert ("not how it is now" in qn.cautions(question)) is over_time


def test_a_range_for_working_days_is_held_against_a_working_day(box):
    """119.8 F at midnight on a Saturday is no fault of a boiler kept at 150 on working days."""
    tools = box("Is the boiler's water at the right temperature?")
    result = {"unit": "°F", "time": "2026-12-26 23:50:00", "value": 119.8}
    given = {"place": "Boiler 1", "quantity": "temperature"}
    got = asyncio.run(should_be.beside(tools, "read_now", given, result))
    assert got["in_the_last_opening_hours"]["average"] == 155.0
    assert got["in_the_last_opening_hours"]["from"].startswith("2026-12-25 07:00")
    assert "in_the_last_opening_hours" in got["judge_the_reading_by"]
    by_day = {**result, "time": "2026-12-24 11:00:00"}
    got = asyncio.run(should_be.beside(tools, "read_now", given, by_day))
    assert got["the_buildings_documents_say"] and "in_the_last_opening_hours" not in got


@pytest.mark.parametrize(
    "question, reads",
    [
        ("I'm in Suite 201 and it feels stuffy in the afternoons. Am I imagining it?",
         [("CO2", "08:00", "18:00"), ("temperature", "08:00", "18:00")]),
        ("It's always freezing in room 1.04.", [("temperature", "08:00", "18:00")]),
        ("It is so noisy in Suite 310 every evening", [("noise", "08:00", "22:00")]),
        ("It feels cold in Suite 201 at night", [("temperature", "00:00", "23:59")]),
        ("It feels stuffy in here, I'm in room 3.08", []),
        ("It's always cold in here", []),
        ("Is it warm in Suite 201 in the afternoons?", []),
    ],
)  # fmt: skip
def test_what_is_felt_day_after_day_is_read_through_the_day(question, reads):
    got = [(a["quantity"], a["from_time"], a["to_time"]) for _, a in fa._feels_so_again(question)]
    assert got == reads


def test_a_typical_day_is_one_the_building_is_open_on(box):
    """The shut Sunday was among the seven days, and 31 people were given for 110."""
    tools = box("How many people come in on a typical day?", Reader({"S1": _people}))
    got = call(tools, "what_is_usual", quantity="people", days="Sunday")
    assert "Sunday" not in str(got["usual_is"]) and got["days_read"] == 5
    assert got["usual"] == got["usual_by_hour"][got["highest_hour"]]
    assert "busiest hour" in got["figure_is"] and "each_day" not in got


@pytest.mark.parametrize(
    "question, quantity, given, slices",
    [
        ("Give me the average, lowest and highest server room temperature for each day last week",
         "temperature", {"start": "2026-12-15T00:00", "end": "2026-12-15T23:59"}, 7),
        ("What was the server room temperature on 15 December?",
         "temperature", {"start": "2026-12-15T00:00", "end": "2026-12-15T23:59"}, 0),
        ("Give me the daily temperature of the server room last week",
         "temperature", {"start": "2026-12-01T00:00", "end": "2026-12-01T23:59"}, 0),
    ],
)  # fmt: skip
def test_one_day_of_the_many_asked_for_brings_them_all(
    box, sunday, question, quantity, given, slices
):
    got = call(box(question), "read_period", place="Server Room", quantity=quantity, **given)
    assert len(got.get("slices") or []) == slices


def test_a_verdict_on_a_closed_hour_is_sent_back_for_the_open_ones():
    read = {
        "place": "Boiler 1",
        "value": 119.8,
        "unit": "°F",
        "in_the_last_opening_hours": {"from": "a", "to": "b", "average": 152.18, "unit": "°F"},
    }
    steps = [{"tool": "read_now", "status": "ok", "result": read}]
    late = "It is 119.8 °F, below the recommended 150 to 165 °F."
    assert "152.18" in sa.judged_by_a_closed_hour(late, steps)
    good = "While the building was open it averaged 152 °F, as it should. Now, closed, it is 119.8."
    assert not sa.judged_by_a_closed_hour(good, steps)
    assert not sa.judged_by_a_closed_hour(late, [{"tool": "read_now", "result": {"value": 119.8}}])


def test_the_people_of_a_day_are_those_of_its_busiest_hour(box):
    tools = box("Did anybody use the building on Christmas Day?", Reader({"S1": _people}))
    day = {"start": "2026-12-25T00:00", "end": "2026-12-25T23:59"}
    got = call(tools, "read_period", place="the building", quantity="people", **day)
    assert "total_people" not in got
    if "people_on_average_through_the_period" in got:
        assert got["people_here_at_the_busiest_hour"] >= got["people_on_average_through_the_period"]


@pytest.mark.parametrize(
    "question, every",
    [("Which day was the coldest?", "day"), ("At what time was it coldest?", "hour")],
)
def test_which_day_is_asked_of_days(box, question, every):
    span = {"start": "2026-12-20 08:11", "end": "2026-12-26 08:11", "every": "hour"}
    got = call(box(question), "read_over_time", place="outside", quantity="temperature", **span)
    assert len({r["when"][:10] for r in got["slices"]}) == len(got["slices"]) or every == "hour"
    assert every in str(got.get("every") or got)


def test_the_biggest_of_a_kind_nobody_recorded_is_looked_for_among_all_rooms(box):
    tools = box("What's the biggest tenant space we have?")
    book = asyncio.run(tools._map())
    cafe = next(p for p in book.places.values() if p.label == "Pier Cafe")
    book.area_m2[cafe.iri] = 200.0
    got = call(tools, "find_places", text="tenant space")
    rooms = got.get("rooms_by_size_largest_first") or []
    assert got["status"] == "ok" and got["no_room_is_recorded_as"] == "tenant space"
    assert [r["room"] for r in rooms] == ["Pier Cafe", "Conference Center A"]
    assert all(r["area"] for r in rooms)
    assert call(box("Where is the tenant space?"), "find_places", text="tenant space")[
        "status"
    ] != "ok"  # fmt: skip
