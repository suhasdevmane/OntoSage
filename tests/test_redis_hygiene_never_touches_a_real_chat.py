# -*- coding: utf-8 -*-
"""W01: the purge removes harness residue and can never match a person's conversation.

On 2026-09-18 Redis sat at 99.77% of its cap because ~16,000 harness conversations were never
deleted. The remedy deletes keys, so the property that matters is what it can NOT delete.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "redis_hygiene.py"


def _load():
    spec = importlib.util.spec_from_file_location("redis_hygiene", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["redis_hygiene"] = mod
    spec.loader.exec_module(mod)
    return mod


rh = _load()

#: Ids that came from real Open WebUI chats and sessions (observed shapes, 2026-09-18).
REAL = [
    "owui_f89723ea7b605165:openwebui_user",
    "owui_606290a81b292d80:openwebui_user:meta",
    "owui_070acaa1c2bffd36:openwebui_user",
    # POST /chat names a conversation after the session the caller gives (BUG-1827).
    "conv_7f3a9c1e-2b4d-4c5e-9f60-aa11bb22cc33:someone",
    "conv_1766650000000:someone",
    "conv_console-1a2b3c4d:someone",
]
HARNESS = [
    "conv_baseline-cf5d1940:admin@ontosage",
    "owui_rehearsal-5b8b40ad:openwebui_user",
    "owui_replay-1a2b3c4d:openwebui_user",
    "owui_diag-9f8e7d6c:openwebui_user",
    "owui_regr-20261010_091500-12:openwebui_user",
    "owui_probe-0a1b2c3d4e5f:openwebui_user",
    "owui_compound-eval-0a1b2c3d:openwebui_user",
    "conv_regtest-0a1b2c3d:regtest",
]


def _matches(key_id: str) -> bool:
    return any(key_id.startswith(p) for p in rh.HARNESS_PREFIXES)


@pytest.mark.parametrize("key_id", REAL)
def test_a_real_chat_never_matches_a_harness_prefix(key_id):
    assert not _matches(key_id), key_id


@pytest.mark.parametrize("key_id", HARNESS)
def test_every_harness_shape_is_matched(key_id):
    assert _matches(key_id), key_id


def test_only_conversation_families_are_scanned():
    """Sessions, users, caches and the compiled-query cache are never in a purge pattern."""
    assert set(rh.KEY_FAMILIES) == {"conversation", "messages"}
    for protected in ("session", "user", "user_sessions", "cache", "resp_cache", "cqir_compile"):
        assert protected not in rh.KEY_FAMILIES


def test_the_scan_patterns_are_prefix_scoped_not_family_wide(monkeypatch):
    seen = []
    monkeypatch.setattr(rh, "_scan", lambda c, pattern: seen.append(pattern) or [])
    rh.harness_keys("redis-memory-store")
    assert seen, "nothing was scanned"
    for pattern in seen:
        family, _, rest = pattern.partition(":")
        assert family in rh.KEY_FAMILIES
        assert rest != "*", "a family-wide pattern would delete real chats"
        assert any(rest.startswith(p) for p in rh.HARNESS_PREFIXES), pattern


def test_memory_parses_used_cap_and_fraction(monkeypatch):
    info = "used_memory:1073741824\nmaxmemory:2147483648\nmaxmemory_policy:allkeys-lru\n"
    monkeypatch.setattr(rh, "_cli", lambda *a, **k: info)
    m = rh.memory("x")
    assert m["fraction"] == pytest.approx(0.5)
    assert m["policy"] == "allkeys-lru"


def test_check_fails_over_the_limit_and_passes_under_it(monkeypatch, capsys):
    monkeypatch.setattr(rh, "harness_keys", lambda c, p: [])
    monkeypatch.setattr(
        rh, "memory", lambda c: {"used": 2, "cap": 2, "fraction": 0.997, "policy": "allkeys-lru"}
    )
    assert rh.main(["--check"]) == 1
    monkeypatch.setattr(
        rh, "memory", lambda c: {"used": 1, "cap": 100, "fraction": 0.01, "policy": "allkeys-lru"}
    )
    assert rh.main(["--check"]) == 0


def test_dry_run_deletes_nothing(monkeypatch):
    called = []
    monkeypatch.setattr(rh, "harness_keys", lambda c, p: ["conversation:conv_regtest-x"])
    monkeypatch.setattr(rh, "purge", lambda c, k: called.append(k) or 0)
    monkeypatch.setattr(
        rh, "memory", lambda c: {"used": 1, "cap": 100, "fraction": 0.01, "policy": "allkeys-lru"}
    )
    assert rh.main(["--purge", "--dry-run"]) == 0
    assert called == []


def test_only_the_named_families_are_looked_at(monkeypatch):
    """A benchmark in progress keeps its own conversations when other families are named."""
    seen = []
    monkeypatch.setattr(rh, "_scan", lambda c, pattern: seen.append(pattern) or [])
    monkeypatch.setattr(
        rh, "memory", lambda c: {"used": 1, "cap": 100, "fraction": 0.01, "policy": "allkeys-lru"}
    )
    assert rh.main(["--purge", "--only", "owui_regr-"]) == 0
    assert seen == ["conversation:owui_regr-*", "messages:owui_regr-*"]


def test_a_prefix_that_is_not_listed_cannot_be_asked_for():
    with pytest.raises(SystemExit):
        rh.main(["--purge", "--only", "conv_"])


def test_a_batch_fits_on_a_windows_command_line(monkeypatch):
    """The first real purge of gate conversations stopped part way: the command was too long."""
    longest = []
    monkeypatch.setattr(
        rh, "_cli", lambda c, *a, **k: longest.append(len(" ".join(a))) or str(len(a) - 1)
    )
    keys = [
        f"conversation:owui_compound-eval-{'0' * 36}:openwebui_user:meta-{i}" for i in range(999)
    ]
    assert rh.purge("x", keys) == 999
    assert max(longest) < 30000


def test_the_gate_removes_only_the_conversations_of_its_own_run(monkeypatch):
    from scripts import redis_hygiene, regression_answerability

    seen, gone = [], []
    monkeypatch.setattr(redis_hygiene, "_scan", lambda c, p: seen.append(p) or [p[:-1] + "1:u"])
    monkeypatch.setattr(redis_hygiene, "purge", lambda c, keys: gone.extend(keys) or len(keys))
    assert regression_answerability.forget_conversations("091500") == 2
    assert seen == ["conversation:owui_regr-091500-*", "messages:owui_regr-091500-*"]
    assert all("owui_regr-091500-" in key for key in gone)


def test_a_store_that_cannot_be_reached_does_not_fail_the_gate(monkeypatch, capsys):
    from scripts import redis_hygiene, regression_answerability

    def down(*_a, **_k):
        raise RuntimeError("no such container")

    monkeypatch.setattr(redis_hygiene, "_scan", down)
    assert regression_answerability.forget_conversations("091500") == 0
    assert "still in Redis" in capsys.readouterr().err
