"""A role's data sources are checked where the series are read, not where the question is worded."""

import asyncio
from types import SimpleNamespace

import pytest

from orchestrator.services import admin_config, source_access
from orchestrator.services.agent import toolbox as tb

pytestmark = pytest.mark.unit


def source(sid, table, brick_class, words=("how busy",)):
    return SimpleNamespace(
        id=sid,
        label=f"{sid.title()} Sensing",
        ts_table=table,
        match_keywords=list(words),
        points=[SimpleNamespace(brick_class=brick_class)],
    )


SOURCES = SimpleNamespace(
    list=lambda: [
        source("occupancy", "occupancy_data", "brick:Occupancy_Sensor"),
        source("noise", "noise_data", "brick:Sound_Noise_Sensor"),
        source("sat_co2", "co2_data", "brick:CO2_Level_Sensor", words=()),
    ]
)


def series(store, cls):
    return SimpleNamespace(store=store, classes=(cls,), label="", at=())


PEOPLE = series("occupancy_data", "Occupancy_Count_Sensor")
PEOPLE_ELSEWHERE = series("database1", "https://brickschema.org/schema/Brick#Occupancy_Sensor")
CO2 = series("co2_data", "CO2_Level_Sensor")


@pytest.fixture
def table(monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "DATASOURCE_TOGGLES_ENABLED", True, raising=False)
    roles = {"occupant": ["noise"], "readonly": [], "analyst": "*"}
    monkeypatch.setattr(admin_config, "read_role_access", lambda: roles)
    return roles


@pytest.mark.parametrize(
    "role, points, closed",
    [
        ("occupant", [PEOPLE], "occupancy"),
        ("occupant", [CO2, PEOPLE_ELSEWHERE], "occupancy"),
        ("occupant", [series("noise_data", "x")], None),
        ("readonly", [series("noise_data", "x")], "noise"),
        (None, [PEOPLE], "occupancy"),  # nobody known reads as a guest
        ("analyst", [PEOPLE], None),
        ("operator", [PEOPLE], None),  # a role the table does not name is not restricted
        ("admin", [PEOPLE], None),
        ("readonly", [CO2], None),  # not a gated source: it has no words of its own
        ("readonly", [], None),
    ],
)
def test_a_series_is_asked_for_its_source(table, role, points, closed):
    got = source_access.source_not_open_to(role, points, "bx", registry=SOURCES)
    assert (got.id if got else None) == closed


def test_with_the_sources_switched_off_nothing_is_gated(table, monkeypatch):
    from shared.config import settings

    monkeypatch.setattr(settings, "DATASOURCE_TOGGLES_ENABLED", False, raising=False)
    assert source_access.source_not_open_to("readonly", [PEOPLE], "bx", registry=SOURCES) is None


def refused(closed, policy=None):
    box = tb.Toolbox(source_closed=closed, policy=policy)
    return asyncio.run(box._refused_by_policy([PEOPLE], 0.0))


def test_a_closed_source_is_not_read_and_says_why():
    got = refused(lambda points: "your role (occupant) does not have access to it")
    assert got["status"] == tb.NOT_PERMITTED and "your role (occupant)" in got["note"]


def test_a_table_that_cannot_be_read_lets_nothing_through():
    def broken(points):
        raise OSError("disk")

    assert refused(broken)["status"] == tb.FAILED


def test_an_open_source_still_goes_to_the_policy():
    async def no(**kwargs):
        return "a policy says no"

    assert refused(lambda points: None, no)["status"] == tb.NOT_PERMITTED
    assert refused(lambda points: None) is None


def test_the_live_toolbox_is_given_the_check():
    import inspect

    assert "source_closed=_source_closed" in inspect.getsource(tb.Toolbox.live)
