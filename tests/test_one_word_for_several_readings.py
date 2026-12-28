"""A word that covers several readings is read as each of them, and the log can be narrowed.

Plan of 24 December 2026, v3, step S5: BUG-1915 to BUG-1919. The building is a small one in
memory with the sensors of an ordinary air-quality node, typed the way Brick types them: every
one of them is an Air_Quality_Sensor, and PM1 and PM2.5 are both Particulate_Matter_Sensors.
"""

import asyncio
import math
from datetime import datetime, timedelta

import pytest

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import together
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Bucket, Newest
from tests.building_files import runner
from tests.test_agent_toolbox import Log, Reader

pytestmark = pytest.mark.unit

NS = "http://example.org/n#"
_AIR = "brick:Air_Quality_Sensor, brick:Sensor"
_KINDS = (
    ("pm1", "PM1_Level_Sensor", f"brick:Particulate_Matter_Sensor, {_AIR}", "PM1 node", "1"),
    ("pm25", "PM2.5_Level_Sensor", f"brick:Particulate_Matter_Sensor, {_AIR}", "PM2.5 node", "2"),
    ("co2", "CO2_Level_Sensor", _AIR, "CO2 node", "3"),
    ("tvoc", "TVOC_Level_Sensor", _AIR, "TVOC node", "4"),
    ("no2", "NO2_Level_Sensor", _AIR, "NO2 node", "6"),
    ("ppl", "Occupancy_Count_Sensor", "brick:Occupancy_Sensor, brick:Sensor", "People", "5"),
)
_BRICK = "https://brickschema.org/schema/Brick#"
TTL = f"""@prefix b: <{NS}> . @prefix brick: <{_BRICK}> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:Mill a brick:Building ; rdfs:label "The Mill" .
b:F1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf b:Mill .
b:R1.1 a brick:Office ; rdfs:label "Room 1.1" ; brick:isPartOf b:F1 .
""" + "\n".join(
    f'b:{k} a <{_BRICK}{c}>, {more} ; rdfs:label "{label}" ; brick:hasLocation b:R1.1 ; '
    f'ref:hasExternalReference b:r{n} .\nb:r{n} ref:hasTimeseriesId "0000000{n}" ; '
    f"ref:storedAt b:s ."
    for k, c, more, label, n in _KINDS
)
NOW = datetime(2026, 8, 12, 9, 0)
WEEK = {"start": "2026-08-10T00:00", "end": "2026-08-11T23:59"}


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


@pytest.fixture
def ask():
    from rdflib import Graph

    g = Graph()
    g.parse(data=TTL, format="turtle")

    async def none():
        return []

    def _ask(tool, reader=None, events=None, **arguments):
        box = tb.Toolbox(
            sparql=runner(g),
            reader=reader or Reader(),
            record_classes=none,
            namespace=NS,
            building_id="bx",
            tz="Europe/London",
            now=lambda: NOW,
            events=events,
        )
        return asyncio.run(box.call(tool, arguments))

    return _ask


def newest(**values):
    ids = {k: f"0000000{n}" for k, _, _, _, n in _KINDS}
    return Reader(newest={ids[k]: Newest(v, NOW) for k, v in values.items()})


# --- one word, several readings ------------------------------------------------------------------


def test_pm25_is_not_read_from_the_pm1_sensor(ask):
    got = ask("read_now", newest(pm1=9.0, pm25=20.0), place="Room 1.1", quantity="PM2.5")
    assert (got["value"], got["sensor"]) == (20.0, "PM2.5 node")
    assert "other_sensors_there" not in got


def test_air_quality_is_each_of_its_readings_in_its_own_unit(ask):
    reader = newest(pm1=9.0, pm25=20.0, co2=924.0, tvoc=299.0, no2=22.0)
    got = ask("read_now", reader, place="Room 1.1", quantity="air quality")
    assert got["status"] == tb.OK and "value" not in got
    read = {r["quantity"]: (r["value"], r["unit"]) for r in got["made_of"]}
    assert read["co2"] == (924.0, "ppm") and read["pm25"][0] == 20.0
    assert "index" not in {unit for _, unit in read.values()}


