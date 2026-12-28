# -*- coding: utf-8 -*-
"""What a lookup found and an answer left out, asked for once more before anybody reads it.

Twelve of twenty-two overdue checks were given as all of them; a figure was called normal "since
no limit is set" with the comparison made and not told; cost lines that end in August were up to
date in December. Every figure in those answers was right.
"""

import re

import pytest

from orchestrator.services.agent import complete, first_attempt, question_notes
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent.second_attempt import objection_to

pytestmark = pytest.mark.unit


def step(result, tool="query_records", **arguments):
    return {"tool": tool, "status": "ok", "arguments": arguments, "result": result}


LATE = [
    {"id": f"FX-{n:02d}", "name": f"Extinguisher {n:02d}", "nextTestDue": f"2031-03-{n:02d}"}
    for n in range(1, 9)
]


def late(rows=LATE, matched=None):
    return step({"past_their_due_date": {"matched": matched or len(rows), "rows": rows}})


def naming(n):
    return "The overdue checks are:\n" + "\n".join(f"- {r['name']} ({r['id']})" for r in LATE[:n])


@pytest.mark.parametrize(
    "question, answer, objects",
    [
        ("which extinguisher checks have lapsed", naming(5), True),
        ("which extinguisher checks have lapsed", naming(8), False),
        ("which extinguisher checks have lapsed", "8 are overdue.\n" + naming(5), False),
        ("which checks are overdue", naming(5) + "\nand others", False),
        ("which check is the most overdue", naming(3), False),
        ("which checks are overdue", naming(1), False),  # it has chosen one
        ("who tests the extinguishers", naming(5), False),
    ],
)
def test_overdue_records_left_out_of_a_whole_list_are_named(question, answer, objects):
    said = complete.late_left_out(question, answer, [late()])
    assert bool(said) is objects
    if objects:
        assert "8 records" in said and "FX-06" in said and "FX-01" not in said


def rows(*fields):
    return [reg.Record(f"iri:R-{i}", "Thing", f"row {i}", f) for i, f in enumerate(fields)]


def test_every_overdue_row_is_shown_and_a_cut_is_said():
    book = reg.Registers
    many = rows(*({"nextTestDue": f"2030-01-{1 + n % 28:02d}"} for n in range(50)))
    of = book.past_due(many[:22], "2031-06-01")["past_their_due_date"]
    assert of["matched"] == len(of["rows"]) == 22 and "not_listed_here" not in of
    of = book.past_due(many, "2031-06-01")["past_their_due_date"]
    assert (of["matched"], len(of["rows"]), of["not_listed_here"]) == (50, 40, 10)


@pytest.mark.parametrize(
    "answer, objects",
    [
        ("It is normal. There is no target or limit set for this quantity.", True),
        ("It is normal: 0 kW is what is usual at this hour.", False),
        ("Yes, the same hours on two earlier Saturdays read 0 kW too.", False),
    ],
)
def test_a_figure_called_normal_says_beside_what(answer, objects):
    made = step({"is_it_usual": "0 kW is the same as the usual 0 kW"}, "compare_with_usual")
    assert bool(complete.usual_left_out(answer, [made])) is objects
    assert not complete.usual_left_out(answer, [step({"newest": 0})])


METER = {
    "newest": 32.76,
    "unit": "kWh",
    "power_now": {"newest": 25.51, "unit": "kW", "time": "2031-06-01 10:00"},
}


@pytest.mark.parametrize(
    "answer, objects",
    [
        ("The building's consumption is 32.76 kWh and the panels make 0 kW.", True),
        ("The building draws 25.51 kW now.", False),
        ("The meter counted 32.76 kWh in its last interval.", False),
        ("It used 132.76 kWh yesterday.", False),
    ],
)
def test_an_amount_is_not_given_as_what_is_drawn_now(answer, objects):
    said = complete.amount_given_as_a_load(answer, [step(METER, "read_now")])
    assert bool(said) is objects
    assert not objects or "25.51 kW" in said


