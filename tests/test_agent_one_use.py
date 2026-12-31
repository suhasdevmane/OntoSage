"""The energy of the lifts is the lifts' own, and never the building's under their name.

Round of 28 December 2026. "Lift energy" asked of a building came back as the electricity of its
floors, called lift energy; "lighting energy" and "server room electricity" the same, and "solar
power" was what the building uses. One in five of the energy questions people wrote before there
was a system names a machine or a use. The building is a small one in memory.
"""

import asyncio

import pytest

from orchestrator.services.agent import first_attempt, one_use
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest
from tests.building_files import runner
from tests.test_agent_metered import DAY, NOW, NS, TTL, quarter_hours
from tests.test_agent_toolbox import Policy, Reader

pytestmark = pytest.mark.unit

MORE = """
b:Mill <http://ontosage.org/capabilities#gridCarbonIntensity> 200.0 .
b:Lift2 a brick:Elevator ; rdfs:label "Passenger Lift" ; brick:isPartOf b:Mill .
b:p2 a brick:Electrical_Power_Sensor, brick:Active_Power_Sensor ; rdfs:label "Passenger Lift power" ;
  brick:isPointOf b:Lift2 ; brick:hasUnit unit:KiloW ; ref:hasExternalReference b:r7 .
b:Roof a brick:PV_Panel ; rdfs:label "Roof array" ; brick:isPartOf b:Mill .
b:p3 a brick:Electrical_Power_Sensor, brick:Active_Power_Sensor ; rdfs:label "Roof array output" ;
  brick:isPointOf b:Roof ; brick:hasUnit unit:KiloW ; ref:hasExternalReference b:r8 .
b:Air2 a brick:AHU, brick:Equipment ; rdfs:label "Air handler 2" ; brick:isPartOf b:F2 .
b:Damper2 a brick:Damper, brick:Equipment ; rdfs:label "Air handler 2 damper" ; brick:isPartOf b:F2 .
b:s1 a brick:Fan_On_Off_Status, brick:Status ; rdfs:label "Air handler 2 fan state" ;
  brick:isPointOf b:Air2 ; ref:hasExternalReference b:r11 .
b:s2 a brick:Damper_Position_Sensor, brick:Sensor ; rdfs:label "Air handler 2 damper position" ;
  brick:isPointOf b:Damper2 ; ref:hasExternalReference b:r12 .
b:p4 a brick:Electrical_Power_Sensor, brick:Active_Power_Sensor ; rdfs:label "AHU Power 2" ;
  brick:isPartOf b:F2 ; brick:hasUnit unit:KiloW ; ref:hasExternalReference b:r9 .
b:Tank a brick:Domestic_Hot_Water_System ; rdfs:label "Hot water tank" ; brick:isPartOf b:Mill .
b:w1 a brick:Water_Flow_Sensor, brick:Flow_Sensor, brick:Sensor ; rdfs:label "Hot water flow" ;
  brick:isPointOf b:Tank ; ref:hasExternalReference b:r10 .
b:r7 ref:hasTimeseriesId "00000007" ; ref:storedAt b:meters .
b:r8 ref:hasTimeseriesId "00000008" ; ref:storedAt b:meters .
b:r9 ref:hasTimeseriesId "00000009" ; ref:storedAt b:meters .
b:r10 ref:hasTimeseriesId "00000010" ; ref:storedAt b:meters .
b:r11 ref:hasTimeseriesId "00000011" ; ref:storedAt b:meters .
b:r12 ref:hasTimeseriesId "00000012" ; ref:storedAt b:meters .
"""


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


@pytest.fixture(scope="module")
def graph():
    from rdflib import Graph

    g = Graph()
    g.parse(data=TTL + MORE, format="turtle")
    return g


@pytest.fixture
def ask(graph):
    def make(tool, reader, policy=None, question="", **arguments):
        box = tb.Toolbox(
            sparql=runner(graph),
            reader=reader,
            namespace=NS,
            building_id="bx",
            tz="Europe/London",
            now=lambda: NOW,
            **({"policy": policy} if policy else {}),
        )
        box.question = question
        return asyncio.run(box.call(tool, arguments))

    return make


def _reader(**newest):
    everything = {f"{n:08d}": quarter_hours(4.0) for n in (1, 2)}
    everything.update({f"{n:08d}": quarter_hours(1.0) for n in (3, 7, 8, 9)})
    return Reader(stats=everything, newest={k: Newest(v, NOW) for k, v in newest.items()} or None)


@pytest.mark.parametrize(
    "said, use",
    [
        ("lift energy", "the lifts"),
        ("energy used by the elevators", "the lifts"),
        ("EV charging electricity", "car charging"),
        ("solar_power", "the solar panels"),
        ("lighting energy", "the lighting"),
        ("server room electricity", "the computers and servers"),
        ("chiller power", "the cooling"),
        ("hot water use", "the hot water"),
        ("kitchen water", "the kitchens"),
    ],
)
def test_a_quantity_names_the_use_it_is_of(said, use):
    assert one_use.named(said).said == use


@pytest.mark.parametrize(
    "said",
    ["electricity", "energy", "water", "gas", "power factor", "fan speed", "light level",
     "boiler temperature", "lift status", "ventilation", "supply air flow", "light", ""],
)  # fmt: skip
def test_the_rest_is_not_the_energy_of_one_use(said):
    assert one_use.named(said) is None


def test_the_lifts_are_read_at_their_own_meters_and_added_up(ask):
    r = ask("read_period", _reader(), place="the building", quantity="lift energy", **DAY)
    assert r["status"] == "ok"
    assert [(e["name"], e["total"], e["unit"]) for e in r["each"]] == [
        ("Goods Lift", 24.0, "kWh"),
        ("Passenger Lift", 24.0, "kWh"),
    ]
    assert (r["together"], r["unit"]) == (48.0, "kWh")


