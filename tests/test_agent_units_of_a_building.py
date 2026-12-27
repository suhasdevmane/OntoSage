"""Readings in the units a building really uses.

The standards are written in °C and the shared config names °C for a temperature that states no
unit. A building read in °F was told no recommended range, had its readings taken for impossible
ones, and had no way to say "ours are °F" but on every sensor. Two sensors in different units were
set beside each other as they were (BUG-2177).
"""

import asyncio
import os
from datetime import datetime, timedelta

import pytest

from orchestrator.services import modality_units
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import judgement
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest, Stat
from tests.building_files import runner

pytestmark = pytest.mark.unit

NS = "http://example.net/mill#"
NOW = datetime(2026, 8, 12, 9, 0)
#: What each series holds, in its own unit. 77 °F is 25 °C.
HELD = {"u-a": 77.0, "u-b": 23.0, "u-c": 68.0, "u-d": 40.0}


def ttl(unit_b="unit:DEG_C", unit_d=""):
    def room(n, unit):
        said = f"brick:hasUnit {unit} ;" if unit else ""
        return f"""m:r{n} a brick:Room ; rdfs:label "Room {n}" ; brick:isPartOf m:f1 .
m:t{n} a brick:Zone_Air_Temperature_Sensor ; rdfs:label "T{n}" ; brick:isPointOf m:r{n} ; {said}
  ref:hasExternalReference [ ref:hasTimeseriesId "u-{n}" ] ."""

    rooms = [room("a", "unit:DEG_F"), room("b", unit_b), room("c", "unit:DEG_F"), room("d", unit_d)]
    return f"""@prefix m: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> . @prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
m:mill a brick:Building ; rdfs:label "The Mill" .
m:f1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf m:mill .
""" + "\n".join(
        rooms
    )


class Reader:
    """Readings as the stores hold them, and the limit each sensor was asked with."""

    impossible = 0

    def __init__(self):
        self.limits = {}

    async def newest(self, points, start, end):
        held = {p.uuid: HELD[p.uuid] for p in points}
        ok = {p.uuid: p.band is None or p.band[0] <= HELD[p.uuid] <= p.band[1] for p in points}
        at = NOW - timedelta(minutes=2)
        return {u: Newest(v, at, possible=ok[u]) for u, v in held.items()}, {}

    async def stats(self, points, start, end, above=None):
        self.limits.update({p.uuid: above for p in points})
        out = {}
        for p in points:
            v = HELD[p.uuid]
            over = 0 if above is None else 10 * (v > above)
            out[p.uuid] = Stat(10, v - 1, v + 1, v, 10 * v, start, end, over)
        return out, {}

    async def reached_at(self, point, value, start, end):
        return None

    async def beside(self, point, start, end):
        return None, None

    async def left_out(self, points, start, end):
        return 0


@pytest.fixture(autouse=True)
def fresh_copies(monkeypatch):
    monkeypatch.setattr(modality_units, "_STATED", {})
    monkeypatch.setattr("shared.building_paths.resolve_building_file", lambda *a, **k: None)
    cat.invalidate()
    reg.invalidate()
    yield
    cat.invalidate()
    reg.invalidate()


@pytest.fixture
def says(monkeypatch, tmp_path):
    """The building's own building.yaml, with what it says of its units."""

    def write(text):
        path = tmp_path / "building.yaml"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setattr("shared.building_paths.resolve_building_file", lambda *a, **k: path)

    return write


def box_of(model, reader=None):
    from rdflib import Graph

    async def none():
        return []

    g = Graph()
    g.parse(data=model, format="turtle")
    return tb.Toolbox(
        sparql=runner(g),
        reader=reader or Reader(),
        record_classes=none,
        namespace=NS,
        building_id="mill",
        tz="UTC",
        now=lambda: NOW,
    )


def ask(box, tool, **kw):
    return asyncio.run(box.call(tool, kw))


# --- said once for the building ------------------------------------------------------------------