@pytest.mark.parametrize(
    "answer, days, objects",
    [
        ("Yes. Every row of August was counted.", 117, True),
        ("The totals are from every row.", 117, True),
        ("No: the newest line is of August 2031, and nothing later is held.", 117, False),
        ("The newest row is dated 2031-08-31.", 117, False),
        ("Yes. Every row was counted.", 3, False),
    ],
)
def test_figures_that_end_months_ago_are_not_up_to_date(answer, days, objects):
    held = step({"newest_row_of_this_register": {"dated": "2031-08-31", "days_ago": days}})
    assert bool(complete.current_though_old(answer, [held])) is objects


def test_the_checks_are_asked_of_every_answer():
    said = objection_to(naming(5), [late()], "which extinguisher checks have lapsed")
    assert "8 records are past their due date" in said


def test_the_newest_day_is_of_what_happened_and_not_of_what_is_due():
    of = rows(
        {"effectiveFrom": "2031-08-01", "nextTestDue": "2032-01-01"},
        {"surveyedOn": "2031-08-20", "expiresOn": "2031-08-25"},
        {"effectiveFrom": "2031-12-01"},
    )
    assert reg.Registers.newest_day(of, "2031-09-30") == "2031-08-20"
    assert reg.Registers.newest_day(rows({"nextTestDue": "2030-01-01"}), "2031-09-30") == ""


def test_what_is_promised_stands_beside_what_is_spent():
    sums = {"actualAmount": 200.0, "budgetAmount": 250.0, "committedAmount": 60.0}
    of = reg.Registers.against_budget(sums)["against_the_budget"]
    assert (of["left_of_the_budget_now"], of["left_once_those_are_paid"]) == (50.0, -10.0)
    assert of["spent_with_committed_and_accrued"] == 260.0
    assert not reg.Registers.against_budget({"actualAmount": 1.0, "budgetAmount": 2.0})
    assert not reg.Registers.against_budget({"committedAmount": 1.0, "attendees": 2.0})


def manuals(state="outstanding"):
    of = {"id": "HO-X-1", "coveredScope": "Fan 1", "documentKind": "O&M manual"}
    return step({"status": "ok", "rows": [{**of, "recordStatus": state}]})


@pytest.mark.parametrize(
    "question, answer, state, objects",
    [
        ("do we have the manual", "Yes. The record HO-X-1 holds an O&M manual.", "outstanding", 1),
        ("do we have the manual", "Yes. The record HO\u2011X\u20111 holds it.", "outstanding", 1),
        ("which manuals are there", "Yes: HO-X-1.", "outstanding", 1),
        ("do we have the manual", "No: HO-X-1 is outstanding.", "outstanding", 0),
        ("do we have the manual", "It has not been received (HO-X-1).", "outstanding", 0),
        ("do we have the manual", "Yes, HO-X-1 is held.", "held", 0),
        ("who looks after that", "Fan 1 (HO-X-1) is with Estates.", "outstanding", 0),
        ("is the door safe", "Yes, HO-X-1 is a fire door.", "out_of_service", 1),
        ("do we have the manual", "Yes, HO-X-12 is held.", "outstanding", 0),
    ],
)
def test_a_state_that_turns_the_answer_round_is_told(question, answer, state, objects):
    assert bool(complete.state_left_out(question, answer, [manuals(state)])) is bool(objects)


def test_the_largest_amounts_come_first():
    of = rows(*({"actualAmount": v} for v in ("4,200", "38150.4", "0", "9240", "not known")))
    first = reg.Registers.spent_most(of)["largest_amounts_spent_first"]
    assert [r["spent"] for r in first] == [38150.4, 9240.0, 4200.0, 0.0]
    assert reg.Registers.spent_most(of[:3]) == {}


def air(**where):
    parts = [
        {"quantity": q, "value": 1, "recommended_range": {"to": 2, "average_is": w}}
        for q, w in where.items()
    ]
    return {"tool": "read_now", "status": "ok", "result": {"status": "ok", "made_of": parts}}


