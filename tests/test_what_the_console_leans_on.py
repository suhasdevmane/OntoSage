# -*- coding: utf-8 -*-
"""Parts behind the console's pages: how much it may ask, why a model is silent, whose report it
is, how a new building's table is made, and what is told of a floor's drawings."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

pytestmark = pytest.mark.unit


def _asked(method: str, path: str, ip: str = "10.0.0.9") -> SimpleNamespace:
    return SimpleNamespace(
        method=method, url=SimpleNamespace(path=path), client=SimpleNamespace(host=ip), headers={}
    )


def test_reading_the_consoles_pages_does_not_use_up_the_limit_for_guessing():
    from orchestrator.main import RateLimitMiddleware

    limit = RateLimitMiddleware(app=None, requests=2, window=60)
    looks, most = limit._bucket(_asked("GET", "/api/v1/admin/files"))
    assert most == 10
    for method, path in (
        ("POST", "/api/v1/admin/files"),
        ("POST", "/auth/login"),
        ("GET", "/api/v1/reports"),
    ):
        assert limit._bucket(_asked(method, path)) == ("10.0.0.9", 2)
    assert all(limit._allow_memory(looks, most) for _ in range(10))
    assert not limit._allow_memory(looks, most)
    assert limit._allow_memory("10.0.0.9", 2)  # signing in is counted apart


@pytest.mark.parametrize(
    "why, said",
    [
        (httpx.ReadTimeout(""), "did not answer within"),
        (httpx.ConnectError("[Errno 111]"), "nothing answers at its address"),
        (401, "refused the key"),
        (404, "error 404"),
        (ValueError(), "ValueError"),
    ],
)
def test_a_silent_model_is_told_in_words(why, said):
    from orchestrator.main import _why_no_model

    if isinstance(why, int):
        asked = httpx.Request("GET", "http://model.example/v1/models")
        why = httpx.HTTPStatusError("", request=asked, response=httpx.Response(why, request=asked))
    assert said in _why_no_model(why)


class _Rows:
    """A pool that keeps the last statement it was given."""

    def __init__(self):
        self.said, self.pool = [], self

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def fetch(self, sql, *params):
        self.said.append((sql, params))
        return []


@pytest.mark.parametrize("who, has", [("people", "NOT LIKE $1"), ("rules", ") LIKE $1"), ("", "")])
def test_what_people_reported_is_listed_apart_from_the_rules_alerts(who, has):
    from orchestrator.services.report_intake_service import ReportIntakeService

    store = _Rows()
    service = ReportIntakeService.__new__(ReportIntakeService)
    service.postgres = store
    asyncio.run(service.list_admin_reports(sent_by=who))
    sql, params = store.said[0]
    assert has in sql and ("LIKE" in sql) == bool(who)
    assert "COALESCE(title, '')" in sql or not who  # a report without a title is a person's
    assert len(params) == 1 + bool(who)


def test_a_new_buildings_table_is_made_where_there_is_none(monkeypatch):
    from orchestrator.services.adapters import postgresql_adapter as pg

    made, there = [], {"users"}

    class Conn:
        def __init__(self, database):
            self.database = database

        async def execute(self, sql):
            made.append((self.database, sql))
            if sql.startswith("CREATE DATABASE"):
                there.add("house_readings")

        async def close(self):
            pass

    async def connect(database, **_said):
        if database not in there:
            raise pg.asyncpg.InvalidCatalogNameError("no such database")
        return Conn(database)

    monkeypatch.setattr(pg.asyncpg, "connect", connect)
    monkeypatch.setattr(pg.settings, "POSTGRES_USER_DB", "users")
    columns = SimpleNamespace(uuid="id", timestamp="at", value="value")
    said = ("db", 5432, "u", "p", "house_readings", "readings", columns)
    asyncio.run(pg.make_store(*said))
    assert [d for d, _ in made] == ["users", "house_readings"]
    assert 'PRIMARY KEY ("id", "at")' in made[1][1]
    asyncio.run(pg.make_store(*said))
    assert len(made) == 3 and "IF NOT EXISTS" in made[2][1]  # and nothing is made twice
    with pytest.raises(ValueError):
        asyncio.run(pg.make_store(*said[:4], 'x"; DROP TABLE y; --', *said[5:]))


def test_a_floor_tells_which_of_its_rooms_the_model_does_not_know(monkeypatch, tmp_path):
    from orchestrator.services import drawings_admin

    def room(name, iri):
        return SimpleNamespace(label=name, zone_id=name, ontology_iri=iri)

    plans = {
        floor: SimpleNamespace(
            floor=floor,
            floor_label=f"Floor {floor}",
            source_dwg=None,
            source_pdf=f"House floor {floor}.pdf",
            spaces=[room("1.01", "urn:x:1"), room("Store", None)],
            total_area_m2=None,
            rendered_image=None,
            generated_at=datetime(2026, 12, 30),
        )
        for floor in (2, 0)
    }
    again = []

    class Registry:
        def list_manifests(self):
            return [("house", 2), ("house", 0)]

        def load_manifest(self, _building, floor):
            return plans[floor]

        def owns(self, building):
            return building.strip().lower() == "house"

        async def read_floor(self, path, afresh):
            again.append((path.name, afresh))

    for name in (
        "House floor 0.pdf",
        "House floor 2.dxf",
        "House floor 2.pdf",
        "Other floor 1.pdf",
    ):
        (tmp_path / name).write_bytes(b"x")
    monkeypatch.setattr(drawings_admin, "get_floor_plan_registry", lambda: Registry())
    monkeypatch.setattr(drawings_admin, "folder", lambda: tmp_path)
    said = drawings_admin.floors()
    assert [f["floor"] for f in said] == [0, 2]
    assert (said[0]["rooms"], said[0]["found"], said[0]["not_found"]) == (2, 1, ["Store"])
    asyncio.run(drawings_admin.read_again())
    assert again == [("House floor 0.pdf", True), ("House floor 2.dxf", True)]  # a floor once
    with pytest.raises(ValueError, match="no drawing of floor 1"):
        asyncio.run(drawings_admin.read_again(1))
