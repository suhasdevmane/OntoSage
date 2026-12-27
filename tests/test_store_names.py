"""A building's own database: its table, its column names and its sensors' ids.

A store registered as ``type: mysql`` with ``schema: narrow`` was read as the wide table
``sensor_data``, its ``columns:`` were read by nothing, and a sensor id had to look like a UUID.
Such a building's sensors were all in the model and none of them had a reading (BUG-2185).
"""

import asyncio

import pytest

from orchestrator.services import aggregate_lane
from orchestrator.services.adapters.mysql_adapter import MySQLAdapter
from orchestrator.services.adapters.mysql_narrow_adapter import MySQLNarrowAdapter
from orchestrator.services.adapters.registry import AdapterRegistry
from orchestrator.services.database_adapter import QueryResult
from orchestrator.services.store_names import (
    SENSOR_ID,
    Columns,
    columns_of,
    layout,
    problems,
    under_usual_names,
)

pytestmark = pytest.mark.unit

ENTRY = {
    "type": "mysql",
    "schema": "narrow",
    "table": "trend_log",
    "columns": {"uuid": "point_id", "timestamp": "logged at", "value": "reading"},
    "host": "db",
    "user": "u",
    "password": "p",
    "database": "bms",
}


def adapter(**change):
    entry = {k: v for k, v in {**ENTRY, **change}.items() if v is not None}
    return AdapterRegistry()._build_adapter(entry["type"], entry)


@pytest.mark.parametrize(
    "sensor",
    ["AHU-1/SAT", "3001", "B1.F2.R3 Temp", "bacnet://1001/analog-input,3", "Züri_Raum:12",
     "226d7ec5-0000-4000-8000-000000000001", "00000000-oc01-0000-0000-000000000001"],
)  # fmt: skip
def test_a_sensor_may_be_named_as_the_building_names_it(sensor):
    assert SENSOR_ID.match(sensor)


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "a' OR '1'='1",
        'a" ',
        "a`b",
        "a\\b",
        "a;b",
        "a--b",
        "a/*b",
        "a\nb",
        "x" * 200,
        " a",
    ],
)
def test_nothing_that_could_end_a_statement_is_an_id(text):
    assert not SENSOR_ID.match(text)


def test_a_narrow_store_registered_as_mysql_is_read_as_one():
    store = adapter()
    assert isinstance(store, MySQLNarrowAdapter)
    assert store.table == "trend_log"
    assert aggregate_lane.layout_of(store) == "mysql_narrow"


def test_a_wide_store_keeps_its_own_table_name():
    store = adapter(schema="wide", columns=None, table="plant_history")
    assert type(store) is MySQLAdapter
    assert store._wide_table() == "plant_history"
    assert aggregate_lane.layout_of(store) == "mysql_wide"
    assert adapter(schema=None, columns=None, table=None)._wide_table() == "sensor_data"


def test_a_statement_is_given_the_stores_own_names(monkeypatch):
    """Every statement is written for (uuid, datetime, value); the clause says what those are."""
    asked = []

    async def run(self, sql):
        asked.append(sql)
        return QueryResult(success=True, data=[{"uuid": 3001, "value": 21.0}], row_count=1)

    monkeypatch.setattr(MySQLAdapter, "execute_query", run)
    got = asyncio.run(adapter().execute_query("SELECT `uuid`, `value` FROM `trend_log`"))
    assert asked == [
        "WITH `trend_log` AS (SELECT `point_id` AS `uuid`, `logged at` AS `datetime`, "
        "`reading` AS `value` FROM `bms`.`trend_log`) SELECT `uuid`, `value` FROM `trend_log`"
    ]
    assert got.data[0]["uuid"] == "3001"  # numbered sensors are known by the text of the number


def test_a_store_with_the_usual_names_is_asked_as_before(monkeypatch):
    asked = []

    async def run(self, sql):
        asked.append(sql)
        return QueryResult(success=True, data=[], row_count=0)

    monkeypatch.setattr(MySQLAdapter, "execute_query", run)
    usual = {"uuid": "uuid", "timestamp": "datetime", "value": "value"}
    asyncio.run(adapter(columns=usual).execute_query("SELECT 1"))
    assert asked == ["SELECT 1"]


def test_a_statement_with_a_clause_of_its_own_keeps_it():
    said = under_usual_names("`t` AS (SELECT 1)", "WITH a AS (SELECT 2) SELECT * FROM a, t")
    assert said == "WITH `t` AS (SELECT 1), a AS (SELECT 2) SELECT * FROM a, t"


def test_the_three_columns_may_be_called_what_managers_call_them():
    said = {"columns": {"id": "tag", "time": "logged", "reading": "amount"}}
    assert columns_of(said) == Columns("tag", "logged", "amount")
    assert columns_of({"columns": {"uuid": "tag"}}) == Columns("tag", "datetime", "value")
    assert layout(said) == "narrow"  # to name columns is to say that there is a row per reading


@pytest.mark.parametrize(
    "change, said",
    [
        ({}, ""),
        ({"type": "oracle"}, "of type 'oracle'"),
        ({"table": None}, "names no table"),
        ({"schema": "tall"}, "narrow or wide"),
        ({"schema": "wide"}, "also names columns"),
        ({"columns": {"uuid": "a`b"}}, "cannot be the name of a column"),
        ({"columns": {"sensor name": "x"}}, "is none"),
    ],
)
def test_an_entry_that_cannot_be_used_is_named(change, said):
    entry = {k: v for k, v in {**ENTRY, **change}.items() if v is not None}
    found = problems("readings", entry)
    assert (not found) if not said else (said in found[0] and "readings" in found[0])


def test_a_feeds_readings_are_kept_in_the_narrow_table(monkeypatch):
    """They were written to a wide table that a building with narrow stores does not have."""
    kept = []

    class Cursor:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def executemany(self, sql, rows):
            kept.append((sql, rows))

    class Connection(Cursor):
        def cursor(self):
            return Cursor()

    class Pool:
        def acquire(self):
            return Connection()

    async def pool(self):
        return Pool()

    class Record:
        uuid, timestamp, value = "AHU-1/SAT", "2026-12-01 09:00:00", 18.5

    monkeypatch.setattr(MySQLAdapter, "_ensure_pool", pool)
    assert asyncio.run(adapter().write_records([Record()])) == 1
    sql, rows = kept[0]
    assert "INSERT INTO `trend_log` (`point_id`, `logged at`, `reading`)" in sql
    assert rows == [("AHU-1/SAT", "2026-12-01 09:00:00", 18.5)]