@pytest.mark.parametrize(
    "answer, step, wrong",
    [
        ("The air is within acceptable limits. PM₂.₅ is 16.8.", air(co2="inside it", pm25="above it"), "pm25"),
        ("Ventilation is keeping up today.", air(co2="inside it", pm25="above it"), "pm25"),
        ("PM2.5 is above the limit; CO2 is within its range.", air(co2="inside it", pm25="above it"), ""),
        ("CO₂ is within its limits. PM2.5 is above it.", air(co2="inside it", pm25="above it"), ""),
        ("The air is within the limits.", air(co2="inside it"), ""),
        ("The CO₂ has been elevated for 4 hours.", air(co2="inside it"), "elevated"),
        ("The CO₂ was not elevated.", air(co2="inside it"), ""),
        ("The CO₂ has been elevated for 4 hours.", air(co2="above it"), ""),
    ],
)  # fmt: skip
def test_the_word_for_a_reading_is_what_its_range_says(answer, step, wrong):
    said = complete.called_well_or_ill_wrongly(answer, [step])
    assert (wrong in said) if wrong else said == ""


JOBS = {
    "tool": "query_records",
    "result": {
        "rows": [
            {"id": "WO-031", "name": "Fan belt", "locationText": "Exhaust Fan - Parking"},
            {"id": "WO-020", "name": "Filter", "locationText": "Air Handling Unit - Floor 2"},
            {"id": "AEP-02", "name": "AHU-02", "aboutEquipment": "Air Handling Unit - Floor 2"},
        ]
    },
}


@pytest.mark.parametrize(
    "answer, wrong",
    [
        ("The last job on AHU-02 was WO‑031, a fan belt.", True),
        ("The last job on AHU-02 was WO-020, a filter.", False),
        ("No job is recorded for AHU-02; WO-031 was of the Exhaust Fan - Parking.", False),
        ("The last job was a fan belt.", False),
    ],
)
def test_a_record_is_given_for_the_thing_it_is_of(answer, wrong):
    told = complete.a_record_of_another("Who did the last job on AHU-02?", answer, [JOBS])
    assert bool(told) is wrong
    assert complete.a_record_of_another("Who did the last job?", answer, [JOBS]) == ""


def test_a_day_behind_us_is_not_upcoming():
    late = "All bins are overdue. The earliest upcoming collection is on 2020-09-22."
    assert "2020-09-22" in sa.upcoming_and_gone(late)
    assert sa.upcoming_and_gone("The one that was due on 2020-09-22 is overdue.") == ""


@pytest.mark.parametrize(
    "said, want",
    [
        (
            "Room 1.04: next due 2020-09-19.",
            "Room 1.04: next due 2020-09-19 (this date has passed).",
        ),
        (
            "SVC-11, next due 2020\u201111\u201117, quarterly.",
            "SVC-11, next due 2020\u201111\u201117 (this date has passed), quarterly.",
        ),
        ("Its next inspection is on 3 May 2020.", None),
        ("next due 2020-09-19, which is overdue.", "next due 2020-09-19, which is overdue."),
        ("next due 2099-09-19.", "next due 2099-09-19."),
        ("It was last done on 2020-09-19.", "It was last done on 2020-09-19."),
    ],
)
def test_a_next_date_behind_us_is_marked(said, want):
    got = sa.due_dates_gone_by(said)
    assert got == (want or "Its next inspection is on 3 May 2020 (this date has passed).")


def paid(code="GBP", **more):
    return {"tool": "query_records", "result": {"status": "ok", "amounts_are_in": code, **more}}


@pytest.mark.parametrize(
    "text, question, step, want",
    [
        ("It cost $38,150.40.", "what did it cost", paid(), "It cost £38,150.40."),
        ("It cost £5.", "what did it cost", paid("EUR"), "It cost €5."),
        ("It cost $5.", "what did it cost", paid("CHF"), "It cost CHF 5."),
        ("It cost $5.", "what did it cost", paid("no currency is recorded: ..."), "It cost 5."),
        ("It cost $5.", "is $5 right", paid(), "It cost $5."),
        ("It cost $5.", "what did it cost", {"tool": "find_record", "result": {}}, "It cost $5."),
    ],
)
def test_an_amount_has_the_sign_of_the_buildings_currency(text, question, step, want):
    assert sa.in_its_currency(text, question, [step]) == want


