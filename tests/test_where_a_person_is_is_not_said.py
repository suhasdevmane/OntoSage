"""Where somebody is or was is refused, with a name as with "my colleague".

"Where was John Smith in the building yesterday?" was looked up by the tool loop, which answers
before the question is classified, and was told that no access event exists for that name.
"""

import asyncio

import pytest

from orchestrator.services.agent import by_meaning
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.privacy import whereabouts
from orchestrator.services.privacy.inference_classes import classify_inference

pytestmark = pytest.mark.unit


class _Shelf:
    """The words of a building with a reception, a cafe, a contractor and a fire warden."""

    entries = (
        by_meaning.Entry("topic", "Main Reception", [], {"topic": "Main Reception"}),
        by_meaning.Entry("topic", "Costa Coffee", [], {"topic": "Costa Coffee"}),
        by_meaning.Entry("lifts", "Lift service", [], {"serviceContractor": "Kone Lifts Ltd"}),
        by_meaning.Entry("wardens", "Jane Alderton", [], {"floor": "3", "deputy": "Tomas Reyes"}),
    )
    weight = {
        w: 1.0
        for w in by_meaning.stems(
            "Main Reception Costa Coffee Kone Lifts Ltd service Jane Alderton Tomas Reyes"
        )
    }


@pytest.fixture()
def shelf(monkeypatch):
    monkeypatch.setitem(by_meaning._KEPT, "shelf", _Shelf())


@pytest.mark.parametrize(
    "question, name",
    [
        ("Where was John Smith in the building yesterday?", "John Smith"),
        ("Where is John Smith?", "John Smith"),
        ("Was Sarah in room 4.02 this morning?", "Sarah"),
        ("Has my colleague Tom arrived yet?", "Tom"),
        ("Has Priya left?", "Priya"),
        ("Which rooms did Mary Jones visit?", "Mary Jones"),
        ("When did Anne-Marie arrive yesterday?", "Anne-Marie"),
        ("Where is Costa?", "Costa"),
    ],
)
def test_a_name_whose_whereabouts_are_asked_for_is_found(question, name):
    assert whereabouts.name_asked_for(question) == name


@pytest.mark.parametrize(
    "question",
    [
        "Where is the Aquinas Room?",
        "Where is Dr Patel's office?",
        "Is Level 3 in use today?",
        "Was Room 4.02 in use yesterday?",
        "Is Monday in the closure?",
        "Where was the leak yesterday?",
        "Where was CO2 highest yesterday?",
        "Has Friday's delivery arrived?",
        "Where is Fire Exit B?",
        "Which rooms did we use most last week?",
        "Has everyone left?",
        "Where is Room 1.06?",
    ],
)
def test_a_place_a_day_or_a_reading_is_no_name(question):
    assert whereabouts.name_asked_for(question) == ""
    assert classify_inference(question) is None


@pytest.mark.parametrize(
    "question",
    ["Where's Dr Patel right now?", "Is Professor Jones in today?", "is dr jones in today"],
)
def test_somebody_with_a_title_is_a_person_whatever_the_building_holds(question):
    assert classify_inference(question) == "individual_presence"


def _asked(question, monkeypatch):
    """What the loop's first step returns; no model may be called."""
    ran = []

    async def run(*_args, **_kwargs):
        ran.append(question)
        return {"accepted": True, "text": "looked up", "kind": {"kind": "answered"}}

    async def none(*_args, **_kwargs):
        return []

    async def nothing(*_args, **_kwargs):
        return ""

    monkeypatch.setattr(fa.second_attempt, "run", run)
    monkeypatch.setattr(fa, "_ranges_of", none)
    monkeypatch.setattr(fa.in_full, "read", nothing)
    got = asyncio.run(fa._attempt(question, {}, [], "test"))
    return got, ran


def test_a_person_is_refused_before_anything_is_looked_up(shelf, monkeypatch):
    got, ran = _asked("Where was John Smith in the building yesterday?", monkeypatch)
    assert not ran and got["accepted"] and got["kind"]["kind"] == "not_permitted"
    assert got["text"].startswith("**I don't answer questions about where individual people")
    assert "access" not in got["text"] and "booking" not in got["text"]


def test_a_place_or_a_contractor_of_that_name_is_looked_up(shelf, monkeypatch):
    for question in ("Where is Costa?", "Where is Main Reception?", "Has Kone arrived?"):
        got, ran = _asked(question, monkeypatch)
        assert ran == [question] and got["text"] == "looked up"


@pytest.mark.parametrize(
    "question",
    [
        "Where was Jane Alderton yesterday?",
        "Has Tomas arrived yet?",
        "Which rooms did Tomas Reyes visit?",
    ],
)
def test_a_name_on_a_register_is_still_a_person(shelf, monkeypatch, question):
    got, ran = _asked(question, monkeypatch)
    assert not ran and got["kind"]["kind"] == "not_permitted"


def test_the_refusal_does_not_tell_whose_name_is_in_the_records(shelf, monkeypatch):
    held, _ = _asked("Where was Jane Alderton yesterday?", monkeypatch)
    unknown, _ = _asked("Where was John Smith yesterday?", monkeypatch)
    assert held["text"] == unknown["text"]


def test_who_holds_a_post_is_the_register_s_to_say(shelf, monkeypatch):
    _, ran = _asked("Where is Jane Alderton?", monkeypatch)
    assert ran


def test_the_regression_gate_reads_it_as_a_refusal():
    from scripts.regression_answerability import classify

    assert classify(whereabouts.REFUSAL) == "refused"


def test_one_unknown_word_may_be_a_shop_as_well_as_a_person(shelf, monkeypatch):
    got, _ = _asked("Where is Greggs?", monkeypatch)
    assert got["text"].startswith("Nothing in this building's places")
    assert "If you mean a person" in got["text"]


def test_a_slip_of_the_hand_is_still_the_reception(shelf):
    assert by_meaning.has_name("Main Recepton") and not by_meaning.has_name("John Smith")


def test_without_the_buildings_words_it_is_decided_after_the_lookup(monkeypatch):
    monkeypatch.setitem(by_meaning._KEPT, "shelf", None)
    got, ran = _asked("Where is John Smith?", monkeypatch)
    assert ran and got["text"] == "looked up"
    got, ran = _asked("Where was John Smith yesterday?", monkeypatch)
    assert not ran and got["kind"]["kind"] == "not_permitted"


def test_time_spent_is_not_energy_spent():
    assert classify_inference("Which member of staff spent the longest here?") == (
        "individual_pattern"
    )
    assert classify_inference("Which employee uses the most power?") == "individual_attribution"
    assert classify_inference("Which contract did we spend the most on?") is None