def test_what_has_a_range_comes_first_and_what_has_no_reading_is_left_out(ask):
    got = ask("read_now", newest(co2=924.0, tvoc=299.0), place="Room 1.1", quantity="air quality")
    ranged = ["recommended_range" in r for r in got["made_of"]]
    assert ranged == sorted(ranged, reverse=True) and len(got["made_of"]) == 2


def test_air_quality_with_no_reading_at_all_is_an_empty_window(ask):
    assert ask("read_now", place="Room 1.1", quantity="air quality")["status"] == tb.NO_ROWS


def test_a_ranking_asks_for_one_of_them(ask):
    got = ask("rank_places", quantity="air quality", order="highest first")
    assert got["status"] == tb.BAD_ARGUMENTS and "co2" in got["error"]


def test_a_room_search_asks_for_one_of_them_too(ask):
    got = ask(
        "find_rooms", newest(co2=900.0), readings=[{"quantity": "air quality", "best": "low"}]
    )
    assert got["status"] == tb.BAD_ARGUMENTS and "how fresh" in got["error"]


@pytest.mark.parametrize("quantity", ["CO2", "PM2.5", "occupancy", "temperature"])
def test_a_quantity_that_is_one_reading_is_left_alone(ask, quantity):
    got = ask(
        "read_now", newest(co2=924.0, pm25=20.0, ppl=2.0), place="Room 1.1", quantity=quantity
    )
    assert "made_of" not in got


# --- two quantities beside each other ------------------------------------------------------------


def hours(of, n=48):
    return [Bucket(i, 4, float(of(i))) for i in range(n)]


def both(a, b):
    return Reader(buckets={"00000005": a, "00000003": b})


ASKED = {"place": "Room 1.1", "quantity": "CO2", "other_quantity": "occupancy", **WEEK}


def test_two_that_move_together_are_said_to_and_no_reason_is_given(ask):
    people = hours(lambda i: 5 + 5 * math.sin(i / 4))
    air = hours(lambda i: 500 + 40 * (5 + 5 * math.sin(i / 4)))
    got = ask("do_they_move_together", both(people, air), **ASKED)
    assert got["status"] == tb.OK, got
    assert got["correlation_r"] == 1.0 and "rise and fall together, strongly" in got["in_words"]
    assert (
        got["hours_with_both"] == got["hours_in_the_period"] == 48
        and "does not show" in got["note"]
    )
    low, high = [v for k, v in got["average_CO2"].items() if k != "unit"]
    assert low < 600 < high


