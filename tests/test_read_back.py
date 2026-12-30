"""What a building manager is told of the files they supplied, before the first question."""

import asyncio
import json
import subprocess
import sys

import pytest

from orchestrator.services import modality_units
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import read_back as rb
from tests.building_files import ROOT, runner

pytestmark = pytest.mark.unit

NS = "http://example.net/barn#"
HEAD = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> . @prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix o: <http://ontosage.org/capabilities#> .
"""
GOOD = """b:barn a brick:Building ; rdfs:label "The Barn" ; o:openingHours "Mon-Fri 08:00-18:00" .
b:f1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf b:barn .
b:r1 a brick:Room ; rdfs:label "Room 1" ; brick:isPartOf b:f1 ; brick:area [ brick:value 20 ; brick:hasUnit unit:M2 ] .
b:t1 a brick:Zone_Air_Temperature_Sensor ; brick:isPointOf b:r1 ; brick:hasUnit unit:DEG_C ;
  ref:hasExternalReference [ ref:hasTimeseriesId "u-1" ; ref:storedAt b:readings ] .
"""


@pytest.fixture(autouse=True)
def nothing_stated(monkeypatch):
    monkeypatch.setattr(modality_units, "_STATED", {})
    monkeypatch.setattr("shared.building_paths.resolve_building_file", lambda *a, **k: None)
    cat.invalidate()


def report(ttl, stores=("readings",), plans=0):
    from rdflib import Graph

    g = Graph()
    g.parse(data=HEAD + ttl, format="turtle")
    return asyncio.run(rb.read_back(runner(g), NS, stores, "barn", plans))


def told(ttl, **kw):
    return {f["what"]: f for f in report(ttl, **kw)["to_put_right"]}


def test_a_complete_building_has_nothing_to_put_right():
    r = report(GOOD)
    assert (r["building"], r["floors"], r["rooms"], r["rooms_with_a_reading"]) == (
        "The Barn",
        1,
        1,
        1,
    )
    assert r["sensors_with_readings"] == 1 and r["quantities"] == {"temperature": 1}
    assert r["to_put_right"] == [] and "Nothing to put right" in rb.in_words(r)


@pytest.mark.parametrize(
    "hours, what",
    [
        ("", "no opening hours are recorded"),
        ('; o:openingHours "ask at the desk" ', 'not understood: "ask at the desk"'),
    ],
)
def test_opening_hours_that_cannot_be_used_are_said(hours, what):
    found = told(GOOD.replace('; o:openingHours "Mon-Fri 08:00-18:00" ', hours))
    [said] = [w for w in found if "opening hours" in w]
    assert what in said and found[said]["weight"] == rb.NARROWS


def test_an_empty_model_stops_everything():
    r = report("")
    assert {f["weight"] for f in r["to_put_right"]} == {rb.STOPS}


def test_a_store_that_is_not_registered_is_named():
    found = told(GOOD, stores=["elsewhere"])
    [what] = [w for w in found if "not a registered store" in w]
    assert "'readings'" in what and found[what]["weight"] == rb.STOPS
    assert not [w for w in told(GOOD, stores=None) if "registered" in w]


def test_a_sensor_that_states_no_unit_says_what_it_is_taken_for():
    bare = GOOD.replace("brick:hasUnit unit:DEG_C ;", "")
    [what] = [w for w in told(bare) if "no unit" in w]
    assert "1 temperature as °C" in what


def test_people_are_people_in_every_country():
    crowd = (
        GOOD
        + """b:o1 a brick:Occupancy_Count_Sensor ; brick:isPointOf b:r1 ;
  ref:hasExternalReference [ ref:hasTimeseriesId "u-2" ; ref:storedAt b:readings ] ."""
    )
    assert not [w for w in told(crowd) if "no unit" in w]


def test_sensors_without_readings_and_without_a_place_are_counted():
    more = (
        GOOD
        + """b:spare a brick:CO2_Level_Sensor ; brick:isPointOf b:r1 .
