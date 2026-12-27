# -*- coding: utf-8 -*-
"""V5-T19: anomaly scanner — detection composition, episode merge, complaint join."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest

from orchestrator.services.anomaly.scanner import AnomalyScanner, join_complaints
from orchestrator.services.deliberation.candidates import Candidate

pytestmark = pytest.mark.unit

T0 = datetime(2026, 8, 3, 0, 0, 0)
NOW = T0 + timedelta(days=3)


class _FakeCursor:
    def __init__(self, select_rows):
        self.select_rows = select_rows
        self.executed = []
        self.rowcount = 1
        self._last_select = None

    async def execute(self, sql, params=None):
        self.executed.append((sql.strip().split()[0].upper(), sql, params))
        if sql.strip().upper().startswith("SELECT"):
            self._last_select = self.select_rows.pop(0) if self.select_rows else None

    async def fetchall(self):
        return self._last_select or []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FakeConn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False
        self.begun = self.commits = 0

    async def begin(self):
        self.begun += 1

    def cursor(self):
        return self._cursor

    async def commit(self):
        self.committed = True
        self.commits += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FakePool:
    def __init__(self, cursor):
        self._conn = _FakeConn(cursor)

    def acquire(self):
        return self._conn


class _FakeEventsAdapter:
    def __init__(self, cursor):
        self._pool = _FakePool(cursor)

    async def _ensure_pool(self):
        return self._pool


def _scanner(cursor):
    return AnomalyScanner(
        "tb",
        "http://example.org/tb#",
        sparql_exec=None,
        adapter_getter=lambda key: (
            _FakeEventsAdapter(cursor) if key == "bldg:events_data" else None
        ),
    )


def _stuck_series():
    out = []
    for i in range(72):
        ts = T0 + timedelta(hours=i)
        v = 800.0 if 9 <= ts.hour < 18 else 420.0
        out.append((ts, v))
    freeze_from = out[-1][0] - timedelta(hours=10)
    return [(t, 613.0) if t >= freeze_from else (t, v) for t, v in out]


def test_detect_composes_per_point_and_pair_detectors():
    candidates = [
        Candidate(
            space_iri="s#A",
            label="A",
            floor="f0",
            sensors={
                "co2": {"uuid": "u-co2", "stored_at": "t"},
                "occupancy": {"uuid": "u-occ", "stored_at": "t"},
            },
        )
    ]
    # occupancy zero while co2 climbs — plus the co2 series itself is fine
    occ = [(T0 + timedelta(minutes=10 * i), 0.0) for i in range(48)]
    co2 = [(T0 + timedelta(minutes=10 * i), 420.0 + 8.0 * i) for i in range(48)]
    scanner = _scanner(_FakeCursor([]))
    findings = scanner._detect(candidates, {"u-occ": occ, "u-co2": co2})
    assert any(f.detector == "cross_modality" for f in findings)


def test_persist_inserts_then_extends_with_stable_id():
    from orchestrator.services.anomaly.detectors import stuck

    findings = stuck(_stuck_series(), "u-1", "co2")
    assert findings

    # first scan: no existing episode → INSERT
    cur1 = _FakeCursor(select_rows=[[]])
    asyncio.run(_scanner(cur1).persist(findings, NOW))
    kinds1 = [k for k, _, _ in cur1.executed]
    assert kinds1 == ["SELECT", "INSERT"]
    insert_params = cur1.executed[1][2]
    episode_id = insert_params[0]

    # second scan: the episode has gone on → UPDATE the same row, no new id
    f = findings[0]
    logged = (f"anomaly:{f.detector}", f.subject_uuid, f.end - timedelta(hours=1), episode_id)
    cur2 = _FakeCursor(select_rows=[[(*logged, "open")]])
    asyncio.run(_scanner(cur2).persist(findings, NOW))
    kinds2 = [k for k, _, _ in cur2.executed]
    assert kinds2 == ["SELECT", "UPDATE"]
    assert cur2.executed[1][2][-1] == episode_id  # WHERE event_id = the ORIGINAL id


def _found(subject, start_h, end_h, detector="spike"):
    from orchestrator.services.anomaly.detectors import AnomalyFinding

    return AnomalyFinding(
        detector=detector,
        subject_uuid=subject,
        start=T0 + timedelta(hours=start_h),
        end=T0 + timedelta(hours=end_h),
        score=1.0,
        baseline=None,
        modality="co2",
    )


def test_a_sweep_that_finds_what_is_logged_writes_nothing():
    """Fifty thousand findings were looked up and written again every hour (BUG-1934)."""
    findings = [_found("u-1", h, h) for h in (1, 10, 20)] + [_found("u-2", 5, 5)]
    logged = [
        ("anomaly:spike", f.subject_uuid, f.end, f"e{n}", "done") for n, f in enumerate(findings)
    ]
    cur = _FakeCursor(select_rows=[logged])
    assert asyncio.run(_scanner(cur).persist(findings, NOW)) == (0, 4)
    assert [k for k, _, _ in cur.executed] == ["SELECT"]


def test_an_earlier_episode_is_closed_by_its_own_finding():
    """Each earlier episode was matched to the latest of its sensor and stayed open for ever."""
    findings = [_found("u-1", 1, 1), _found("u-1", 71.5, 71.5)]
    logged = [
        ("anomaly:spike", "u-1", findings[0].end, "first", "open"),
        ("anomaly:spike", "u-1", findings[1].end, "last", "open"),
    ]
    cur = _FakeCursor(select_rows=[logged])
    asyncio.run(_scanner(cur).persist(findings, NOW))
    written = [params for kind, _, params in cur.executed if kind == "UPDATE"]
    assert [(p[1], p[3]) for p in written] == [("done", "first")]


def test_two_findings_close_together_are_one_new_episode():
    findings = [_found("u-1", 1, 1), _found("u-1", 2.5, 2.5), _found("u-1", 30, 30)]
    cur = _FakeCursor(select_rows=[[]])
    assert asyncio.run(_scanner(cur).persist(findings, NOW)) == (2, 1)
    ends = [params[4] for kind, _, params in cur.executed if kind == "INSERT"]
    assert ends == [findings[1].end, findings[2].end]


def test_persist_marks_stale_episodes_done():
    from orchestrator.services.anomaly.detectors import stuck

    findings = stuck(_stuck_series(), "u-1", "co2")
    cur = _FakeCursor(select_rows=[[]])
    asyncio.run(_scanner(cur).persist(findings, NOW + timedelta(days=2)))
    params = cur.executed[1][2]
    assert params[5] == "done"  # status column
    attrs = json.loads(params[6])
    assert attrs["detector"] == "stuck" and attrs["severity"] in ("low", "medium", "high")


def test_join_complaints_matches_by_time_overlap():
    anomalies = [
        {
            "start_dt": NOW - timedelta(hours=5),
            "end_dt": NOW - timedelta(hours=1),
            "event_type": "anomaly:stuck",
        }
    ]
    complaints = [
        {"id": 1, "created_at": NOW - timedelta(hours=3)},  # inside episode
        {"id": 2, "created_at": NOW - timedelta(days=6)},  # long before
    ]
    joined = join_complaints(anomalies, complaints)
    assert joined[0]["anomalies"] and not joined[0]["data_looks_fine"]
    assert not joined[1]["anomalies"] and joined[1]["data_looks_fine"]


# ------------------------------------------------- a sweep reads each timestamp once (BUG-1814)


def test_a_sweep_parses_each_timestamp_once_however_many_peers_there_are(monkeypatch):
    from orchestrator.services.anomaly import detectors

    parsed = {"n": 0}
    parse = detectors._parse_ts

    def counting(raw):
        parsed["n"] += 1
        return parse(raw)

    monkeypatch.setattr(detectors, "_parse_ts", counting)
    series, candidates = {}, []
    for i in range(12):
        rows = [
            ((T0 + timedelta(minutes=10 * k)).strftime("%Y-%m-%d %H:%M:%S"), 20.0 + (k + i) % 5)
            for k in range(60)
        ]
        series[f"u{i}"] = rows
        candidates.append(
            Candidate(
                space_iri=f"b#r{i}",
                label=f"R{i}",
                floor=1,
                sensors={"temperature": {"uuid": f"u{i}", "stored_at": "b:x"}},
            )
        )
    AnomalyScanner("b", "b#")._detect(candidates, series)
    assert parsed["n"] == 12 * 60


def test_findings_are_written_in_groups_and_not_one_commit_each(monkeypatch):
    """The pool commits every statement by itself: a sweep waited for the disk per finding."""
    from orchestrator.services.anomaly import scanner as module

    monkeypatch.setattr(module, "_FINDINGS_PER_COMMIT", 4)
    findings = [_found(f"u-{n}", 1, 1) for n in range(10)]
    adapter = _FakeEventsAdapter(_FakeCursor(select_rows=[[]]))
    scanner = AnomalyScanner("tb", "http://example.org/tb#", adapter_getter=lambda key: adapter)
    assert sum(asyncio.run(scanner.persist(findings, NOW))) == 10
    conn = adapter._pool._conn
    assert conn.begun == conn.commits == 3  # after 3, after 7, and at the end
