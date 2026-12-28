# -*- coding: utf-8 -*-
"""A made-up reading is one that a building in use could give (28 December 2026)."""

import importlib.util
from datetime import datetime
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_FILE = Path(__file__).resolve().parents[1] / "scripts" / "generate_dummy_timeseries.py"


@pytest.fixture(scope="module")
def generator():
    pytest.importorskip("pymysql")
    spec = importlib.util.spec_from_file_location("generate_dummy_timeseries", _FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "kind, least, most",
    [
        ("CO_Level_Sensor", 0, 9),
        ("Outside_Air_CO_Sensor", 0, 9),
        ("NO2_Level_Sensor", 0, 40),
        ("Formaldehyde_Level_Sensor", 0, 80),
        ("Fire_Sensor", 0, 0),
        ("Outside_Air_Temperature_Sensor", 0, 15),
        ("Frequency_Sensor", 49.5, 50.5),
        ("CO2_Level_Sensor", 300, 1000),
        ("Zone_Air_Temperature_Sensor", 18, 25),
    ],
)
def test_a_made_up_reading_is_plausible(generator, kind, least, most):
    for hour in range(0, 24, 3):
        at = datetime(2026, 12, 28, hour, 0)
        assert least <= generator.value_at(generator.range_for(kind), at, kind) <= most


def test_the_class_that_says_what_it_reads_is_taken(generator, monkeypatch):
    """ "Air_Quality_Sensor" is the longer name of the two, and says nothing of what is read."""

    def rows(_query):
        at = {"uuid": {"value": "u"}, "st": {"value": "x#database1"}}
        kinds = ("Air_Quality_Sensor", "CO_Sensor", "CO_Level_Sensor", "Point")
        return [
            {**at, "cls": {"value": f"https://brickschema.org/schema/Brick#{k}"}} for k in kinds
        ]

    monkeypatch.setattr(generator, "sparql", rows)
    assert generator.fetch_points() == {"u": "CO_Level_Sensor"}
