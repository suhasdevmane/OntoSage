# -*- coding: utf-8 -*-
"""A setting changed in the console is at work after a restart, and only the ones that can be."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from shared import saved_settings as ss

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def place(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_LIMIT", "10")
    env = tmp_path / ".env"
    env.write_text('# mine\nSOME_LIMIT=20  # was 10\nWORDS="a # b"\nREDIS_HOST=elsewhere\n')
    return tmp_path / "note.json", env


def test_a_changed_setting_is_taken_at_the_next_start_and_at_the_one_after(place):
    note, env = place
    ss.changed(["SOME_LIMIT"], note)
    assert ss.apply(note, env) == ["SOME_LIMIT"] and os.environ["SOME_LIMIT"] == "20"
    os.environ["SOME_LIMIT"] = "10"  # a restart gives the container its first values again
    assert ss.apply(note, env) == ["SOME_LIMIT"]


def test_a_container_made_anew_has_its_own_values(place, monkeypatch):
    note, env = place
    ss.changed(["SOME_LIMIT"], note)
    monkeypatch.setenv("SOME_LIMIT", "30")
    assert ss.apply(note, env) == [] and os.environ["SOME_LIMIT"] == "30"
    monkeypatch.setenv("SOME_LIMIT", "10")
    assert ss.apply(note, env) == [], "the note is dropped once it is out of date"


def test_a_file_changed_by_hand_changes_nothing_by_itself(place):
    assert ss.apply(*place) == [] and os.environ["SOME_LIMIT"] == "10"


def test_a_new_setting_is_taken_and_quotes_and_remarks_are_read_as_compose_does(place, monkeypatch):
    note, env = place
    monkeypatch.delenv("WORDS", raising=False)
    ss.changed(["WORDS"], note)
    assert ss.apply(note, env) == ["WORDS"] and os.environ.pop("WORDS") == "a # b"


def test_what_other_containers_were_started_with_waits_for_new_containers(place):
    note, env = place
    shared = ["REDIS_HOST", "POSTGRES_USER_PASSWORD", "PIPELINE_API_KEY", "GRAPHDB_PASSWORD"]
    ss.changed(shared, note)
    assert ss.apply(note, env) == []
    assert ss.needs_new_containers([*shared, "SOME_LIMIT"]) == sorted(shared)


@pytest.mark.parametrize(
    "key", ["MODEL_PROVIDER", "OPENAI_API_KEY", "MYSQL_HOST", "METERS_PASSWORD"]
)
def test_the_model_and_the_databases_of_readings_need_only_a_restart(key):
    assert ss.needs_new_containers([key]) == []


def test_no_value_is_written_down(place, monkeypatch):
    note, _env = place
    monkeypatch.setenv("SOME_SECRET", "hunter2")
    ss.changed(["SOME_SECRET"], note)
    assert "hunter2" not in note.read_text()


def test_the_settings_are_read_after_the_note_is():
    text = (ROOT / "shared" / "config.py").read_text(encoding="utf-8")
    assert text.index("saved_settings.apply()") < text.index("\nsettings = Settings()")
