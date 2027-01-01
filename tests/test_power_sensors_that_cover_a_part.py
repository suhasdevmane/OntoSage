"""A building's power is what its meters count, where its power sensors cover only a part of it.

31 December 2026: "what is the peak demand today?" was 7.3 kW in a building whose meters counted
39 kWh in every hour, and "peak v off-peak?" 26 kW for 140. And a meter that sends a second late
each time puts five quarter-hours in one hour: that hour was a "spike" on all floors at once.
The building here is a small one in memory; nothing in it is of a real one.
"""

import asyncio
from datetime import datetime, timedelta

import pytest

from orchestrator.services.agent import drawn, first_attempt
from orchestrator.services.agent import loop as agent_loop
from orchestrator.services.agent import (
    metered,
    question_notes,
    second_attempt,
    should_be,
    spikes,
)
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Bucket, Newest, Stat
from tests.building_files import runner
from tests.test_agent_toolbox import Reader

pytestmark = pytest.mark.unit

NS = "http://example.org/w#"
TTL = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:Works a brick:Building ; rdfs:label "The Works" .
b:F1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf b:Works .
b:F2 a brick:Floor ; rdfs:label "Floor 2" ; brick:isPartOf b:Works .
b:R1.1 a brick:Office ; rdfs:label "Room 1.1" ; brick:isPartOf b:F1 .
b:R2.1 a brick:Office ; rdfs:label "Room 2.1" ; brick:isPartOf b:F2 .
b:e1 a brick:Electrical_Energy_Usage_Sensor, brick:Energy_Sensor ; rdfs:label "Energy meter 1" ;
  brick:isPartOf b:F1 ; brick:hasUnit unit:KiloW-HR ; ref:hasExternalReference b:r1 .
b:e2 a brick:Electrical_Energy_Usage_Sensor, brick:Energy_Sensor ; rdfs:label "Energy meter 2" ;
  brick:isPartOf b:F2 ; brick:hasUnit unit:KiloW-HR ; ref:hasExternalReference b:r2 .
b:p1 a brick:Electric_Power_Sensor, brick:Power_Sensor ; rdfs:label "Floor 1 electric power" ;
  brick:isPartOf b:F1 ; brick:hasUnit unit:KiloW ; ref:hasExternalReference b:r3 .
b:p2 a brick:Electric_Power_Sensor, brick:Power_Sensor ; rdfs:label "Floor 2 electric power" ;
  brick:isPartOf b:F2 ; brick:hasUnit unit:KiloW ; ref:hasExternalReference b:r4 .