def test_two_that_do_not_are_said_not_to(ask):
    people = hours(lambda i: i % 2)
    air = hours(lambda i: 500 + (i // 2) % 2)
    got = ask("do_they_move_together", both(people, air), **ASKED)
    assert abs(got["correlation_r"]) < 0.2 and "no clear relation" in got["in_words"]


@pytest.mark.parametrize(
    "people, why",
    [(hours(lambda i: i, 6), "too few"), (hours(lambda i: 2), "did not change")],
)
def test_what_cannot_be_worked_out_is_said(ask, people, why):
    got = ask("do_they_move_together", both(people, hours(lambda i: 500 + i)), **ASKED)
    assert got["status"] == tb.NO_ROWS and why in got["note"]


def test_one_quantity_has_no_relation_with_itself(ask):
    got = ask("do_they_move_together", **{**ASKED, "other_quantity": "co2"})
    assert got["status"] == tb.BAD_ARGUMENTS


@pytest.mark.parametrize("r, word", [(-0.8, "opposite ways"), (0.3, "weakly"), (0.1, "no clear")])
def test_a_figure_in_words(r, word):
    assert word in together.in_words(r)


def test_a_question_of_a_relation_is_the_loops():
    asked = "Is there a relationship between occupancy and CO2 in Room 1.1 last week?"
    assert fa.keeps_its_answer("deliberate", asked, {})


# --- the live log, narrowed ----------------------------------------------------------------------


def job(status, priority, trade="fabric", days=3):
    return {
        "subject_uuid": "x",
        "start_dt": NOW - timedelta(days=days),
        "end_dt": None,
        "status": status,
        "attrs": f'{{"priority": "{priority}", "trade": "{trade}"}}',
    }


JOBS = [
    job("open", "high"),
    job("open", "low"),
    job("assigned", "high", "plumbing"),
    job("open", "high", "plumbing"),
    job("done", "high"),
]
AT_ONCE = {"kind": "work order", "start": "2026-08-12T10:00", "end": "2026-08-12T10:00"}


def test_the_log_is_narrowed_by_what_it_holds(ask):
    got = ask("query_events", events=Log(JOBS), where={"priority": "High"}, **AT_ONCE)
    assert got["running_by_status"] == {"open": 2, "assigned": 1, "done": 1}
    assert got["only_those_with"] == {"priority": "High"}


def test_the_open_ones_are_told_apart_from_all_that_is_unfinished(ask):
    where = {"recordStatus": "open", "priority": "high"}
    got = ask("query_events", events=Log(JOBS), where=where, **AT_ONCE)
    assert got["still_running_from_before"] == 2 and got["unfinished_in_any_state"] == 3


def test_the_log_is_counted_by_a_field(ask):
    got = ask("query_events", events=Log(JOBS), count_by="trade", **AT_ONCE)
    assert got["counts"] == {"fabric": 3, "plumbing": 2}


def test_a_field_the_log_lacks_is_not_an_empty_log(ask):
    got = ask("query_events", events=Log(JOBS), where={"contractor": "A"}, **AT_ONCE)
    assert got["status"] == tb.BAD_ARGUMENTS and "priority" in got["error"]


# --- a question that waits for its room ----------------------------------------------------------


def test_the_words_the_tool_returned_are_not_said_to_a_person():
    said = sa.in_plain_words("The tool returned the following examples:", [])
    assert said.startswith("The lookup returned")
    assert sa.in_plain_words("Return the tool to the store.", []) == "Return the tool to the store."


@pytest.mark.parametrize(
    "said, waits",
    [
        ("Which room is your office?", True),
        ("Where are you working?", True),
        ("What would you like to know?", False),
        ("Room 1.1 is at 21 °C.", False),
    ],
)
def test_a_reply_is_waited_for_when_a_place_was_asked(said, waits):
    turns = [{"role": "user", "content": "x"}, {"role": "assistant", "content": said}]
    from types import SimpleNamespace

    messages = [SimpleNamespace(**t) for t in turns] + [SimpleNamespace(role="user", content="y")]
    assert fa.waits_for_a_reply({}, messages) is waits


def test_a_sensor_of_the_word_itself_is_named_beside_the_readings():
    """ "What does the air quality index show?" was told that there is none here."""
    from rdflib import Graph

    more = (
        f'\nb:aq_1 a {_AIR} ; rdfs:label "Air level node 1.1" ; brick:hasLocation b:R1.1 ; '
        'ref:hasExternalReference b:r9 .\nb:r9 ref:hasTimeseriesId "00000009" ; ref:storedAt b:s .'
    )
    g = Graph()
    g.parse(data=TTL + more, format="turtle")

    async def none():
        return []

    given = dict(record_classes=none, namespace=NS, building_id="bx", tz="Europe/London")
    box = tb.Toolbox(
        sparql=runner(g), reader=newest(co2=924.0, pm25=20.0), now=lambda: NOW, **given
    )
    got = asyncio.run(box.call("read_now", {"place": "Room 1.1", "quantity": "air quality"}))
    assert len(got["made_of"]) == 2
    [level] = got["also_measured_as_one_level"]
    assert (
        level.startswith("1 sensors called 'Air level node' on floor 1") and "not recorded" in level
    )