b:lost a brick:CO2_Level_Sensor ; ref:hasExternalReference [ ref:hasTimeseriesId "u-3" ; ref:storedAt b:readings ] ."""
    )
    found = told(more)
    assert found["1 sensors are in the model and are linked to no stored readings"][
        "for_example"
    ] == ["spare"]
    [what] = [w for w in found if "in no room" in w]
    assert found[what]["for_example"] == ["lost"]


def test_one_series_given_to_two_sensors_misleads():
    twin = (
        GOOD
        + """b:t2 a brick:Zone_Air_Temperature_Sensor ; brick:isPointOf b:r1 ; brick:hasUnit unit:DEG_C ;
  ref:hasExternalReference [ ref:hasTimeseriesId "u-1" ; ref:storedAt b:readings ] ."""
    )
    [what] = [w for w in told(twin) if "more than one sensor" in w]
    assert told(twin)[what]["weight"] == rb.MISLEADS


def test_floor_plans_supply_the_areas():
    unsized = GOOD.replace(" ; brick:area [ brick:value 20 ; brick:hasUnit unit:M2 ]", "")
    assert [w for w in told(unsized) if "floor area" in w]
    assert not [w for w in told(unsized, plans=2) if "floor area" in w]


def test_the_worst_comes_first():
    bad = GOOD.replace("ref:storedAt b:readings", "ref:storedAt b:gone").replace(
        " ; brick:isPartOf b:f1", ""
    )
    weights = [f["weight"] for f in report(bad)["to_put_right"]]
    assert weights == sorted(weights, key=(rb.STOPS, rb.MISLEADS, rb.NARROWS).index)


def test_a_folder_is_read_without_any_running_service(tmp_path):
    """The command a manager runs, on files that belong to no building of this project."""
    (tmp_path / "barn.ttl").write_text(HEAD + GOOD, encoding="utf-8")
    (tmp_path / "broken.ttl").write_text("b:x a", encoding="utf-8")
    (tmp_path / "building.yaml").write_text(
        f'building_id: barn\nontology_namespace: "{NS}"\nunits:\n  temperature: "°F"\n'
        "  air flow: furlongs\n",
        encoding="utf-8",
    )
    (tmp_path / "database_registry.yaml").write_text(
        "databases:\n  readings:\n    type: mysql\n", encoding="utf-8"
    )
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "read_back.py"), str(tmp_path), "--json"],
        capture_output=True,
        encoding="utf-8",
        timeout=110,
    )
    r = json.loads(done.stdout[done.stdout.index("{") :])
    said = " | ".join(f["what"] for f in r["to_put_right"])
    assert r["building"] == "The Barn" and done.returncode == 1
    assert "broken.ttl" in said and "no timezone" in said
    assert "'furlongs' for air flow" in said


def test_the_console_reads_the_report_from_an_admin_only_address():
    """The report is served by itself, so that a console need not wait for every onboarding step."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    main = (root / "orchestrator" / "main.py").read_text(encoding="utf-8")
    route = main.split('"/api/v1/admin/onboarding/read-back"', 1)[1][:400]
    assert 'require_permission("system:admin")' in route
    assert "read_back_report" in route
    page = root / "config-panel" / "html" / "building.js"
    if page.exists():
        assert "onboarding/status?part=read_back" in page.read_text(encoding="utf-8")


def test_a_unit_in_the_sensors_name_is_not_called_an_assumed_one():
    """Only what was really assumed is listed, by name, so that it can be checked."""
    from orchestrator.services.agent import catalogue as cat
    from orchestrator.services.agent import read_back as rb

    def power(name, label):
        kinds = ("Electric_Power_Sensor", "Point", "Sensor")
        return cat.Point(f"http://example.net/x#{name}", label, kinds, f"u-{name}", "", "", ())

    points = [power("a", "Lift power (W)"), power("b", "Pump power")]
    book = cat.Catalogue()
    book.points = {p.iri: p for p in points}
    said = [f for f in rb._sensors(book, None, []) if "state no unit" in f["what"]]
    assert len(said) == 1
    assert said[0]["what"].startswith("1 of 2 sensors")
    assert said[0]["for_example"] == ["b"]


def test_an_open_office_is_a_room_in_the_files_as_in_the_running_system(tmp_path):
    """The graph store gives a thing its wider classes; reading the files alone has to as well."""
    from scripts.read_back import _graph

    (tmp_path / "Brick_v1.4.ttl").write_text(
        "@prefix brick: <https://brickschema.org/schema/Brick#> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        "brick:Open_Office rdfs:subClassOf brick:Office . brick:Office rdfs:subClassOf brick:Room .",
        encoding="utf-8",
    )
    (tmp_path / "quay.ttl").write_text(
        "@prefix brick: <https://brickschema.org/schema/Brick#> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        "@prefix q: <http://example.net/quay#> .\n"
        "q:Hot_Desks rdfs:subClassOf brick:Open_Office . q:S1 a q:Hot_Desks .",
        encoding="utf-8",
    )
    graph, broken = _graph(tmp_path, "quay", "http://example.net/quay#")
    rooms = graph.query(
        "PREFIX brick: <https://brickschema.org/schema/Brick#> SELECT ?s WHERE { ?s a brick:Room }"
    )
    assert [str(r[0]) for r in rooms] == ["http://example.net/quay#S1"] and not broken
