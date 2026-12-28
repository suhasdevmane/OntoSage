"""Regression: GUI-added (custom-overlay) DB keys must stay active despite the
building.yaml `storage.databases` filter, and must be routable without a restart.

Pre-existing bug: `_initialize_from_yaml` skipped any key not in the storage filter,
so a connection added via the admin console was merged into the config but never built
into an adapter — on reload *or* restart. See registry.reload()/_merge_custom_databases.
"""

from __future__ import annotations

import pytest
import yaml

from orchestrator.services.adapters.registry import AdapterRegistry

pytestmark = pytest.mark.unit


def _write_custom(tmp_path, keys):
    (tmp_path / "database_registry.custom.yaml").write_text(
        yaml.safe_dump({"databases": {k: {"type": "mysql_narrow", "table": k} for k in keys}}),
        encoding="utf-8",
    )
    return tmp_path / "database_registry.yaml"  # primary path (need not exist)


def test_merge_records_custom_keys(tmp_path):
    primary = _write_custom(tmp_path, ["warehouse1", "warehouse2"])
    reg = AdapterRegistry()
    data = {"databases": {"database1": {"type": "mysql"}}}

    reg._merge_custom_databases(primary, data, yaml)

    # custom keys are tracked (so the storage filter can't drop them) …
    assert reg._custom_keys == {"warehouse1", "warehouse2"}
    # … and merged into the config for adapter construction
    assert set(data["databases"]) == {"database1", "warehouse1", "warehouse2"}


def test_merge_no_overlay_clears_custom_keys(tmp_path):
    reg = AdapterRegistry()
    reg._custom_keys = {"stale"}  # simulate a previous load
    primary = tmp_path / "database_registry.yaml"  # no sibling custom file

    reg._merge_custom_databases(primary, {"databases": {}}, yaml)

    # a deleted overlay must clear the tracked keys (not leak the stale set)
    assert reg._custom_keys == set()


def test_curated_key_wins_but_still_not_treated_as_custom(tmp_path):
    # a custom entry that clashes with a curated key must not override it,
    # and the clash key is still listed as custom (it exists in the overlay).
    primary = _write_custom(tmp_path, ["database1"])
    reg = AdapterRegistry()
    data = {"databases": {"database1": {"type": "mysql", "table": "curated"}}}

    reg._merge_custom_databases(primary, data, yaml)

    assert data["databases"]["database1"]["table"] == "curated"  # curated wins
    assert reg._custom_keys == {"database1"}


def _opened(monkeypatch, tmp_path, listed, model):
    """The stores that are opened for a building with this list and this model."""
    import asyncio

    from orchestrator.services import ttl_uploader
    from orchestrator.services.adapters import registry as reg_mod

    path = tmp_path / "sensors.ttl"
    path.write_text(model, encoding="utf-8")
    monkeypatch.setattr(ttl_uploader, "discover_ttls", lambda _building: [path])
    reg, opened = AdapterRegistry(), []

    async def _open(key, _cfg):
        opened.append(key)

    monkeypatch.setattr(reg, "_open", _open)
    monkeypatch.setattr(reg, "_get_active_keys_for_current_building", lambda: listed)
    config = {
        "databases": {k: {"type": "mysql_narrow"} for k in ("main", "supply", "air", "other")}
    }
    asyncio.run(reg._initialize_from_yaml(config))
    assert reg_mod.stores_named_by_the_sensors() >= {"supply", "air"}
    return opened


MODEL = """
bldg:Meter ref:hasExternalReference [ ref:hasTimeseriesId "a" ; ref:storedAt bldg:supply ] .
bldg:Mast ref:hasExternalReference [ ref:storedAt <http://example.org/hall#air> ] .
bldg:Old ref:hasExternalReference [ ref:storedAt bldg:nowhere ] .
"""


def test_a_store_that_a_sensor_names_is_opened_though_it_is_not_listed(monkeypatch, tmp_path):
    """Described in the registry and named by the sensors, and left out of building.yaml."""
    assert _opened(monkeypatch, tmp_path, {"main"}, MODEL) == ["main", "supply", "air"]


def test_without_a_list_every_store_is_opened_as_before(monkeypatch, tmp_path):
    assert _opened(monkeypatch, tmp_path, None, MODEL) == ["main", "supply", "air", "other"]


def test_a_model_that_cannot_be_read_leaves_the_list_as_it_is(monkeypatch):
    from orchestrator.services import ttl_uploader
    from orchestrator.services.adapters.registry import stores_named_by_the_sensors

    def _fails(_building):
        raise OSError("the folder is away")

    monkeypatch.setattr(ttl_uploader, "discover_ttls", _fails)
    assert stores_named_by_the_sensors() == set()