b:r1 ref:hasTimeseriesId "00000001" ; ref:storedAt b:meters .
b:r2 ref:hasTimeseriesId "00000002" ; ref:storedAt b:meters .
b:r3 ref:hasTimeseriesId "00000003" ; ref:storedAt b:power .
b:r4 ref:hasTimeseriesId "00000004" ; ref:storedAt b:power .
"""
NOW = datetime(2026, 1, 15, 12, 0)
#: What a quarter of an hour of each meter counts, and what each power sensor reads.
E1, E2 = "00000001", "00000002"
P1, P2 = "00000003", "00000004"


class Works(Reader):
    """Two floors whose meters count ``meter`` kWh an hour and whose sensors read ``power`` kW."""

    def __init__(self, meter=(20.0, 12.0), power=(3.0, 2.0), late=()):
        super().__init__()
        self.reads = {E1: meter[0] / 4, E2: meter[1] / 4, P1: power[0], P2: power[1]}
        self.every = {E1: 900, E2: 900, P1: 300, P2: 300}
        #: The hours, by their place in the period, that caught one reading more than usual.
        self.late = set(late)

    async def stats(self, points, start, end, *a, **k):
        end, out = min(end, NOW), {}
        for p in points:
            each, value = self.every[p.uuid], self.reads[p.uuid]
            n = int((end - start).total_seconds() // each)
            if n > 0:
                last = start + timedelta(seconds=each * (n - 1))
                out[p.uuid] = Stat(n, value, value, value, value * n, start, last)
        return out, {}

    async def buckets(self, points, start, end, seconds, **k):
        end, out = min(end, NOW), {}
        for p in points:
            each, value = self.every[p.uuid], self.reads[p.uuid]
            slices = []
            for i in range(int((end - start).total_seconds() // seconds)):
                n = int(seconds // each) + (1 if seconds == 3600 and i in self.late else 0)
                # A reading differs a little from the next, so that no series passes for a counter.
                slices.append(Bucket(i, n, value + 0.01 * (i % 2), value, value))
            out[p.uuid] = slices
        return {u: b for u, b in out.items() if b}, {}

    async def newest(self, points, *a, **k):
        return {p.uuid: Newest(self.reads[p.uuid], NOW) for p in points}, {}


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


@pytest.fixture(scope="module")
def graph():
    from rdflib import Graph

    g = Graph()
    g.parse(data=TTL, format="turtle")
    return g


@pytest.fixture
def ask(graph):
    def make(tool, reader, question="", **arguments):
        box = tb.Toolbox(
            sparql=runner(graph),
            reader=reader,
            namespace=NS,
            building_id="bx",
            tz="Europe/London",
            now=lambda: NOW,
            question=question,
        )
        return asyncio.run(box.call(tool, arguments))

    return make


YESTERDAY = {"start": "2026-01-14T00:00", "end": "2026-01-15T00:00"}


def test_the_power_of_a_day_hour_by_hour_is_what_the_meters_counted(ask):
    got = ask("read_over_time", Works(), place="the building", quantity="electric power",
              every="hour", **YESTERDAY)  # fmt: skip
    assert got["status"] == tb.OK and got["unit"] == "kW"
    assert got["read_as"] == tb.BY_THE_METERS
    assert 31.9 < got["highest"]["average"] < 32.2  # 20 and 12 kWh in the hour, and not 3 and 2 kW


def test_sensors_that_agree_with_the_meters_are_left_as_they_are(ask):
    got = ask("read_over_time", Works(power=(19.0, 11.0)), place="the building",
              quantity="electric power", every="hour", **YESTERDAY)  # fmt: skip
    assert got["status"] == tb.OK and "read_as" not in got
    assert 29.9 < got["highest"]["average"] < 30.1


def test_floors_in_order_of_power_are_all_read_from_their_meters(ask):
    got = ask("rank_places", Works(), quantity="electric power", of="floors", **YESTERDAY)
    assert [round(f["value"]) for f in got["floors"]] == [20, 12]
    assert {f["read_from"] for f in got["floors"]} == {tb.BY_THE_METERS}


def test_one_floor_that_differs_takes_both_from_the_meters(ask):
    """Floor 1's sensor is right and floor 2's covers a part: 19 kW beside 2 is no comparison."""
    got = ask("compare", Works(power=(19.0, 2.0)), quantity="electric power",
              sides=[{"place": "floor 1", **YESTERDAY}, {"place": "floor 2", **YESTERDAY}])  # fmt: skip
    assert [round(s["average"]) for s in got["sides"]] == [20, 12]


def test_what_is_usual_and_how_now_stands_to_it_are_of_the_meters(ask):
    usual = ask("what_is_usual", Works(), quantity="electric power", place="the building")
    assert round(usual["usual"]) == 32 and usual["unit"] == "kW"
    assert {round(v) for v in usual["usual_by_hour"].values()} == {32}
    beside = ask("compare_with_usual", Works(), quantity="electric power", place="the building")
    assert round(beside["average"]) == round(beside["usual_average"]) == 32


def test_an_hour_that_caught_one_reading_more_is_no_more_than_the_others(ask):
    reader = Works(late=(3, 17))
    got = ask("read_over_time", reader, place="the building", quantity="energy", every="hour",
              **YESTERDAY)  # fmt: skip
    assert 32.5 < got["lowest"]["total"] <= got["highest"]["total"] < 32.8  # 98 readings, by 24
    assert not any("in_part" in s for s in got["slices"])


@pytest.mark.parametrize(
    "counts, evened",
    [
        ([4, 4, 5, 4, 4, 3, 4], [4, 4, 4, 4, 4, 4, 4]),
        ([4, 4, 2, 4, 4], [4, 4, 2, 4, 4]),  # half of them are missing: that hour is read in part
        ([2, 2, 1, 2, 3], [2, 2, 1, 2, 2]),  # one of two is half
        ([96, 96, 97, 95], [96, 96, 97, 95]),  # a day: one reading is a hundredth of it
        ([4, 5], [4, 5]),  # too few to say what is usual
    ],
)
def test_slices_are_evened_by_one_reading_and_no_more(counts, evened):
    got = metered.evened([Bucket(i, n, 2.5) for i, n in enumerate(counts)], lambda i: True)
    assert [b.n for b in got] == evened and {b.mean for b in got} == {2.5}


def test_the_hours_of_an_early_meter_add_up_to_what_it_counted():
    """99 readings in a day: with four an hour, the day's average power was above its peak."""
    day = [Bucket(i, 5 if i % 8 == 3 else 4, 1.6) for i in range(24)]
    hours = [b.n * b.mean for b in metered.evened(day, lambda i: True)]
    assert sum(hours) == pytest.approx(99 * 1.6) and max(hours) == pytest.approx(min(hours))


