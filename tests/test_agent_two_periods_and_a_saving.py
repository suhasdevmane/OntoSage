"""Which floor changed most between two periods, what a share less would save, and what is left.

"Which floor drove that?" took 134 s and listed one week (BUG-2448); "what would ten percent less
save us in a year?" was worked out rightly and refused (BUG-2447); "which ones are outstanding?",
after four fire doors were named as overdue, gave one of them (BUG-2449).
"""

import pytest

from orchestrator.services.agent import due
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.metered import share_less
from tests.test_agent_metered import (  # noqa: F401
    EARLIER,
    LATER,
    WEEKS,
    Reader,
    _days,
    ask,
    fresh_copies,
    graph,
)

pytestmark = pytest.mark.unit


class ByFloor(Reader):
    """``held``: start of the period -> {uuid: Stat}."""

    def __init__(self, held):
        super().__init__()
        self.held = held

    async def stats(self, points, start, end, above=None):
        self._stats = self.held.get(start, {})
        return await super().stats(points, start, end, above)


ONE, TWO = "00000001", "00000002"


def _held(one, two, earlier_days=7, first_day=0):
    return {
        LATER: {ONE: _days(7, one[1], LATER), TWO: _days(7, two[1], LATER)},
        EARLIER: {
            ONE: _days(earlier_days, one[0], EARLIER, first_day),
            TWO: _days(earlier_days, two[0], EARLIER, first_day),
        },
    }


def test_the_floors_are_in_order_of_how_much_they_changed(ask):  # noqa: F811
    got = ask(
        "compare", ByFloor(_held((4.0, 4.1), (3.0, 5.0))), quantity="electricity", of="floors",
        sides=WEEKS,
    )  # fmt: skip
    assert got["status"] == tb.OK
    assert [r["floor"] for r in got["floors"]] == ["Floor 2", "Floor 1"]
    assert got["floors"][0]["change"] == 1344.0  # 2 kWh more in each of 672 quarter hours
    assert got["floors"][0]["change_percent"] == 66.7
    assert got["earlier_period"]["start"].startswith("2026-07-27")
    assert "why_per_day" not in got


def test_a_period_read_in_part_is_compared_per_day(ask):  # noqa: F811
    """Half a week of readings made every floor "rise by 90 %" (BUG-1880)."""
    held = _held((4.0, 4.0), (3.0, 5.0), earlier_days=4, first_day=3)
    got = ask("compare", ByFloor(held), quantity="electricity", of="floors", sides=WEEKS)
    assert got["statistic"] == "total per day" and "why_per_day" in got
    by_floor = {r["floor"]: r["change"] for r in got["floors"]}
    assert by_floor == {"Floor 2": 192.0, "Floor 1": 0.0}


def test_two_floors_sides_must_be_periods(ask):  # noqa: F811
    got = ask("compare", ByFloor({}), quantity="electricity", of="floors",
              sides=[{"place": "floor 1"}, {"place": "floor 2"}])  # fmt: skip
    assert got["status"] == tb.BAD_ARGUMENTS


@pytest.mark.parametrize(
    "question, share",
    [
        ("What would ten percent less save us in a year?", 10),
        ("If we cut electricity by 15%, what do we save?", 15),
        ("What would a quarter less gas cost?", 25),
        ("Is it 10% less than last week?", None),
        ("Which rooms are at 50% humidity?", None),
        ("How do I save energy?", None),
    ],
)
def test_the_share_a_question_supposes(question, share):
    assert share_less(question) == share


def test_a_share_less_is_worked_out_over_a_year(ask):  # noqa: F811
    held = {LATER: {ONE: _days(7, 4.0, LATER), TWO: _days(7, 6.0, LATER)}}
    asked = "What would ten percent less electricity save us in a year?"
    week = {k: v for k, v in WEEKS[0].items() if k != "place"}
    got = ask(
        "read_period", ByFloor(held), asked, place="the building", quantity="electricity", **week
    )
    less = got["with_less_use"]
    assert (less["share_less"], less["a_year_at_this_rate"]) == ("10%", 350400)  # 960 kWh a day
    assert less["saved_in_a_year"] == 35040
    assert "no money" in less["saved_in_money"]  # this building records no tariff
    plain = ask("read_period", ByFloor(held), "How much did we use?", place="the building",
                quantity="electricity", **week)  # fmt: skip
    assert "with_less_use" not in plain


