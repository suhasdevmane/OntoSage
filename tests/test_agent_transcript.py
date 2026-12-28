# -*- coding: utf-8 -*-
"""Turns are kept for measuring only when a file is set, and never at the cost of an answer."""

import asyncio
import json

import pytest

from orchestrator.services.agent import transcript

pytestmark = pytest.mark.unit

OUT = {
    "answer": "Room 1 is at 21.4 °C.",
    "steps": [
        {
            "tool": "read_now",
            "arguments": {"place": "Room 1", "quantity": "temperature"},
            "status": "ok",
            "result": {"status": "ok", "value": 21.4, "unit": "°C"},
        }
    ],
    "model_calls": 2,
    "seconds": 5.1,
}
RECORD = {"accepted": True, "text": "Room 1 is at 21.4 °C.", "reason": "answered"}


def _keep(**kw):
    asyncio.run(transcript.keep("How warm is Room 1?", "", kw.pop("history", []), OUT, RECORD))


def test_nothing_is_kept_unless_a_file_is_set(monkeypatch, tmp_path):
    monkeypatch.setattr(transcript, "where", lambda: "")
    monkeypatch.setattr(transcript, "_add", lambda *a: pytest.fail("written"))
    _keep()


def test_a_turn_is_one_line_with_what_the_model_was_shown(monkeypatch, tmp_path):
    to = tmp_path / "turns" / "t.jsonl"
    monkeypatch.setattr(transcript, "where", lambda: str(to))
    _keep(history=[{"role": "user", "content": "Hello"}])
    _keep()
    rows = [json.loads(x) for x in to.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2 and rows[0]["before"] == [{"role": "user", "content": "Hello"}]
    assert "21.4" in rows[0]["steps"][0]["shown"] and rows[0]["accepted"]


def test_a_file_that_cannot_be_written_costs_no_answer(monkeypatch):
    def broken(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(transcript, "where", lambda: "x")
    monkeypatch.setattr(transcript, "_add", broken)
    _keep()


def test_the_setting_is_empty_by_default():
    from shared.config import Settings

    assert Settings.model_fields["AGENT_TRANSCRIPTS_TO"].default == ""
