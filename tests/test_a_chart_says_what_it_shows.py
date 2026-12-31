"""The title of a chart and the name of its axis come from the sensors that are drawn."""

from __future__ import annotations

import base64
import json
import re
from types import SimpleNamespace

import pytest

from orchestrator.agents.analytics_agent import AnalyticsAgent
from orchestrator.agents.visualization_agent import VisualizationAgent
from orchestrator.services.chart_words import title_and_axis

pytestmark = pytest.mark.unit

AIR = "https://brickschema.org/schema/Brick#Zone_Air_Temperature_Sensor"
ONE = {"u1": {"label": "Room 7.01 temperature", "unit": "\u00b0C", "brick_class": AIR}}


@pytest.mark.parametrize(
    "metadata, drawn, title, axis",
    [
        (ONE, ["u1"], "Room 7.01 temperature", "\u00b0C"),
        (
            {
                **ONE,
                "u2": {"label": "Room 7.02 temperature", "unit": "\u00b0C", "brick_class": AIR},
            },
            ["u1", "u2"],
            "Zone air temperature, 2 sensors",
            "\u00b0C",
        ),
        (
            {
                **ONE,
                "u2": {"label": "Room 7.01 CO2", "unit": "ppm", "brick_class": "brick:CO2_Sensor"},
            },
            ["u1", "u2"],
            "Readings of 2 sensors",
            "Value",
        ),
        # Only what is drawn counts, not every sensor that was found.
        ({**ONE, "u2": {"label": "x", "unit": "ppm"}}, ["u1"], "Room 7.01 temperature", "\u00b0C"),
        ({}, ["u9"], "Readings over time", "Value"),
        (None, None, "Readings over time", "Value"),
    ],
)
def test_the_words_of_a_chart(metadata, drawn, title: str, axis: str) -> None:
    assert title_and_axis(metadata, drawn) == (title, axis)


def test_the_chart_code_carries_them() -> None:
    """ "Plot the temperature in room 5.28" was "Sensor Readings Over Time", of "Value"."""
    state = SimpleNamespace(intermediate_results={"sensor_metadata": ONE})
    rows = {"data": [{"timestamp": "2026-12-30 10:00:00", "uuid": "u1", "value": 21.5}]}
    code = VisualizationAgent._build_timeseries_code(None, state, rows)
    compile(code, "chart", "exec")
    held = [base64.b64decode(b) for b in re.findall(r'b64decode\("([^"]+)"\)', code)]
    assert ["Room 7.01 temperature", "\u00b0C"] in [json.loads(b) for b in held]
    assert "Sensor Readings Over Time" not in code


def test_so_does_the_code_that_counts_as_well() -> None:
    agent = AnalyticsAgent.__new__(AnalyticsAgent)
    code = agent._get_template_code("plot the temperature in room 7.01", ONE, "x.json")
    compile(code, "chart", "exec")
    assert 'chart_title, chart_axis = ["Room 7.01 temperature", "\\u00b0C"]' in code
    assert "ax.set_title(chart_title" in code
