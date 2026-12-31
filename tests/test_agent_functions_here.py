# -*- coding: utf-8 -*-
"""What the building does not do is not told as something it does (30 December 2026)."""

import pytest

from orchestrator.services.agent import functions_here
from orchestrator.services.agent import registers as reg

pytestmark = pytest.mark.unit

_ROW = reg.Record(
    "http://x/33",
    "BuildingFunction",
    "Sockets switched off when nobody is there",
    {"recordId": "BF-033", "functionInPlace": "no", "howItWorks": "Nothing switches them."},
)
_STEPS = [{"tool": "search_everything", "result": {"found": [{"nearest": [_ROW.shown()]}]}}]
_NOTES = f"- 1 row of the register 'Building function' with standby: BF-033 {_ROW.called}"


@pytest.mark.parametrize("steps, notes", [(_STEPS, ""), ([], _NOTES)])
@pytest.mark.parametrize(
    "answer, told",
    [
        ("All sockets are switched off automatically in an empty room (record BF-033).", True),
        ("Its sockets are switched off by the building at night.", True),
        ("The sockets are not switched off by the building (BF-033).", False),
        ("Nothing here switches the sockets off, so equipment left on keeps using power.", False),
        ("The meters are read by floor.", False),
    ],
)
def test_what_a_record_says_is_not_done_is_not_told_as_done(steps, notes, answer, told):
    said = functions_here.told_as_done(answer, steps, notes)
    assert bool(said) is told
    assert not told or ("BF-033" in said and "NOT in this building" in said)


def test_a_function_the_building_has_is_told_as_it_is():
    row = reg.Record("http://x/1", "BuildingFunction", "Fresh air follows the CO2", {"functionInPlace": "yes"})  # fmt: skip
    steps = [{"tool": "query_records", "result": {"rows": [row.shown()]}}]
    assert functions_here.told_as_done("Fresh air follows the CO2 of the rooms.", steps) == ""
