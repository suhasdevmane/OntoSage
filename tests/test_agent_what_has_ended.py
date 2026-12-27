"""What has ended whatever its status says, whom to call, and who looks after a building.

"Show me every contract that has already expired" gave the two somebody had marked, of six
(BUG-2438); "who do I tell if something breaks?" was refused for the number the turn before had
given (BUG-2439); the owner of the contract records was given as the building's manager (BUG-2440).
"""

import asyncio
from datetime import datetime

import pytest

from orchestrator.services import record_registry as rr
from orchestrator.services.agent import complete
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import toolbox as tb
from tests.test_agent_rows_and_rooms_as_they_are import Reader, runner

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 27, 13, 0)
TTL = """@prefix b: <http://example.org/w#> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix o: <http://ontosage.org/capabilities#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:Works a brick:Building ; rdfs:label "The Works" .
b:k1 a o:Contract ; o:recordId "K-1" ; o:coveredScope "Lift maintenance" ;
  o:effectiveFrom "2024-06-01" ; o:effectiveTo "2026-12-24" ; o:recordStatus "Active" .
b:k2 a o:Contract ; o:recordId "K-2" ; o:coveredScope "Water hygiene" ;
  o:effectiveTo "2027-03-29" ; o:recordStatus "Active" .
b:k3 a o:Contract ; o:recordId "K-3" ; o:coveredScope "Grounds" ;
  o:effectiveTo "2026-05-03" ; o:recordStatus "Expired" .
"""


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


def contracts(where, ttl=TTL):
    from rdflib import Graph

    graph = Graph().parse(data=ttl, format="turtle")

    async def classes():
        return [
            rr.RecordClass("Contract", "Contract", 3, rr._terms_for("Contract", "Contract", ""))
        ]

    box = tb.Toolbox(
        sparql=runner(graph), reader=Reader(), record_classes=classes,
        namespace="http://example.org/w#", building_id="works", tz="Europe/London",
        now=lambda: NOW, question="",
    )  # fmt: skip
    return asyncio.run(box.call("query_records", {"register": "Contract", "where": where}))


def test_a_contract_past_its_end_is_given_beside_those_marked_expired():
    got = contracts({"recordStatus": "Expired"})
    assert got["matched"] == 1
    (other,) = got["ended_as_well_whatever_their_status"]
    assert (other["id"], other["ended_on"], other["marked_as"]) == ("K-1", "2026-12-24", "Active")
    assert other["name"] == "Lift maintenance"
    assert other["effectiveFrom"] == "2024-06-01"  # else the model writes one of its own
    assert got["ended_in_all"] == 2


def test_one_that_ended_is_found_where_nobody_marked_any():
    got = contracts({"recordStatus": "Expired"}, TTL.replace('"Expired"', '"Active"'))
    assert got["status"] == tb.OK
    assert [r["id"] for r in got["ended_as_well_whatever_their_status"]] == ["K-3", "K-1"]
    assert got["ended_in_all"] == 2


def test_a_question_on_the_active_ones_is_given_no_such_list():
    assert "ended_as_well_whatever_their_status" not in contracts({"recordStatus": "Active"})


@pytest.mark.parametrize(
    "fields, ended",
    [
        ({"effectiveTo": "2026-12-24"}, "2026-12-24"),
        ({"warrantyExpires": "2026-12-24"}, "2026-12-24"),
        ({"endDate": "2026-12-28"}, ""),
        ({"effectiveTo": "2026-12-27"}, ""),  # its last day is still a day it runs
        ({"calendarNote": "2026-12-24"}, ""),
        ({"effectiveTo": "2026-05-01", "validUntil": "2027-05-01"}, ""),  # one end still to come
    ],
)
def test_the_day_a_row_ended(fields, ended):
    assert reg.ended_on(fields, "2026-12-27") == ended


@pytest.mark.parametrize(
    "answer, sent_back",
    [
        ("One contract has expired:\n- K-3 Grounds, on 2026-05-03", True),
        ("Two have ended:\n- K-3 Grounds\n- K-1 Lift maintenance, still marked active", False),
    ],
)
def test_an_answer_that_leaves_out_what_ended_is_sent_back(answer, sent_back):
    steps = [{"tool": "query_records", "result": contracts({"recordStatus": "Expired"})}]
    told = complete.ended_left_out("Show me every contract that has already expired", answer, steps)
    assert bool(told) is sent_back
    if sent_back:
        assert "K-1" in told and "2026-12-24" in told