def test_the_average_of_a_day_is_not_above_its_peak(ask):
    reader = Works(late=(3, 11, 17))
    by_hour = ask("read_over_time", reader, place="the building", quantity="electric power",
                  every="hour", **YESTERDAY)  # fmt: skip
    day = ask("read_period", reader, place="the building", quantity="electric power", **YESTERDAY)
    assert day["average"] <= by_hour["highest"]["average"] + 0.01


def test_weeks_in_a_closure_are_not_what_is_usual(ask, monkeypatch):
    shut = {"closed": "the whole building", "from": "", "to": "", "why": "holiday", "_whole": True,
            "_floor": None}  # fmt: skip
    plain = ask("compare_with_usual", Works(), quantity="energy", place="the building")
    last = plain["earlier_periods"][0]
    shut.update({"from": last["from"], "to": last["to"]})

    async def _between(tools, start, end):
        return [shut]

    monkeypatch.setattr(tb.closures, "between", _between)
    got = ask("compare_with_usual", Works(), quantity="energy", place="the building")
    assert got["left_out_because_the_building_was_closed"] == [last["from"][:10]]
    assert last["from"] not in [r["from"] for r in got["earlier_periods"]]
    assert "this_period_is_in_a_closure" not in got


def test_an_hour_that_is_not_over_is_not_made_whole():
    got = metered.evened(
        [Bucket(i, 4, 1.0) for i in range(5)] + [Bucket(5, 3, 1.0)], lambda i: i < 5
    )
    assert got[-1].n == 3


def test_a_late_reading_is_no_spike():
    hours = [Bucket(i, 5 if i == 180 else 4, 1.5 + 0.01 * (i % 3)) for i in range(192)]
    found, _largest = spikes.rises(spikes._figures(hours, True, 191), 168, 191)
    assert not found


# ------------------------------------------------------------------ the words of an answer


