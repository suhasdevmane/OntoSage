# -*- coding: utf-8 -*-
""" "Can you report it for me", with what is wrong said some turns before (BUG-2154).

It was answered "What is wrong, and where is it?". The people of a conversation say a thing once.
"""

import asyncio
from types import SimpleNamespace

import pytest

from orchestrator.services import context_switch, report_statement
from orchestrator.services.agent import first_attempt
from orchestrator.services.referent_resolver import floor_in_short

pytestmark = pytest.mark.unit

WIFI = ("user", "the wifi keeps dropping on four")
ANSWER = ("assistant", "Eight outages are logged there since July.")
WHO = ("user", "who do I tell")
LOGGED = ("assistant", "Your **complaint** has been logged as **REP-1A2B3C**.")


@pytest.mark.parametrize(
    "latest",
    [
        "can you report it for me",
        "ok can someone come and have a look",
        "send somebody up please",
        "can you get that fixed?",
    ],
)
def test_an_order_takes_what_the_person_said_was_wrong(latest):
    said = report_statement.order_in_full(latest, [WIFI, ANSWER, WHO, ANSWER])
    assert said == "Log a fault: the wifi keeps dropping on four (floor 4)"
    assert report_statement.order_to_log(said) == "maintenance"
    assert not report_statement.orders_and_says_nothing(said)


def test_what_was_logged_is_not_logged_again():
    before = [("user", "it smells damp by the lockers"), LOGGED, ("user", "is it a leak?"), ANSWER]
    assert (
        report_statement.order_in_full("can someone come and look at it", before)
        == "What is the status of REP-1A2B3C?"
    )
    # A second trouble, said after that report, is a second report.
    more = [*before, ("user", "the lights are flickering too")]
    assert report_statement.order_in_full("log it please", more).startswith(
        "Log a fault: the lights"
    )


@pytest.mark.parametrize(
    "latest, before",
    [
        ("can you report it for me", []),
        ("can you report it for me", [("user", "is the lift broken?"), ANSWER]),
        ("can someone fix the projector in 2.01", [WIFI, ANSWER]),
        ("can someone tell me how warm it is", [WIFI, ANSWER]),
        ("who can come and have a look", [WIFI, ANSWER]),
        ("what is the temperature there", [WIFI, ANSWER]),
        ("log a fault for the broken tap", [WIFI, ANSWER]),
    ],
)
def test_other_messages_are_left_as_they_are(latest, before):
    assert report_statement.order_in_full(latest, before) is None


@pytest.mark.parametrize(
    "said, wrong",
    [
        ("the wifi keeps dropping on four", True),
        ("it's a bit damp in here", True),
        ("the tap has not been working since Monday", True),
        ("the printer is dead", True),
        ("is the printer dead", False),
        ("which rooms are too warm", False),
        ("thanks, that is all", False),
        ("I am in the lab on floor 2", False),
    ],
)
def test_a_statement_of_trouble_is_told_from_a_question(said, wrong):
    assert report_statement.says_something_is_wrong(said) is wrong


def test_no_lookup_starts_for_an_order_to_send_somebody():
    assert first_attempt._for_somebody_to_do("ok can someone come and have a look")
    assert not first_attempt._for_somebody_to_do("which rooms are free now")


def test_a_floor_said_as_people_say_it_was_named():
    """The right reading was refused: "it bound a place the user never named"."""
    assert floor_in_short("the wifi keeps dropping on four") == 4
    full = "Can you report the Wi-Fi outages on Floor\u202f4 for me?"
    told = [WIFI[1], "can you report it for me"]
    assert not context_switch.rewrite_invents_a_place(told[-1], full, told)
    other = full.replace("4", "5")
    assert context_switch.rewrite_invents_a_place(told[-1], other, told)


def test_the_rewriter_asks_no_model_for_it(monkeypatch):
    from orchestrator.agents.dialogue_agent import DialogueAgent

    turns = [WIFI, ANSWER, WHO, ANSWER, ("user", "can you report it for me")]
    state = SimpleNamespace(
        messages=[SimpleNamespace(role=r, content=c) for r, c in turns], intermediate_results={}
    )
    agent = DialogueAgent.__new__(DialogueAgent)
    said = asyncio.run(agent.rewrite_to_standalone(state))
    assert said == "Log a fault: the wifi keeps dropping on four (floor 4)"