def test_a_building_says_once_what_its_sensors_read_in(says):
    says('units:\n  temperature: "°F"\n  outside air temperature: DEG_C\n  air_flow: cfm\n')
    assert modality_units.stated_unit(["Zone_Air_Temperature_Sensor"]) == "°F"
    assert modality_units.stated_unit(["Supply_Air_Flow_Sensor"]) == "cfm"
    assert modality_units.stated_unit(["Outside_Air_Temperature_Sensor"]) == "°C"
    assert modality_units.stated_unit(["CO2_Level_Sensor"]) == ""
    assert modality_units.unit_for_sensor("brick:Zone_Air_Temperature_Sensor", "T1") == "°F"


@pytest.mark.parametrize("text", ["", "units:\n", "units: warm\n", "units: [a, b]\n"])
def test_a_building_that_says_nothing_of_units_is_read_as_before(says, text):
    says(text)
    assert modality_units.units_of_the_building() == {}


def test_a_sensor_that_states_its_unit_is_believed_before_the_building(says):
    says('units:\n  temperature: "°F"\n')
    box = box_of(ttl())
    assert ask(box, "read_now", place="Room b", quantity="temperature")["unit"] == "°C"
    told = ask(box, "read_now", place="Room d", quantity="temperature")
    assert (told["unit"], told["value"]) == ("°F", 40.0)


# --- judged in the unit it is read in ------------------------------------------------------------


def test_the_recommended_range_is_given_in_the_unit_of_the_reading():
    here = judgement.recommended("temperature", "°C", {"value": 25.0})
    there = judgement.recommended("temperature", "°F", {"value": 77.0})
    assert there["unit"] == "°F" and there["value_is"] == here["value_is"]
    assert there["to"] == pytest.approx(here["to"] * 1.8 + 32, abs=0.06)
    assert judgement.recommended("temperature", "ppm", {"value": 1.0}) is None


def test_a_reading_in_fahrenheit_is_not_an_impossible_one_in_celsius():
    bands = {"Air_Temperature_Sensor": (3, (-10.0, 60.0), "°C")}
    low, high = cat._band_of(["Air_Temperature_Sensor"], "DEG_F", "", bands)
    assert low == pytest.approx(14.0) and high == pytest.approx(140.0)
    assert cat._band_of(["Air_Temperature_Sensor"], "PPM", "", bands) is None


# --- set beside each other in one unit -----------------------------------------------------------


def test_rooms_read_in_different_units_are_ranked_in_one():
    told = ask(box_of(ttl()), "rank_places", quantity="temperature", start="", end="")
    order = [(r["room"], r["value"]) for r in told["rooms"]]
    assert told["unit"] == "°F"
    assert order[:3] == [("Room d", 104.0), ("Room a", 77.0), ("Room b", 73.4)]  # d: 40 °C


def test_a_sensor_without_a_unit_reads_in_that_of_the_others_of_its_kind():
    told = ask(box_of(ttl(unit_b="unit:DEG_F")), "read_now", place="Room d", quantity="temperature")
    assert (told["unit"], told["value"]) == ("°F", 40.0)


def test_only_what_differs_by_country_is_taken_from_the_others():
    """A bay counter is an Occupancy_Count_Sensor like the ones that count people."""
    rows = [
        (["Occupancy_Count_Sensor"], "", "People in Room 1 [persons]"),
        (["Zone_Air_Temperature_Sensor"], "DEG_F", ""),
        (["Lighting_Color_Temperature_Sensor"], "K", ""),
        (["Supply_Air_Flow_Sensor"], "FT3-PER-MIN", ""),
        (["Static_Pressure_Sensor"], "PA", ""),
        (["Static_Pressure_Sensor"], "IN_H2O", ""),
    ]
    assert cat._units_by_kind(rows) == {"temperature": "°F", "supply_air_flow_sensor": "cfm"}


def test_a_limit_reaches_each_sensor_in_the_sensors_own_unit():
    reader = Reader()
    box = box_of(ttl(), reader)
    asyncio.run(
        box._figures_by_room(
            asyncio.run(box._map()),
            asyncio.run(box._map()).rooms_on(None),
            asyncio.run(box._specs("temperature")),
            (NOW - timedelta(hours=2), NOW),
            "average",
            75.2,
        )
    )
    assert reader.limits["u-a"] == 75.2 and reader.limits["u-b"] == pytest.approx(24.0)


