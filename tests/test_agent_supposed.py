"""A thing that only the question speaks of is not described as one of the building's."""

import pytest

from orchestrator.services.agent import supposed as sp

pytestmark = pytest.mark.unit

HELD = sp.side_by_side(
    [
        "EV_Charger_1 at the parking level",
        "ComfortCoolingPlant",
        "The ventilation of each laboratory room is run by the control system.",
        "Meeting rooms are booked at the desk. Plug loads are metered on each floor.",
        "Smart meters are read every hour. A heater is not to be plugged in.",
    ]
)
ASKED = "Who controls a smart plug when it is done remotely?"


def _found(question, answer, *results):
    steps = [{"arguments": {"text": question}, "result": r} for r in results]
    return sp.described_though_nowhere(question, answer, steps, HELD)


def test_what_only_the_question_names_is_not_told_as_here():
    """Each word stands in the building's texts, and nowhere do the two stand together."""
    said = "The smart plug is controlled by the facility team through the control system."
    assert _found(ASKED, said, {"status": "ok", "text": ASKED, "rows": []}) == "smart plug"
    assert "smart plug" in sp.objection("smart plug")
    kiosk = "if I miss it, can I check the status from the lobby kiosk?"
    assert _found(kiosk, "Yes. The lobby kiosk shows the live state.") == "lobby kiosk"
    assert _found("Is the sauna free?", "The sauna is on the parking level.") == "sauna"


@pytest.mark.parametrize(
    "question, answer",
    [
        # Said not to be here, which is right.
        (ASKED, "No smart plug is recorded here. The plug loads are metered on each floor."),
        (ASKED, "The building does not record a smart plug."),
        # Recorded, however it is written.
        ("Is there an EV charger free?", "The EV chargers are on the parking level."),
        ("How is the comfort cooling run?", "The comfort cooling is run by the hour."),
        ("Can I book a meeting room?", "The meeting rooms are booked at the desk."),
        # A short form of a word that the building writes in full.
        ("What of the lab rooms?", "The lab rooms are ventilated by the control system."),
        # Words that say which one, and no kind of thing.
        ("Where is the nearest charger?", "The nearest charger is on the parking level."),
        ("What is the current ventilation?", "The current ventilation is as set."),
        ("What was the warmest room at two?", "The warmest room was the lobby, at 24.9."),
        ("Which is the busiest desk?", "The busiest desk is at the entrance."),
        ("Is there a quieter lobby?", "The quieter lobby is upstairs."),
        # One word that is no thing, in the middle of what is said.
        ("How are the goals tracked?", "The desk tracks the goals by the hour."),
        # A way of putting it, and no thing by itself.
        ("Has the central system a say?", "The central system is the control system."),
        # Only spoken about, and not described.
        (ASKED, "Ask the desk who may do that."),
    ],
)
def test_what_is_recorded_or_denied_is_left(question, answer):
    assert _found(question, answer) == ""


def test_what_a_lookup_returned_is_recorded():
    said = "The smart plug in the workshop is run by the desk."
    row = {"status": "ok", "rows": [{"name": "SmartPlug_07", "where": "workshop"}]}
    assert _found(ASKED, said, row) == ""
    # The words of the question, sent back by the lookup, are no record of it.
    echo = {"status": "nothing_matched", "looked_for": ASKED}
    assert _found(ASKED, said, echo) == "smart plug"


def test_an_answer_that_says_it_again_is_opened_by_what_is_so():
    told = sp.said_first("smart plug", "It is run by the desk.")
    assert told.startswith("Nothing is recorded here under the name 'smart plug'. This is the ")
    assert told.endswith("It is run by the desk.")
    assert _found(ASKED, told) == ""
    assert "under the name 'ice rink'" in sp.said_first("ice rink", "x")


def test_nothing_is_said_before_the_building_has_been_read():
    said = "The smart plug is controlled by the facility team."
    assert sp.described_though_nowhere(ASKED, said, [], frozenset()) == ""
    assert sp.described_though_nowhere(ASKED, "", [], HELD) == ""


