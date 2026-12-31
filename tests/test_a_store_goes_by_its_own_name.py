"""The panel under an answer names a store as its entry in the database registry does."""

from __future__ import annotations

from unittest import mock

import pytest

from orchestrator.services import provenance
from orchestrator.services.adapters.registry import adapter_registry
from orchestrator.services.agent import second_attempt as sa

pytestmark = pytest.mark.unit

HELD = {
    "databases": {
        "store_a_low": {"type": "mysql_narrow", "nature": "synthetic", "label": "Room sensors"},
        "co2_data": {"type": "mysql_narrow", "nature": "synthetic"},
    }
}


@pytest.mark.parametrize(
    "key, said",
    [("store_a_low", "Room sensors"), ("co2_data", "Co2 Data"), ("not_there", "Not There")],
)
def test_a_store_has_the_name_it_was_given(key: str, said: str) -> None:
    with mock.patch.object(adapter_registry, "_load_yaml_config", return_value=HELD):
        assert provenance.store_label(key) == said
        step = {"status": sa.OK, "tool": "read_now", "result": {"_series": [key]}}
        assert [s["label"] for s in sa.sources_from([step])] == [said]


def test_a_registry_that_cannot_be_read_breaks_no_answer() -> None:
    with mock.patch.object(adapter_registry, "_load_yaml_config", side_effect=OSError("gone")):
        assert provenance.store_label("co2_data") == "Co2 Data"
        assert provenance._tag_from_database_key("co2_data") is None