def test_a_room_measured_in_something_else_is_left_out_and_named():
    told = ask(box_of(ttl(unit_b="unit:PERCENT")), "rank_places", quantity="temperature")
    assert "Room b" not in [r["room"] for r in told["rooms"]]
    assert "Room b" in told["not_in_these_figures"]


def test_two_rooms_are_compared_in_one_unit():
    sides = [{"place": "Room a"}, {"place": "Room b"}]
    told = ask(box_of(ttl()), "compare", quantity="temperature", sides=sides)
    assert told["highest"] == "Room a" and told["difference"] == pytest.approx(3.6)


def test_what_cannot_be_put_in_one_unit_is_not_compared():
    sides = [{"place": "Room a"}, {"place": "Room b"}]
    box = box_of(ttl(unit_b="unit:PERCENT"))
    told = ask(box, "compare", quantity="temperature", sides=sides)
    assert told["status"] == tb.NOTHING_MATCHED and "different units" in told["note"]


def test_the_settings_files_are_not_looked_up_again_for_every_sensor(monkeypatch):
    """Two milliseconds on a mounted folder, times 3,500 sensors, was seven seconds (BUG-2181)."""
    from orchestrator.services.deliberation import coverage_audit
    from shared import building_paths

    asked = []
    found = building_paths.resolve_building_file

    def counting(*a, **k):
        asked.append(a)
        return found(*a, **k)

    monkeypatch.setattr(modality_units, "_STATED", {})
    monkeypatch.setattr(coverage_audit, "_MODALITY_CACHE", {})
    monkeypatch.setattr(building_paths, "resolve_building_file", counting)
    monkeypatch.setattr(coverage_audit, "resolve_building_file", counting)
    for n in range(200):
        modality_units.unit_for_sensor("Zone_Air_Temperature_Sensor", f"Room {n} temperature")
    assert len(asked) <= 4


def test_an_edited_settings_file_is_read_again(monkeypatch, tmp_path):
    from orchestrator.services.deliberation import coverage_audit
    from shared import building_paths

    path = tmp_path / "building.yaml"
    path.write_text('units:\n  temperature: "°F"\n', encoding="utf-8")
    monkeypatch.setattr(modality_units, "_STATED", {})
    monkeypatch.setattr(building_paths, "resolve_building_file", lambda *a, **k: path)
    assert modality_units.stated_unit(["Air_Temperature_Sensor"], "x") == "°F"
    path.write_text("units:\n  temperature: K\n", encoding="utf-8")
    os.utime(path, (1, 1))
    monkeypatch.setattr(coverage_audit, "LOOKS_AGAIN_AFTER_S", 0.0)
    assert modality_units.stated_unit(["Air_Temperature_Sensor"], "x") == "K"


def reads_in(cls, label, unit=""):
    """The unit an answer would print for one sensor of this class and name."""
    return tb.Toolbox._unit(
        cat.Point(f"{NS}x", label, (cls, "Point", "Sensor"), "u-x", "", unit, ()), ()
    )


@pytest.mark.parametrize(
    "label, unit",
    [
        ("Lift 1 power", "kW"),  # says nothing: the usual one
        ("Lift 1 power (W)", "W"),  # was taken for kW, a thousand times too much
        ("Lift 1 power (kW)", "kW"),
        ("Lift power (Lift 1)", "kW"),  # brackets that hold no unit
        ("Lift power (C)", "kW"),  # a letter that is a unit of something else
        ("Lift power (MW)", "MW"),
    ],
)
def test_a_unit_in_round_brackets_at_the_end_of_a_name_is_read(label, unit):
    assert reads_in("Electric_Power_Sensor", label) == unit


def test_a_unit_on_the_sensor_is_believed_before_one_in_round_brackets():
    assert reads_in("Electric_Power_Sensor", "Lift 1 power (W)", "KiloW") == "kW"


def test_a_room_letter_in_round_brackets_is_no_unit():
    """'(A)' is a part of a building far more often than it is amperes."""
    from orchestrator.services.aggregate_support import resolve_unit, unit_in_round_brackets

    assert unit_in_round_brackets("Meeting Room 2 (A)") == ""
    assert resolve_unit("", "Meeting Room 2 (A)") == ("", "")
    assert unit_in_round_brackets("Zone 4 temperature (F)", "°C") == "°F"