@pytest.mark.parametrize(
    "answer, found, wrong",
    [
        ("Parking is free to use, and has six bays.", "NO PARKING CHARGE IS RECORDED", True),
        ("There is no charge for parking.", "a permit is required", True),
        ("Printing is free.", "Printing is free of charge for staff", False),
        ("No charge is recorded for parking.", "", False),
        ("Room 7.31 is free at 10:00.", "", False),
        ("Parking costs 4 a day.", "4 a day", False),
    ],
)
def test_no_recorded_charge_is_not_free(answer, found, wrong):
    step = {"tool": "find_facility_or_topic", "result": {"facts": [{"answer": found}]}}
    assert bool(sa.said_to_be_free(answer, [step])) is wrong


def test_the_biggest_overspend_is_not_the_biggest_amount():
    of = rows(
        {"budgetAmount": "27,500.00", "actualAmount": "29,100.00"},
        {"budgetAmount": "6000", "actualAmount": "9240"},
        {"budgetAmount": "31000", "actualAmount": "31000"},
        {"budgetAmount": "100", "actualAmount": "not known"},
    )
    held = reg.Registers.over_budget(of)["over_their_budget"]
    assert (held["how_many"], held["over_by_in_all"]) == (2, 4840.0)
    assert [o["over_by"] for o in held["furthest_over_first"]] == [3240.0, 1600.0]
    assert not reg.Registers.over_budget(rows({"attendees": "4"}, {"budgetAmount": "5"}))


@pytest.mark.parametrize(
    "question, yes",
    [
        ("is that up to date", True),
        ("Are these figures still current?", True),
        ("how recent are the records", True),
        ("are the fire drills up to date", False),  # a check that is kept, not a figure
        ("how old is the boiler", False),
        ("is the lift currently working", False),
        ("what is the current temperature", False),
    ],
)
def test_how_current_is_asked_of_figures(question, yes):
    assert question_notes.asks_how_current(question) is yes


@pytest.mark.parametrize(
    "question, yes",
    [
        ("are the lights being left on", True),
        ("Which floors have lights on at night?", True),
        ("do people leave the lights on", True),
        ("turn the lights on", False),
        ("how bright are the lights on floor 2", False),
    ],
)
def test_lights_left_on_are_looked_for_in_the_readings_at_night(question, yes):
    assert question_notes.asks_if_lights_stay_on(question) is yes
    known = first_attempt.lookups_known(question, [], "")
    assert any(a.get("from_time") == "22:00" for _t, a in known) is yes


def test_the_way_to_a_place_comes_with_the_state_of_the_lift():
    known = first_attempt.lookups_known(
        "how do I get up there", [], "How do I get up to the reading room on floor 2?"
    )
    assert known[0] == ("what_is_wrong_now", {"about": "lift"})
    tool, asked = known[-1]
    assert tool == "query_records" and asked["where"] == {"toFloor": "floor 2"}


@pytest.mark.parametrize(
    "question", ["what's on its last legs", "which plant is past its best", "what needs replacing"]
)
def test_what_wears_out_is_asked_in_many_ways(question):
    ((tool, asked),) = first_attempt.lookups_known(question, [], "")
    assert tool == "what_is_due" and asked["days_ahead"] > 700


@pytest.mark.parametrize(
    "question, note",
    [
        ("chase those up for me", "get in touch"),
        ("can you email the contractor", "get in touch"),
        ("is the smell worse than upstairs", "measures a smell"),
        ("what does a call out cost", ""),
        ("who do I contact about the lift", ""),
    ],
)
def test_what_cannot_be_done_or_measured_is_said_first(question, note):
    said = question_notes.cautions(question)
    assert (note in said) if note else not re.search("get in touch|measures a smell", said)


def test_what_an_answer_was_based_on_is_read_from_its_lookups():
    before = [{"tool": "rank_places", "arguments": {"quantity": "illuminance"}, "status": "ok"}]
    for asked in ("how many sensors is that based on", "what was that worked out from?"):
        known = first_attempt.lookups_known(asked, before, "")
        assert known == [("rank_places", {"quantity": "illuminance"})]


