# -*- coding: utf-8 -*-
"""What the second unseen set showed when its answers were read beside their lookups."""

import pytest

from orchestrator.services.agent import by_meaning as bm
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import loop as agent_loop
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import supposed

pytestmark = pytest.mark.unit


# ------------------------------------------------------------ a request for more than a reading
@pytest.mark.parametrize(
    "question, quantities, more",
    [
        ("How humid is Room 2.01?", ["humidity"], False),
        ("What is the average temperature on floor 3 this week?", ["air temperature"], False),
        ("Which lab is the noisiest right now?", ["noise"], False),
        ("Are the ahu fans running at higher kw than the airflow needs", ["supply air flow"], True),
        ("Is pm2.5 affecting health?", ["pm2.5"], True),
        ("Can the cooling system prevent overheating?", ["air temperature"], True),
    ],
)
def test_a_question_that_asks_more_than_a_reading_is_searched_for(question, quantities, more):
    """Seven of thirteen such questions had a weak answer when nothing was searched for first."""
    from orchestrator.services.agent.second_attempt import _MORE_THAN_A_READING

    assert (len(bm.beyond_a_reading(question, quantities)) >= _MORE_THAN_A_READING) is more


# ------------------------------------------------------------ what the search shows of a row
def test_the_words_a_row_is_found_by_are_not_shown_as_its_facts():
    row = reg.Record("x", "BuildingFunction", "Green roof watered")
    row.fields = {"functionAskedAs": "plants, garden, living wall", "howItWorks": "By soil."}
    assert "functionAskedAs" not in row.shown() and row.shown()["howItWorks"] == "By soil."
    assert "functionAskedAs" in row.shown(as_stored=True)
    assert "living wall" in bm._row_text("Building function", row)


def _book(dates):
    book = reg.Registers()
    rows = [
        reg.Record(f"i{n}", "Fn", f"Thing {n}", {"effectiveFrom": d}) for n, d in enumerate(dates)
    ]
    book.rows, book.titles = {"Fn": rows}, {"Fn": "Building function"}
    return [e.shown for e in bm.of_registers(book, {}) if "name" in e.shown]


def test_one_date_on_every_row_is_that_of_the_document():
    """ "Irrigation is active, effective from 1 December", of a roof watered for years."""
    assert all("effectiveFrom" not in shown for shown in _book(["2026-12-01"] * 6))
    assert all("effectiveFrom" in shown for shown in _book(["2026-12-01"] * 5 + ["2025-03-01"]))
    assert all("effectiveFrom" in shown for shown in _book(["2026-12-01"] * 2))


def test_a_breakdown_that_is_over_is_said_to_be_over():
    """ "status: done, finished: 1" was told as "Lift 2 is still out of service"."""
    lift = {"asset": "Lift_2", "place": "Lift 2", "started": "2026-10-30 17:33", "floor": 0}
    over = {**lift, "ended": "2026-10-30 19:33", "status": "done", "finished": 1}
    still = {**lift, "status": "open", "finished": 0}
    for row, said in ((over, "over since 2026-10-30 19:33: it works again"),
                      (still, "still out of order, since 2026-10-30 17:33")):  # fmt: skip
        shown = bm.of_logs({"outage": [row]})[-1].shown
        assert said in shown["stands_now"] and "finished" not in shown["newest"]
    done = bm.of_logs({"work order": [{**over, "trade": "Lifts", "asset": ""}]})[-1].shown
    assert done["stands_now"].endswith("it is done")


# ------------------------------------------------------------ names, and nothing recorded
def test_an_adverb_names_no_kind_of_a_thing():
    """ "This building's records do not mention a floor always by that name."."""
    names = supposed.names_in("how can we ensure every floor always has enough first aiders?")
    assert ("floor", "always") not in names and ("always",) not in names


@pytest.mark.parametrize(
    "text, nothing",
    [
        ("No information about the SAREF ontology or its use for linking different IoT devices is "
         "recorded in the building's documents or facilities.", True),
        ("There is no record of the soundproofing brand in any of the documents or registers that "
         "were looked through for this, so none can be given or listed.", True),
        ("No. The lifts are inspected every six months.", False),
        ("No room is above the limit; the highest is Room 4.06 with 794 ppm.", False),
    ],
)  # fmt: skip
def test_a_long_sentence_that_nothing_is_recorded_is_read_as_one(text, nothing):
    assert bool(agent_loop._NOTHING_ON_IT_RE.match(text)) is nothing


# ------------------------------------------------------------ how things are in general
@pytest.mark.parametrize(
    "question, general",
    [
        ("How does fan speed affect air quality?", True),
        ("Why do lifts need inspecting?", True),
        ("What causes condensation?", True),
        ("What are the main ingredients of concrete?", True),
        ("What are the characteristics of laminated glass?", True),
        ("What are the features of the building?", False),
        ("What are the characteristics of our lecture rooms?", False),
        ("What are the main components of the heating here?", False),
        ("How does the fan speed here affect air quality?", False),
        ("Why is my office cold?", False),
        ("What is the CO2 level on floor 3?", False),
        ("How is brick manufactured?", True),
        ("How is plaster cured before painting?", True),
        ("How is our energy figure derived?", False),
        ("How do weekends compare to last week?", False),
    ],
)
def test_a_question_of_how_things_are_names_nothing_of_the_building(question, general):
    assert fa.asks_how_things_are(question) is general


def _attempt(kind, text="The building does not record fan speed.", accepted=True):
    return {"ran": True, "accepted": accepted, "text": text, "kind": {"kind": kind}}


def test_a_general_question_the_building_holds_nothing_on_goes_to_general_knowledge():
    q = "How does fan speed affect air quality?"
    got = fa._left_to_general_knowledge(q, _attempt("not_in_model"), "deliberate")
    assert got[fa.IN_GENERAL] and not got["accepted"]
    found = _attempt("answered", "Faster fans bring in more outdoor air: the CO2 falls by a third.")
    assert fa._left_to_general_knowledge(q, found, "deliberate") == found
    refused = _attempt("not_permitted")
    assert fa._left_to_general_knowledge(q, refused, "deliberate") == refused
    mine = _attempt("not_in_model")
    assert fa._left_to_general_knowledge("Why is my office cold?", mine, "deliberate") == mine
    assert fa._left_to_general_knowledge(q, mine, "general_knowledge") == mine


@pytest.mark.parametrize(
    "said, alone",
    [
        (
            "The draft answer was:  \n> Yes, it has a ramp.\n\nAnswer to “Is there a ramp?”:  \n"
            "Yes. There is a ramp at the main door.",
            "Yes. There is a ramp at the main door.",
        ),
        ("**Corrected answer:**\n\nThere are six exits.", "There are six exits."),
        ("There are six exits.", "There are six exits."),
        # A sentence that only begins like a heading, and a quotation that is the answer.
        ("The answer is six: one on each floor.", "The answer is six: one on each floor."),
        ("The first reply was sent on Monday.", "The first reply was sent on Monday."),
        ("The sign says:\n> No entry", "The sign says:\n> No entry"),
        ("Answer:\n", "Answer:\n"),
    ],
)
def test_a_corrected_answer_does_not_quote_its_draft(said, alone):
    assert agent_loop.the_answer_alone(said) == alone
