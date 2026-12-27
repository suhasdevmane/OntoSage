"""A record of one month is not given as the figure of another.

BUG-2144: "how much did we spend on electricity in November?" was answered with the amount of the
register's only electricity line, which is of August.
"""

from datetime import datetime

import pytest

from orchestrator.services.agent import another_period as ap
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import wrong_now

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 26, 9, 0)
ROW = {"id": "C-1", "name": "Water supply", "financialPeriod": "2026-08", "actualAmount": "912.5"}


@pytest.mark.parametrize(
    "question, months",
    [
        ("How much did we spend on water in November?", ["2026-11"]),
        ("What did water cost in August 2025?", ["2025-08"]),
        ("What did water cost in 2026-07?", ["2026-07"]),
        ("What did we spend last month?", ["2026-11"]),
        ("What have we spent this month?", ["2026-12"]),
        ("What did water cost last quarter?", ["2026-07", "2026-08", "2026-09"]),
        ("What is the water budget?", []),
        ("In May I will need more", []),
        ("May I see what was spent?", []),
        ("What did we spend last week?", []),
    ],
)
def test_the_months_a_question_is_about(question, months):
    assert ap.months_asked(question, NOW) == months


def _result(*rows):
    return {"status": "ok", "matched": len(rows), "rows": list(rows), "totals": {"x": 1}}


def test_rows_of_another_month_are_handed_over_as_such():
    got = ap.set_aside(_result(ROW), "rows", "What did water cost in November?", NOW, "nothing")
    assert got["status"] == "nothing" and got[ap.SET_ASIDE] == [ROW]
    assert "rows" not in got and "totals" not in got
    assert "2026-11" in got["note"] and "2026-08" in got["note"]


@pytest.mark.parametrize(
    "question, rows",
    [
        ("What did water cost in August?", [ROW]),
        ("What does water cost?", [ROW]),
        ("What did water cost in November?", [ROW, {**ROW, "financialPeriod": "2026-11"}]),
        ("What did water cost in November?", [{"name": "Water meter", "status": "active"}]),
        ("What did water cost in November?", []),
    ],
)
def test_a_result_that_fits_or_holds_no_month_is_left_alone(question, rows):
    assert ap.set_aside(_result(*rows), "rows", question, NOW, "nothing") == _result(*rows)


@pytest.mark.parametrize(
    "answer, wrong",
    [
        ("In November we spent \u00a3912.50 on water.", True),
        ("Nothing is recorded for November. In August it was \u00a3912.50.", False),
        ("Nothing is recorded for November; for 2026\u201108 it was 912.5.", False),
        ("Nothing is recorded for November.", False),
    ],
)
def test_an_amount_of_another_month_is_named_with_its_month(answer, wrong):
    aside = ap.set_aside(_result(ROW), "rows", "What did water cost in November?", NOW, "nothing")
    said = ap.given_as_asked(answer, [{"result": aside}, {"result": {"status": "ok"}}])
    assert bool(said) is wrong and (not wrong or "2026-08" in said)


def test_a_new_starter_is_not_told_which_shutters_are_due():
    due = ["what_is_due", "what_is_wrong_now"]
    asked = "I start working here on Monday, what do I need to do first?"
    assert [t for t, _ in fa.lookups_known(asked, [])] != due
    assert [t for t, _ in fa.lookups_known("What do we need to do first?", [])] == due


def test_the_things_a_question_names_are_not_cut_from_a_long_list():
    """The door was the thirteenth of the lines a register marks, and twelve are shown."""
    lines = [("a register", {"what": f"Alarm zone - Floor {i}"}) for i in range(1, 20)]
    lines.append(("a register", {"what": "Corridor fire door"}))
    named = wrong_now._named_in("Are any doors on the first floor reported faulty?", lines)
    assert [x["what"] for x in named] == ["Corridor fire door"]
    assert wrong_now._named_in("What needs my attention first today?", lines) == []