@pytest.mark.parametrize(
    "said, first_turn, kept",
    [
        ("Here's the corrected answer:\n\nThe lifts are in the lobby.", True, "The lifts"),
        ("Here\u2019s the corrected and complete answer: the lifts work.", False, "The lifts"),
        ("I need to correct my earlier answer. The limit is 0.95.", True, "The limit"),
        ("**Here is the full corrected answer:**\n\nFloor 2 has it.", True, "Floor 2"),
        # Said of an answer that the person has read, and so it stays.
        ("I need to correct my earlier answer. The limit is 0.95.", False, "I need to"),
        ("Here is the list of rooms: 1.1 and 2.1.", True, "Here is the list"),
        ("The corrected meter reading is 12 kWh.", True, "The corrected meter"),
    ],
)
def test_an_answer_says_nothing_of_its_own_correction(said, first_turn, kept):
    assert agent_loop.the_answer_alone(said, first_turn=first_turn).startswith(kept)


def test_the_next_day_of_something_past_is_no_date_to_come(monkeypatch):
    monkeypatch.setattr(second_attempt, "_today", lambda: "2026-12-31")
    past = "A seal leak was logged on 11 July 2026 and resolved the next day."
    assert second_attempt.with_the_dates_gone_by(past) == past
    gone = "The next collection is on 19 September 2026."
    assert second_attempt.with_the_dates_gone_by(gone) != gone


@pytest.mark.parametrize(
    "question, a_file",
    [
        ("Can I open it on my phone or do I need to download something?", False),
        ("Do I have to download an app for this?", False),
        ("Do I need to download something to use this?", False),
        ("Download last week's CO2 for room 1.1", True),
        ("I need to download the work orders", True),
        ("Can you give me the open work orders as a file?", True),
    ],
)
def test_an_app_to_install_is_no_file_to_make(monkeypatch, question, a_file):
    monkeypatch.setattr(drawn, "enabled", lambda: True)
    assert (drawn.asked(question) == drawn.FILE) is a_file
    if not a_file:
        assert not first_attempt._for_a_lane_that_makes_it(question)


@pytest.mark.parametrize(
    "question, judged",
    [
        ("Is the building experiencing any electrical inefficiencies?", True),
        ("Is the power supply stable?", True),
        ("What is the voltage now?", False),
    ],
)
def test_whether_a_thing_runs_well_is_held_against_the_documents(question, judged):
    assert should_be.judges(question) is judged


def _looked(text):
    return {"ran": True, "accepted": True, "text": text, "steps": [], "kind": {"kind": "answered"}}


def test_a_general_question_the_records_do_not_cover_goes_to_general_knowledge():
    question = "What is the difference between a load bearing wall and a partition wall?"
    lacks = "The building's records don't cover the difference between the two, so I can't say."
    left = first_attempt._left_to_general_knowledge(question, _looked(lacks), "sensor_data")
    assert left.get(first_attempt.IN_GENERAL) and not left["accepted"]
    # A question of this building keeps its answer, which goes on with what is recorded.
    here = first_attempt._left_to_general_knowledge(
        "How long will the lift in this building last?", _looked(lacks), "sensor_data"
    )
    assert here["accepted"]


def test_a_date_still_to_come_is_found_as_before():
    assert question_notes.next_is_gone("next due 2026-09-19", ["2026-09-19"], "2026-12-31")


@pytest.mark.parametrize(
    "question, avoided",
    [
        ("How much CO2 did the solar arrays avoid in each quarter?", True),
        ("What emissions did the panels avoid last month?", True),
        ("How much carbon has the PV saved this year?", True),
        ("How much CO2 is displaced by what the turbine generates?", True),
        ("What were our emissions last month?", False),
        ("What CO2 level should we avoid?", None),
        ("How do I avoid CO2 building up in Room 2.1?", None),
        ("Is the CO2 high in Room 2.1?", None),
    ],
)
def test_what_a_generator_avoided_is_read_from_what_it_generated(question, avoided):
    """Told that no factor is on record, which every electricity reading comes with."""
    from orchestrator.services.agent import question_notes as qn
    from orchestrator.services.utility_cost import asks_for_carbon

    assert asks_for_carbon(question) is (avoided is not None)
    if avoided is not None:
        assert bool(qn._AVOIDED_RE.search(question)) is avoided