def test_what_the_lifts_emit_is_worked_out_with_the_building_s_own_factor(ask):
    """It was said that no carbon factor is held, which the model of the building gives."""
    asked = "What's the carbon cost of running the lifts?"
    lifts = dict(place="the building", quantity="lift energy", **DAY)
    r = ask("read_period", _reader(), question=asked, **lifts)
    factor = r["emissions"]["grams_per_kwh"]
    assert r["emissions"]["kg_co2e"] == round(48.0 * factor / 1000, 1)
    assert "emissions" not in ask("read_period", _reader(), question="lift energy?", **lifts)


@pytest.mark.parametrize(
    "question, reads",
    [
        ("what's the carbon cost of running the lifts", "lifts electricity"),
        ("How much does it cost to run the lighting?", "lighting electricity"),
        ("How much do the lifts cost to maintain?", ""),
        ("Would new lights cost less to run?", ""),
        ("What is the carbon footprint of the building?", ""),
    ],
)
def test_what_running_a_use_costs_reads_its_meters(question, reads):
    known = first_attempt._what_a_use_costs(question)
    assert [a["quantity"] for _t, a in known] == ([reads] if reads else [])


def test_the_building_itself_is_still_its_floors(ask):
    r = ask("read_period", _reader(), place="the building", quantity="electricity", **DAY)
    assert r["total"] == 768.0


def test_a_use_nobody_meters_is_said_to_be_so(ask):
    r = ask("read_period", _reader(), place="the building", quantity="lighting energy", **DAY)
    assert r["status"] == "nothing_matched"
    assert "meters the lighting separately" in r["note"]
    assert "total" not in r and "768" not in str(r)
    assert set(r["metered_by_themselves"]) == {"the lifts", "the solar panels", "the ventilation"}


def test_what_the_panels_make_is_not_what_the_building_uses(ask):
    r = ask("read_period", _reader(), place="the building", quantity="solar energy", **DAY)
    assert (r["each"][0]["total"], r["each"][0]["unit"]) == (24.0, "kWh")
    assert "generate" in r["what_it_is"]


def test_a_floor_without_the_use_is_told_where_it_is(ask):
    r = ask("read_period", _reader(), place="Floor 1", quantity="ventilation energy", **DAY)
    assert r["status"] == "nothing_matched"
    assert r["there_are_some_elsewhere"] == ["AHU Power 2"]


def test_a_machine_whose_meter_hangs_on_its_floor_is_read_there(ask):
    r = ask("read_now", _reader(**{"00000009": 0.5}), place="Air handler 2", quantity="power")
    assert r["status"] == "ok" and r["each"][0]["value"] == 0.5
    assert "where Air handler 2 is" in r["note"]


def test_a_damper_is_not_the_air_handler_it_is_named_after(ask):
    r = ask(
        "read_now", _reader(**{"00000009": 0.5}), place="Air handler 2 damper", quantity="power"
    )
    assert r["status"] == "nothing_matched"


def test_all_of_a_use_may_be_given_as_the_place_and_one_unknown_machine_may_not(ask):
    now = {"00000003": 1.0, "00000007": 2.0}
    r = ask("read_now", _reader(**now), place="the lifts", quantity="power")
    assert (r["together"], r["unit"]) == (3.0, "kW")
    r = ask("read_now", _reader(**now), place="Lift 9", quantity="power")
    assert r["status"] != "ok"


def test_a_flow_without_a_unit_is_not_given_the_unit_of_a_meter(ask):
    r = ask("read_now", _reader(**{"00000010": 12.0}), place="the building", quantity="hot water")
    line = r["each"][0]
    assert (line["value"], line["unit"]) == (12.0, "L/min")


def test_a_policy_that_refuses_a_machine_refuses_its_use(ask):
    refuses = Policy(refuse="one meter is of one tenant")
    r = ask("read_period", _reader(), policy=refuses, place="the building",
            quantity="lift energy", **DAY)  # fmt: skip
    assert "each" not in r and "48" not in str(r)


@pytest.mark.parametrize(
    "question, quantity",
    [
        ("What did we spend on electricity for the lifts last month?", "lifts electricity"),
        ("What did we spend on electricity last month?", ""),
        ("What did the showers cost us in water?", "showers water"),
        ("How much did we spend on hot water?", "hot water"),
    ],
)
def test_the_use_a_whole_question_is_about(question, quantity):
    assert one_use.asked_in(question) == quantity


def test_what_the_lights_take_at_night_is_not_first_read_as_the_building():
    night = "How much electricity do the lights use when we are closed?"
    whole = "How much electricity do we use when we are closed?"
    assert first_attempt._used_while_closed(night) == []
    assert first_attempt._used_while_closed(whole)


@pytest.mark.parametrize("said", ["reactive power", "electricity price", "sound frequency"])
def test_a_word_that_makes_another_quantity_of_it_is_not_dropped(ask, said):
    """The map calls electricity "energy submeter": "reactive power" shared no word with it."""
    from orchestrator.services.sensor_binder import detect_quantities

    assert tb._said_beyond(said, detect_quantities(said, None, None))
    assert not tb._said_beyond("stuffiness", detect_quantities("stuffiness", None, None))


def test_the_electricity_of_a_floor_is_not_given_as_its_reactive_power(ask):
    r = ask("read_now", _reader(**{"00000001": 4.0}), place="Floor 1", quantity="reactive power")
    assert r["read_was"] == "the electricity used"
    assert "never give this figure as 'reactive power'" in r["not_measured"]
