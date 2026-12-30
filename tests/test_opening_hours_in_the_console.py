# -*- coding: utf-8 -*-
"""Opening hours and closures, set in the console and kept in one file of their own."""

from __future__ import annotations

import asyncio

import pytest

from orchestrator.services import opening_admin as oa

pytestmark = pytest.mark.unit

NS = "http://example.com/mill#"
WHOLE = f"{NS}Mill"
BY_HAND = (
    f"@prefix bldg: <{NS}> .\n@prefix o: <http://ontosage.org/capabilities#> .\n"
    "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
    "# a remark somebody wrote\n"
    'bldg:Mill o:openingHours "Mon-Fri 08:00-18:00" .\n'
    'bldg:c1 a o:ClosurePeriod ; rdfs:label "Fair" ; o:appliesTo bldg:Mill ;\n'
    '  o:startedAt "2026-08-31T00:00:00" ; o:endedAt "2026-09-01T00:00:00" .\n'
)


@pytest.fixture
def mill(tmp_path, monkeypatch):
    async def kept(name, text, **_more):
        (tmp_path / name).write_text(text, encoding="utf-8")
        return {"ok": True, "file": name}

    monkeypatch.setattr(oa.store, "writable_input_dir", lambda: tmp_path)
    monkeypatch.setattr(oa.store, "persist_ttl_file", kept)
    monkeypatch.setattr(oa.settings, "BUILDING_ID", "mill")
    monkeypatch.setattr(oa.settings, "BUILDING_NAMESPACE", NS)
    return tmp_path


def _run(coroutine):
    return asyncio.run(coroutine)


def _closure(**more):
    given = {"id": "", "title": "New Year", "start": "2026-12-24T18:00", "end": "2027-01-04T07:00"}
    return oa.Closure(**{**given, **more})


def test_hours_are_set_and_read_as_a_week(mill):
    _run(oa.set_hours(WHOLE, "Mon-Fri 07:00-19:00; Sat 09:00-13:00"))
    said = oa.read(WHOLE)
    assert said["week"][0] == "Monday: 07:00 to 19:00"
    assert said["week"][6] == "Sunday: closed"
    assert said["hours_file"] == "mill_calendar.ttl"


def test_hours_that_are_not_understood_are_refused(mill):
    with pytest.raises(ValueError, match="not understood"):
        _run(oa.set_hours(WHOLE, "whenever we like"))
    assert not list(mill.iterdir())


def test_hours_stated_in_another_file_are_changed_there_and_its_remarks_stay(mill):
    (mill / "site.ttl").write_text(BY_HAND)
    _run(oa.set_hours(WHOLE, "Mon-Sun 09:00-17:00"))
    text = (mill / "site.ttl").read_text()
    assert "Mon-Sun 09:00-17:00" in text and "# a remark somebody wrote" in text
    assert not (mill / "mill_calendar.ttl").exists()


def test_a_closure_is_added_changed_and_taken_away(mill):
    made = _run(oa.save_closure(WHOLE, _closure(reason='The "long" one')))
    one = oa.read(WHOLE)["closures"][0]
    assert one["title"] == "New Year" and one["reason"] == 'The "long" one' and one["editable"]
    _run(oa.save_closure(WHOLE, _closure(id=made["id"], title="Winter")))
    held = oa.read(WHOLE)["closures"]
    assert [c["title"] for c in held] == ["Winter"]
    _run(oa.remove_closure(WHOLE, made["id"]))
    assert oa.read(WHOLE)["closures"] == []


def test_setting_the_hours_keeps_the_closures_and_the_other_way_round(mill):
    _run(oa.save_closure(WHOLE, _closure()))
    _run(oa.set_hours(WHOLE, "Mon-Fri 07:00-19:00"))
    _run(
        oa.save_closure(
            WHOLE, _closure(title="Easter", start="2027-04-02T00:00", end="2027-04-05T00:00")
        )
    )
    said = oa.read(WHOLE)
    assert said["hours"] == "Mon-Fri 07:00-19:00" and len(said["closures"]) == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"end": "2026-12-01T00:00"},
        {"title": "  "},
        {"start": "soon"},
        {"of": "http://example.com/x> . <a"},
    ],
)
def test_a_closure_that_cannot_be_is_refused(mill, bad):
    with pytest.raises(ValueError):
        _run(oa.save_closure(WHOLE, _closure(**bad)))


def test_a_closure_written_by_hand_is_shown_and_left_to_its_file(mill):
    (mill / "site.ttl").write_text(BY_HAND)
    one = oa.read(WHOLE)["closures"][0]
    assert one["file"] == "site.ttl" and not one["editable"]
    for change in (
        oa.remove_closure(WHOLE, one["id"]),
        oa.save_closure(WHOLE, _closure(id=one["id"])),
    ):
        with pytest.raises(ValueError, match="another file"):
            _run(change)