COMPARED = [
    {"tool": "read_period", "arguments": {"quantity": "electricity", **WEEKS[0]}},
    {"tool": "read_period", "arguments": {"quantity": "electricity", **WEEKS[1]}},
]


@pytest.mark.parametrize("question", ["Which floor drove that?", "Which floor went up the most?"])
def test_which_floor_drove_it_sets_the_same_two_periods_side_by_side(question):
    ((tool, asked),) = fa.lookups_known(question, COMPARED)
    assert (tool, asked["of"], asked["quantity"]) == ("compare", "floors", "electricity")
    assert {s["start"] for s in asked["sides"]} == {w["start"] for w in WEEKS}
    assert "compare" not in [t for t, _ in fa.lookups_known(question, COMPARED[:1]) or []]


def test_a_saving_begins_with_a_year_of_the_meter():
    ((tool, asked),) = fa.lookups_known("What would ten percent less save us in a year?", COMPARED)
    assert (tool, asked["quantity"], asked["place"]) == (
        "read_period",
        "electricity",
        "the building",
    )


@pytest.mark.parametrize(
    "question, about",
    [
        ("Which ones are outstanding?", "fire doors"),
        ("Have all the fire doors been inspected?", "fire doors"),
        ("Which fire doors are still to be inspected?", "fire doors"),
        ("What else is late?", None),
    ],
)
def test_what_is_outstanding_goes_on_from_what_was_named(question, about):
    before = [{"tool": "what_is_due", "arguments": {"about": "fire doors", "days_ahead": 7}}]
    ((tool, asked),) = fa.lookups_known(question, before)
    assert (tool, asked.get("about")) == ("what_is_due", about)


@pytest.mark.parametrize(
    "question", ["Which jobs are outstanding?", "Which invoices are outstanding?"]
)
def test_jobs_and_invoices_have_no_due_check(question):
    assert "what_is_due" not in [t for t, _ in fa.lookups_known(question, []) or []]


def test_all_the_fire_doors_are_the_fire_doors():
    assert due._HOW_MANY_OF_IT_RE.sub("", "all the fire doors") == "fire doors"
    assert due._HOW_MANY_OF_IT_RE.sub("", "fire doors") == "fire doors"
    assert due._HOW_MANY_OF_IT_RE.sub("", "alarm") == "alarm"


def test_what_is_outstanding_need_not_name_what_is_still_to_come():
    from orchestrator.services.agent.complete import coming_left_out

    result = {"due_soon": [{"what": "Roller shutter", "due": "2026-12-30", "id": "DR-3"}]}
    steps = [{"tool": "what_is_due", "arguments": {"about": "doors"}, "result": result}]
    assert not coming_left_out("Which ones are outstanding?", "Four doors are overdue.", steps)
    assert not coming_left_out("Have all the doors been inspected?", "No, four are not.", steps)
    assert coming_left_out("Which doors need doing before February?", "Four are overdue.", steps)


JOBS = {
    "status": "ok",
    "rows": [
        {"id": "WO-17", "register": "WorkOrder", "name": "Service", "locationText": "Main lift"},
        {"id": "WO-31", "register": "WorkOrder", "name": "Fan belt", "locationText": "Exhaust Fan"},
        {
            "id": "WO-32",
            "register": "WorkOrder",
            "name": "Leak",
            "locationText": "Room 2.1, floor 2",
        },
    ],
}


@pytest.mark.parametrize(
    "question, answer, wrong",
    [
        ("What's the lift's history?", "WO-17, a service, and WO\u201131, a fan belt.", ["WO-31"]),
        ("What work was done on the lift?", "WO-17 service.", []),
        ("What's the lift's history?", "WO-17. WO-31 was on the exhaust fan.", []),
        ("What work was done on floor 2?", "WO-31 and WO-32.", []),  # a place, not a thing
        ("When is the lift free?", "WO-31", []),
    ],
)
def test_work_on_other_things_is_no_history_of_this_one(question, answer, wrong):
    """BUG-2450: a lift engineer was given the jobs of a fan, a turnstile and a pump."""
    from orchestrator.services.agent.complete import work_on_other_things

    told = work_on_other_things(question, answer, [{"tool": "search_everything", "result": JOBS}])
    assert bool(told) is bool(wrong)
    assert all(w in told for w in wrong)
