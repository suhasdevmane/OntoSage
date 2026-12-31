"""A building may name its sensors ``AHU1.SAT-01``; every lane reads them, not the tool loop alone."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from orchestrator.services import building_metrics
from orchestrator.services.evidence import assemble
from orchestrator.services.sensor_binder import _has_timeseries_ids
from orchestrator.services.store_names import has_series_id, series_id
from orchestrator.workflow._orchestrator import WorkflowOrchestrator, _point_lookup_query

pytestmark = pytest.mark.unit

UUID = "11111111-2222-4333-8444-555555555555"


def _cell(value: str, kind: str = "literal") -> dict:
    return {"type": kind, "value": value}


@pytest.mark.parametrize(
    "variable, cell, wanted",
    [
        ("uuid", _cell(UUID), UUID),
        ("id", _cell(UUID), UUID),
        ("uuid", _cell("AHU1.SAT-01"), "AHU1.SAT-01"),
        ("timeseriesId", _cell("101-co2"), "101-co2"),
        ("tempUuid", _cell("3001"), "3001"),
        # a serial number under a plain "id" is not a series
        ("assetId", _cell("SN-4471"), None),
        ("id", _cell("3001"), None),
        # a thing of the model is not a series, whatever the variable is called
        ("uuid", _cell("http://example.org/b#S1", "uri"), None),
        ("timeseriesRef", _cell("http://example.org/b#S1"), None),
        ("label", _cell(UUID), None),
        # nothing that ends a quoted text is let into a statement
        ("uuid", _cell('x" } DROP'), None),
        ("uuid", _cell(""), None),
        ("uuid", None, None),
    ],
)
def test_which_cells_hold_a_sensors_id(variable, cell, wanted):
    assert series_id(variable, cell) == wanted


def test_a_result_with_such_ids_counts_as_one_that_names_sensors():
    rows = [{"label": _cell("Supply air"), "uuid": _cell("AHU1.SAT-01")}]
    assert has_series_id(rows)
    assert _has_timeseries_ids({"results": {"results": {"bindings": rows}}})
    assert not has_series_id([{"assetId": _cell("SN-4471")}])
    assert not has_series_id(None)


def test_the_reading_lane_asks_the_store_for_them(monkeypatch):
    from shared.config import settings
    from shared.models import ConversationState, Message

    monkeypatch.setattr(settings, "PROTECT_ENFORCE", "off", raising=False)

    class _Store:
        asked: list = []

        async def fetch_data_for_uuids(self, uuids, *a, **k):
            self.asked = list(uuids)
            return {"success": True, "results": {"data": []}}

    class _Lane:
        sql_agent = _Store()
        smart_cache = None
        _zone_series_second_chance = WorkflowOrchestrator._zone_series_second_chance

        def _build_sensor_metadata_from_bindings(self, bindings):
            return {"101-co2": {"label": "Room 101 CO2"}}

        def _infer_query_kind(self, message):
            return ""

    state = ConversationState(
        conversation_id="ids",
        user_message="CO2 in room 101?",
        messages=[Message(role="user", content="CO2 in room 101?")],
    )
    state.analytics_required = True
    state.intermediate_results = {
        "sparql_result": {
            "success": True,
            "results": {"results": {"bindings": [{"uuid": _cell("101-co2")}]}},
        }
    }
    lane = _Lane()
    asyncio.run(WorkflowOrchestrator._sql_node(lane, state))
    assert lane.sql_agent.asked == ["101-co2"]


def test_their_names_are_looked_up_in_the_model():
    query = _point_lookup_query(["AHU1.SAT-01", UUID, 'x" } DROP'])
    assert '"AHU1.SAT-01"' in query and UUID in query and "DROP" not in query


def test_the_evidence_of_a_wide_table_names_its_sensors():
    now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
    results = {
        "sensor_metadata": {"AHU1_SAT": {"label": "Supply air"}},
        "sql_result": {
            "results": {
                "data": [{"Datetime": "2026-12-30 11:00:00", "AHU1_SAT": 18.2, "note": "ok"}]
            }
        },
    }
    assert set(assemble._observations_by_source(results, now)) == {"AHU1_SAT"}


def test_the_wide_table_is_found_by_the_sensors_the_model_declares(monkeypatch):
    from orchestrator.services.adapters.registry import adapter_registry

    class _Schema:
        tables = ["people", "trend"]
        columns = {
            "people": [("id", "int"), ("name", "text")],
            "trend": [("datetime", "datetime"), ("AHU1_SAT", "float")],
        }

    class _Found:
        schema = _Schema()

    monkeypatch.setattr(adapter_registry, "_discoveries", {"own": _Found()}, raising=False)
    assert building_metrics._wide_table_for("own", {"AHU1_SAT"}) == "trend"
    assert building_metrics._wide_table_for("own") == ""