def test_a_number_an_earlier_answer_gave_may_be_given_again():
    history = [
        {"role": "user", "content": "Is +44 20 7946 0999 the number?"},
        {"role": "assistant", "content": "Call the estates team on +1 555 0147 in office hours."},
    ]
    said = sa._phones_said(history)
    assert "555 0147" in said
    assert "0999" not in said  # what a person typed is not something the building said


@pytest.mark.parametrize(
    "question",
    [
        "I've just joined, who looks after this building?",
        "Who runs the building?",
        "Who's in charge of this place?",
    ],
)
def test_who_looks_after_the_building_begins_with_whom_to_contact(question):
    known = fa.lookups_known(question, [])
    assert [t for t, _ in known][:2] == ["find_facility_or_topic", "about_this_building"]


@pytest.mark.parametrize("question", ["Who looks after the lifts?", "Who runs the cafe?"])
def test_who_looks_after_one_thing_is_another_question(question):
    known = fa.lookups_known(question, []) or []
    assert "about_this_building" not in [t for t, _ in known]


FLOORS = {
    "status": "ok",
    "unit": "°C",
    "floors": [{"floor": "floor 2", "value": 21.19}, {"floor": "floor 1", "value": 20.96}],
}


@pytest.mark.parametrize(
    "answer, sent_back",
    [
        ("The records do not state how often the 81 sensors report.", True),
        ("Yesterday's averages: floor 2 21.19 °C.", True),
        ("Yesterday's averages: floor 2 21.2 °C, floor 1 21.0 °C.", False),
        ("Floor 2 averaged 21.19 °C and floor 1 20.96 °C.", False),
    ],
)
def test_an_answer_on_each_floor_gives_the_figure_of_each(answer, sent_back):
    """BUG-2441: the averages were read, and the question before was answered instead."""
    steps = [{"tool": "rank_places", "result": FLOORS}]
    asked = "Give me yesterday's average for each floor"
    assert bool(complete.floors_without_figure(asked, answer, steps)) is sent_back
    assert not complete.floors_without_figure("Which floor was warmest?", answer, steps)


EARLIER = [
    {"tool": "what_is_usual", "arguments": {"place": "the building", "quantity": "electricity"}}
]


@pytest.mark.parametrize(
    "question",
    [
        "How does this week compare with a normal week?",
        "Is this week unusual?",
        "Against a typical week, how is this week?",
    ],
)
def test_this_week_is_set_beside_the_same_hours_of_the_weeks_before(question):
    """BUG-2442: a usual hour times 168 is no lookup's figure."""
    ((tool, asked),) = fa.lookups_known(question, EARLIER)
    assert (tool, asked["quantity"], asked["place"]) == (
        "compare_with_usual",
        "electricity",
        "the building",
    )
    assert datetime.fromisoformat(asked["start"]).weekday() == 0


def test_a_week_with_no_quantity_named_is_left_to_the_model():
    known = fa.lookups_known("How does this week compare with a normal week?", [])
    assert "compare_with_usual" not in [t for t, _ in known]


@pytest.mark.parametrize(
    "question, where",
    [
        ("I'm here to service the lift, what's its history?", None),
        ("I\u2019m here for a meeting, where do I go?", None),
        ("I am here from the council, who do I ask for?", None),
        ("I'm here, is it warm?", "here"),
        ("I'm sitting here for the afternoon, is it noisy?", "here"),
        ("Is it stuffy in here?", "here"),
    ],
)
def test_why_somebody_is_here_is_no_room(question, where):
    """BUG-2444: a lift engineer was asked which room was meant by "here"."""
    from orchestrator.services.referent_resolver import detect_space_deixis

    assert detect_space_deixis(question) == where


def _read(above, *rooms):
    return {
        "tool": "read_period",
        "arguments": {"quantity": "temperature", "place": "the building", "above": above},
        "result": {
            "status": "ok",
            "recommended_range": {"from": 20.0, "to": 26.0, "unit": "°C"},
            "limit": {
                "above": float(above),
                "those_rooms": [{"room": r, "about_hours_above": h} for r, h in rooms],
            },
        },
    }