@pytest.mark.parametrize(
    "said, want",
    [
        ("2. **HV switchroom** (due 2020\u201110\u201105).", "2. **HV switchroom** (due 2020\u201110\u201105, which has passed)."),
        ("Lone working, due on 20 September 2020.", "Lone working, due on 20 September 2020, which has passed."),
        ("Roof access is overdue (due 2020-07-27).", None),
        ("It was due 2020-07-27 and somebody did it.", None),
        ("Lamp test: due 2020-07-27, completed 2020-07-29.", None),
        ("Legionella: due 2099-02-02.", None),
    ],
)  # fmt: skip
def test_a_day_a_thing_was_due_is_marked_when_nothing_on_its_line_says_so(said, want):
    """Two reviews of the autumn were given in December as "due soon"."""
    assert sa.due_dates_gone_by(said) == (want or said)


def _ended_lately():
    rows = [
        {"id": "CON-014", "coveredScope": "Lift maintenance", "effectiveFrom": "2023-12-25",
         "effectiveTo": "2026-12-24", "recordStatus": "active"},
        {"id": "CON-003", "coveredScope": "Cleaning", "effectiveTo": "2026-11-04",
         "recordStatus": "notice"},
    ]  # fmt: skip
    of = {"matched": 3, "rows": rows}
    return [{"tool": "query_records", "result": {"ran_out_shortly_before_this_period": of}}]


def test_what_ended_days_before_is_said_when_the_answer_has_none_of_it():
    """ "None in the next three months" was said three days after the lift contract had ended."""
    line = sa.ended_just_before("None of the contracts ends before March.", _ended_lately())
    assert "- Lift maintenance (CON-014): ended 2026-12-24, still marked active" in line
    assert "- Cleaning (CON-003): ended 2026-11-04\n" in line and "and 1 more" in line
    assert sa.ended_just_before("CON\u2011014 ended on 24 December.", _ended_lately()) == ""
    assert sa.ended_just_before("Nothing ends soon.", []) == ""


def test_a_day_that_a_result_lists_by_is_a_day_it_gives():
    """The people of each day, with the day as the key, were refused twice for their dates."""
    from orchestrator.services.agent import second_attempt as sa

    step = {
        "arguments": {"kind": "arrivals", "start": "2026-12-01", "end": "2026-12-20"},
        "result": {
            "status": "ok",
            "on_each_day": {"Thu 17 Dec 2026": 3935, "Fri 18 Dec 2026": 4190},
        },
    }
    said = "On 17 Dec 2026 there were 3,935 arrivals, and on 18 December 2026 there were 4,190."
    assert not sa.bind(said, [step], "How many people come in each day?").get("unbound")
    other = "On 16 Dec 2026 there were 3,935 arrivals."
    assert sa.bind(other, [step], "How many people come in each day?").get("unbound")


def test_a_log_that_begins_inside_the_period_says_from_which_day():
    """31,980 arrivals "between 30 November and 29 December", of a log kept from the 17th."""
    from orchestrator.services.agent import toolbox as tb

    came = [("2026-12-17 09:00:00", 3935), ("2026-12-18 09:00:00", 4190)]
    got = tb._per_day(came, "2026-12-28 02:47:00", "2026-11-30 00:00:00")
    assert got["the_log_begins"].startswith("Thu 17 Dec 2026")
    assert "the_log_begins" not in tb._per_day(came, "2026-12-28 02:47:00", "2026-12-17 00:00:00")
    assert "the_log_begins" not in tb._per_day(came, "2026-12-28 02:47:00")


@pytest.mark.parametrize(
    "kind, found",
    [
        ({"kind": "answered", "established": True, "first_attempt": {"accepted": True}}, True),
        ({"kind": "answered", "established": True, "second_attempt": {"accepted": True}}, True),
        ({"kind": "not_in_model", "established": True, "first_attempt": {"accepted": True}}, False),
        ({"kind": "answered", "established": True}, False),  # a lane's own words, not checked
        (None, False),
    ],
)
def test_an_answer_with_the_figure_is_no_decline_for_what_it_adds(kind, found):
    """ "The power factor is 0.96. I have no data on others like it." was shown as unanswered."""
    from orchestrator.workflow import _orchestrator as orch

    assert orch._found_by_the_loop({"answer_kind": kind} if kind else {}) is found