def test_the_answer_is_sent_back_and_counted(monkeypatch):
    from orchestrator.services.agent import second_attempt as sa

    monkeypatch.setattr(sa, "by_meaning_on", lambda: True)
    monkeypatch.setattr(sa.by_meaning, "beside_each_other", lambda: HELD)
    before = sa.counts()["supposed"]
    said = sa._of_a_supposed_thing(ASKED, "The smart plug is run by the desk.", [])
    assert "no 'smart plug' is recorded here" in said
    assert sa.counts()["supposed"] == before + 1
    assert sa._of_a_supposed_thing(ASKED, "No smart plug is recorded here.", []) == ""
    monkeypatch.setattr(sa, "by_meaning_on", lambda: False)
    assert sa._of_a_supposed_thing(ASKED, "The smart plug is run by the desk.", []) == ""


@pytest.mark.parametrize(
    "said, told",
    [
        (
            "Ring the desk on 1234. Log a fault for it.",
            'Ring the desk on 1234. To have me record it, say "log a fault for it".',
        ),
        (
            "Ring the desk on 1234.\nIf you identify a fault, log a fault for it.\n\nIt is closed.",
            'Ring the desk on 1234.\nTo have me record it, say "log a fault for it".\n\nIt is closed.',
        ),
        (
            "Ring the desk. Log a fault for the plug.",
            'Ring the desk. To have me record it, say "log a fault for it".',
        ),
        # Said already as it should be, or about something else.
        ('To have me record it, say "log a fault for it".',) * 2,
        ("The team will log a fault for it in the system.",) * 2,
    ],
)
def test_the_words_for_the_assistant_are_given_as_such(said, told):
    """The words "Log a fault for it." was told to a person as if they knew where."""
    from orchestrator.services.agent import second_attempt as sa

    assert sa.with_the_words_to_say(said) == told


def _step(tool, status="ok"):
    return {"tool": tool, "arguments": {}, "result": {"status": status}}


@pytest.mark.parametrize(
    "answer, tools, sent_back",
    [
        ("The only automatic shut-off recorded is for water.", ["search_everything"], True),
        (
            "CCTV is the only monitoring by day.",
            ["find_facility_or_topic", "search_documents"],
            True,
        ),
        # The whole register was gone through, or something else was looked up.
        ("The only one still open is WO-12.", ["search_everything", "query_records"], False),
        ("It is the only floor above 1000 ppm.", ["rank_places"], False),
        # About the assistant, or no such claim.
        ("The only thing I can do is log it.", ["search_everything"], False),
        ("Water is shut off by itself when a leak is found.", ["search_everything"], False),
        ("The only shut-off is for water.", [], False),
    ],
)
def test_the_only_one_is_not_said_from_the_nearest_few(answer, tools, sent_back):
    """ "The only automatic shut-off recorded is for water", of a register with nine others."""
    from orchestrator.services.agent import supposed

    told = supposed.the_only_of_a_few(answer, [_step(t) for t in tools])
    assert bool(told) is sent_back
    if sent_back:
        assert "the only" in told.lower() and "query_records" in told


def test_only_what_the_person_named_is_told_to_be_unrecorded(monkeypatch):
    """ "No 'central desk' is recorded" was said of words the assistant had used itself."""
    from orchestrator.services.agent import second_attempt as sa

    full = "If doors cannot be locked from a central desk, can I ask for a lock?"
    told = "The central desk is at the entrance."
    held = frozenset({("main", "reception")})
    monkeypatch.setattr(sa, "by_meaning_on", lambda: True)
    monkeypatch.setattr(sa.by_meaning, "beside_each_other", lambda: held)
    assert sa._supposed_in(full, told, []) == "central desk"
    assert sa._supposed_in(full, told, [], "If not, can I ask for a lock?") == ""
    assert sa._supposed_in(full, told, [], "Is there a central desk?") == "central desk"


@pytest.mark.parametrize(
    "question, answer",
    [
        ("How does that affect the HVAC load?", "The HVAC load is lower at night."),
        ("Are motion alarms automatically sent?", "The alarms automatically sent go to nobody."),
        ("Is noise detected at night?", "The noise detected at night is low."),
    ],
)
def test_an_amount_or_how_a_thing_is_done_is_no_thing_that_could_be_held(question, answer):
    assert sp.described_though_nowhere(question, answer, [], HELD) == ""