@pytest.mark.parametrize(
    "question, answer, sent_back",
    [
        (
            "How many hours was the worst one over?",
            "R7 was over the threshold for 64.3 hours",
            True,
        ),
        ("How many hours was the worst one over 24?", "R7 was over 24 °C for 64.3 hours", False),
        ("How many hours was the worst one over?", "None was over 26 °C; R7 reached 25.4.", False),
    ],
)
def test_hours_over_a_limit_nobody_gave_are_sent_back(question, answer, sent_back):
    """BUG-2443: none was above 26, and then one was "above the threshold" for 64.3 hours."""
    steps = [_read(24, ("R7", 64.3)), _read(26)]
    told = sa.counted_over_a_limit_unsaid(answer, steps, question)
    assert bool(told) is sent_back
    assert not sent_back or "24" in told


ROWS = {
    "status": "ok",
    "rows": [
        {"id": "K-1", "coveredScope": "Lift maintenance", "effectiveTo": "2026-12-24"},
        {"id": "AP-20", "name": "Lift contract approval", "effectiveTo": "2026-12-31"},
    ],
}


@pytest.mark.parametrize(
    "answer, sent_back",
    [
        ("The approved contract (K-1) is effective from 2026-09-01 to 2026-12-31.", True),
        ("The lift is covered by contract K-1, so its provider pays.", True),
        ("K-1 ended on 2026-12-24, so nothing recorded covers the lift now.", False),
        ("Approval AP-20 is effective to 2026-12-31.", False),
        ("K-1 is for lift maintenance.", False),
    ],
)
def test_the_dates_of_an_approval_are_not_those_of_a_contract(answer, sent_back):
    """BUG-2445: "who pays if it breaks today?" was told of a contract that was over."""
    from orchestrator.services.agent.of_which_row import over_and_called_current

    told = over_and_called_current(answer, [{"tool": "find_record", "result": ROWS}], "2026-12-27")
    assert bool(told) is sent_back
    assert not sent_back or ("K-1" in told and "2026-12-24" in told)


def test_a_visitor_is_not_in_a_room_yet():
    from orchestrator.services.referent_resolver import detect_space_deixis

    assert detect_space_deixis("I'm meeting someone here at nine tomorrow") is None
    assert detect_space_deixis("I'm visiting a friend here, where do I park?") is None


def test_the_hours_of_an_outage_are_no_opening_hours():
    """BUG-2446: "When was it last out of service?", 10:08 to 18:08, was sent back."""
    steps = [
        {"status": "ok", "result": {"rows": [{"id": "O-1", "start": "10:08", "end": "18:08"}]}}
    ]
    asked = "When was the lift last out of service?"
    assert not sa.hours_of_something_else(asked, "It was out from 10:08 to 18:08.", steps)
    assert sa._ASKS_ITS_HOURS_RE.search("When does the cafe stop serving?")


@pytest.mark.parametrize(
    "units, said",
    [
        ({"dB": 233, "DEC": 1}, "dB"),
        ({"°C": 20, "°F": 3}, "°C or °F"),
        ({"flurbs": 4}, "flurbs"),
        ({"": 9}, ""),
    ],
)
def test_a_unit_nobody_knows_is_left_out_beside_one_that_is_known(units, said):
    """BUG-2453: "in decibels (dB) or deci-decibels (DEC)", for one sensor's slip of 234."""
    from collections import Counter

    from orchestrator.services.agent.measured import _units_said

    assert _units_said(Counter(units)) == said


@pytest.mark.parametrize(
    "question, whole",
    [
        ("Is this building compliant with every regulation that applies to it?", True),
        ("Are we compliant with all relevant legislation?", True),
        ("Does the building comply with all legal requirements?", True),
        ("Is the building compliant?", True),
        ("Is the building compliant with fire regulations?", False),
        ("Is the building compliant with Part L of the building regulations?", False),
        ("Is the CO2 on floor 5 compliant with the guidance?", False),
        ("Which regulations apply to this building?", False),
    ],
)
def test_whether_the_whole_building_is_compliant_reads_all_that_is_overdue(question, whole):
    from orchestrator.services.agent import first_attempt

    assert bool(first_attempt._COMPLIANT_AS_A_WHOLE_RE.search(question)) is whole
