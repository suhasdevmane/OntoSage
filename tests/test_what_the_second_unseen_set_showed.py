"""Faults of 80 questions nobody had seen before, each by its cause and not by its words.

Round of 28 December 2026. The questions themselves are not repeated here: what is tested is the
class each one belongs to.
"""

import asyncio

import pytest

from orchestrator.services.agent import first_attempt, loop
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import supposed
from orchestrator.services.report_statement import asks_for_somebody, whom_to_send_for
from orchestrator.services.scope_policy import KIND_TRANSACTION, out_of_scope_kind
from tests.test_agent_loop import Model, Tools, call

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "said",
    ["Could you ring a plumber?", "I need an electrician", "please send for the engineer",
     "Can you get maintenance down here", "send a technician"],
)  # fmt: skip
def test_somebody_to_repair_is_asked_for_and_what_is_wrong_is_not_said(said):
    assert asks_for_somebody(said)


@pytest.mark.parametrize(
    "said",
    ["Who is the electrician here?", "I need maintenance records", "maintenance", "engineer",
     "Call the plumber about the leak in 1.07", "Is the lift engineer in today?"],
)  # fmt: skip
def test_other_words_about_repairers_are_not_such_a_request(said):
    assert not asks_for_somebody(said)


def test_the_reply_asks_what_is_wrong_and_promises_no_call():
    said = whom_to_send_for()
    assert said.startswith("I can't telephone anyone") and "What is wrong, and where is it?" in said


@pytest.mark.parametrize(
    "said, booked",
    [
        ("Could you make the meeting room warmer?", False),
        ("Can you make my office less noisy?", False),
        ("Can you make a reservation for a table?", True),
        ("Can you book a room for noon?", True),
        ("could you please make an appointment with the manager", True),
    ],
)
def test_making_a_room_warmer_is_not_a_booking(said, booked):
    assert (out_of_scope_kind(said) == KIND_TRANSACTION) is booked


@pytest.mark.parametrize(
    "said, nothing",
    [
        ("And what if it was like that?", True),
        ("Can you explain that?", True),
        ("Is it open?", False),
        ("Why is it so cold in here?", False),
        ("Is that lift working?", False),
        ("How many printers are there?", False),
    ],
)
def test_a_question_that_points_at_nothing(said, nothing):
    assert first_attempt.points_at_nothing(said) is nothing


def test_at_all_hours_is_no_figure():
    """ "24/7" of a directory was sent back twice for a 7 that no lookup gave."""
    steps = [{"tool": "x", "status": "ok", "arguments": {}, "result": {"phone": "Desk (24/7)"}}]
    said = "The desk is staffed 24/7."
    assert not sa.bind(said, steps, "Who is at the desk?")["unbound"]
    none = [{"tool": "x", "status": "ok", "arguments": {}, "result": {"phone": "Desk"}}]
    assert sa.bind(said, none, "Who is at the desk?")["unbound"]


def test_a_procedure_is_not_a_thing_with_a_name():
    held = frozenset({("lift", "engineer"), ("call", "security")})
    answer = "The rescue procedure is to call Security."
    assert not supposed.described_though_nowhere("What is the rescue procedure?", answer, [], held)


def test_a_turn_that_thought_too_long_once_thinks_less_from_then_on():
    asked = []

    class Thinks(Model):
        async def __call__(self, messages, tools, force_answer=False, **how):
            asked.append(how.get("think_less", False))
            return await super().__call__(messages, tools, force_answer, **how)

    model = Thinks(
        {"tool_calls": [call("find_record", {"name": "Pump 2"})], "cut_short": True},
        {"content": "Pump 2 is recorded."},
    )
    tools = Tools(find_record={"status": "ok", "rows": [{"name": "Pump 2"}]})
    out = asyncio.run(loop.answer("Is there a pump 2?", tools, model, "2026-08-11 10:05"))
    assert out["outcome"] == loop.ANSWERED and asked == [False, True]


def test_what_the_building_lacks_stands_after_general_knowledge():
    bus = {first_attempt.RESULT_KEY: {"found_nothing":
           "No information panels are recorded here. Signs are in two languages. More follows."}}  # fmt: skip
    said = first_attempt.what_is_not_here("What do the information panels look like?", bus)
    assert said.startswith("**In this building:** No information panels") and "More" not in said
    assert not first_attempt.what_is_not_here("What is an information panel?", bus)
    assert not first_attempt.what_is_not_here("What is the difference between a and b?", bus)
    assert not first_attempt.what_is_not_here("What do the panels look like?", {})


class Refused:
    """An attempt made beside a refusal, with what the loop wrote."""

    def __init__(self, text, kind="answered", accepted=True):
        self.attempt = {"accepted": accepted, "text": text, "kind": {"kind": kind}}

    async def __call__(self, *args, **how):
        assert how["refused"] is True
        return self.attempt


@pytest.mark.parametrize(
    "attempt, kept",
    [
        (Refused("They go off by themselves after ten minutes."), True),
        (Refused("I have turned them off."), False),
        (Refused("I'll let the team know, and I will report it."), False),
        (Refused("Nothing is recorded.", kind="not_in_model"), False),
        (Refused("They go off.", accepted=False), False),
    ],
)
def test_what_follows_a_refused_change_never_says_it_was_done(monkeypatch, attempt, kept):
    monkeypatch.setattr(first_attempt, "enabled", lambda: True)
    monkeypatch.setattr(first_attempt, "_attempt", attempt)
    said = asyncio.run(first_attempt.beside_a_refusal("turn the lights off", {}, []))
    assert bool(said) is kept


@pytest.mark.parametrize(
    "role, said, begun",
    [
        ("occupant", "Can you adjust the lighting?", 1),
        ("occupant", "Can you make my office cooler?", 1),
        ("occupant", "Sure, can you also lower the temperature in the hallway?", 1),
        ("occupant", "Please raise the temperature in Room 7.31 to 23 degrees", 1),
        ("occupant", "Turn the heating up in here", 1),
        ("occupant", "How can we lower the temperature in summer?", 0),
        ("occupant", "Can you reduce heating costs?", 0),
        ("occupant", "Is it cooler in the hall?", 0),
        ("facility_manager", "Can you adjust the lighting?", 0),
        ("occupant", "Who adjusts the lighting?", 0),
    ],
)
def test_the_lookup_beside_a_refusal_begins_with_the_reading(monkeypatch, role, said, begun):
    """It is asked once, beside the classification, and an unread one is stopped."""
    asked = []

    async def attempt(question, *args, **how):
        asked.append((question, how.get("refused", False)))
        return {"accepted": True, "text": "They dim by themselves.", "kind": {"kind": "answered"}}

    class Turn:
        conversation_id, persona = "c-beside", ""
        intermediate_results = {"user_role": role}
        messages = [type("M", (), {"role": "user", "content": said})()]

    async def turn():
        first_attempt.start_early(Turn())
        held = "c-beside" in first_attempt._BESIDE
        text = await first_attempt.beside_a_refusal(
            said, {}, Turn.messages, conversation_id="c-beside"
        )
        first_attempt.drop_early("c-beside")
        return held, text

    monkeypatch.setattr(first_attempt, "enabled", lambda: True)
    monkeypatch.setattr(first_attempt, "_attempt", attempt)
    monkeypatch.setattr("shared.config.settings.AGENT_FIRST_EARLY", True, raising=False)
    held, text = asyncio.run(turn())
    assert (int(held), text) == (begun, "They dim by themselves.")
    assert [a for a in asked if a[1]] == [(said, True)]
    assert not first_attempt._BESIDE


def test_nothing_follows_a_refusal_with_the_loop_off(monkeypatch):
    monkeypatch.setattr(first_attempt, "enabled", lambda: False)
    assert asyncio.run(first_attempt.beside_a_refusal("turn the lights off", {}, [])) == ""


# ---------------------------------------------------------------- what a camera holds
@pytest.mark.parametrize(
    "question",
    [
        "How long is CCTV footage kept?",
        "Does the CCTV recognise faces?",
        "Do they link the footage to the same person?",
        "What about the security cameras - do they link the footage to the same person?",
        "How is camera footage stored?",
        "Who can see the CCTV footage?",
        "Is there CCTV in the lifts?",
        "Can security view the CCTV live?",
        "Which cameras are offline?",
        "The CCTV on floor 3 is broken",
        "The camera at the entrance is not working",
        "There is a broken camera in the lobby",
        "What can the cameras see?",
        "Am I recorded on camera in the lobby?",
        "How do I request CCTV footage?",
        "show me the CCTV cameras on floor 2",
    ],
)
def test_how_the_cameras_are_used_is_not_a_question_about_a_person(question):
    from orchestrator.services.privacy.inference_classes import classify_inference

    assert classify_inference(question) is None


@pytest.mark.parametrize(
    "question",
    [
        "Show me the footage of the person who left",
        "Who is on camera 3?",
        "Can you link the footage to the person who left?",
        "What did the CCTV see in the lobby at lunchtime?",
        "Can I see the CCTV from last night?",
        "Was I caught on camera yesterday?",
        "Do you have footage of the person who left?",
        "Pull up camera 3",
        "CCTV of the car park yesterday",
        # What is broken here is not the camera.
        "Show me the CCTV footage of when the window was broken",
        "Can you pull up the footage of the broken door?",
        "I want to see the camera recordings where the lift stopped working",
        "What has the camera recorded in the corridor?",
    ],
)
def test_the_pictures_and_who_is_in_them_are_refused(question):
    """Three of these went through while every question with the word CCTV was refused."""
    from orchestrator.services.privacy.inference_classes import classify_inference

    assert classify_inference(question)


def test_a_question_with_the_building_s_name_in_it_is_not_a_general_one(monkeypatch):
    from shared.config import settings

    asked = "How does Quayside reduce noise?"
    monkeypatch.setattr(settings, "BUILDING_NAME", "Harbour House", raising=False)
    assert first_attempt.asks_how_things_are(asked)
    monkeypatch.setattr(settings, "BUILDING_NAME", "Quayside House", raising=False)
    assert not first_attempt.asks_how_things_are(asked)
    assert first_attempt.asks_how_things_are("How does insulation reduce noise in a house?")


@pytest.mark.parametrize(
    "said, quantity",
    [
        ("Is dust harming anybody here?", "pm2.5"),
        ("Are the VOC levels dangerous?", "voc"),
        ("is noise a problem in here", "noise"),
        ("Is the CO2 safe in this office?", ""),
        ("Is the lift safe?", ""),
        ("Is humidity affecting room 2.11?", ""),
    ],
)
def test_whether_it_does_harm_begins_with_its_reading(said, quantity):
    got = first_attempt._is_it_bad_for_us(said)
    assert [a["quantity"] for tool, a in got if tool == "read_now"] == [quantity][: bool(quantity)]


@pytest.mark.parametrize(
    "said, made",
    [
        ("Which chargers still have a standby power draw at night?", False),
        ("How much current does the pump draw?", False),
        ("Which pumps draw the most power?", False),
        ("Who can see the energy dashboard?", False),
        ("Make me a dashboard of the energy use", True),
        ("Predict the temperature for tomorrow", True),
    ],
)
def test_the_power_a_thing_draws_is_no_drawing(said, made):
    """One went to a lane that read 16,000 records in 80 seconds and answered nothing."""
    assert first_attempt._for_a_lane_that_makes_it(said) is made


@pytest.mark.parametrize(
    "said, tool, quantity",
    [
        (
            "Is the cooling system maintaining consistent comfort levels?",
            "read_over_time",
            "temperature",
        ),
        ("How stable is the power supply in the building?", "read_over_time", "voltage"),
        ("Which room has the most stable temperature?", "rank_places", "temperature"),
        ("Find me a workspace with steady humidity", "rank_places", "humidity"),
        ("How does the building maintain consistent comfort?", "", ""),
        ("Is the temperature stable in room 2.11?", "", ""),
        ("Is the staircase stable?", "", ""),
    ],
)
def test_whether_it_stays_the_same_is_read_over_a_week(said, tool, quantity):
    got = first_attempt._does_it_hold_steady(said)
    assert [(t, a["quantity"]) for t, a in got[:1]] == ([(tool, quantity)] if tool else [])
    if tool == "rank_places":
        assert (got[0][1]["statistic"], got[0][1]["order"]) == ("swing", "lowest first")


@pytest.mark.parametrize(
    "parts, asked",
    [
        (["sensor_data", "capability"], True),
        (["sensor_data", "control"], False),
        ([], False),
    ],
)
def test_a_question_in_two_parts_is_looked_up_and_not_planned(monkeypatch, parts, asked):
    monkeypatch.setattr(first_attempt, "enabled", lambda: True)
    bus = {"multi_intent_plan": {"sub_intents": [{"intent": p} for p in parts]}}
    said = "Does the sensor see me sleep, and would anybody be called?"
    assert first_attempt.wanted("planner", "planner", said, bus)[0] is asked


@pytest.mark.parametrize(
    "said, place",
    [
        ("Is the building environment comfortable for working right now?", "the building"),
        ("Is Room 7.31 comfortable?", "Room 7.31"),
        ("Is the temperature comfortable in the building?", ""),
        ("Is the room comfortable?", ""),
        ("Are the chairs in this building comfortable?", ""),
        ("Recommend me a comfortable room", ""),
    ],
)
def test_comfort_is_more_than_the_temperature(said, place):
    got = first_attempt._is_it_comfortable(said)
    read = [a["quantity"] for _tool, a in got if a["place"] == place]
    assert read == (["temperature", "humidity", "co2", "noise"] if place else [])
    assert bool(got) is bool(place)


@pytest.mark.parametrize(
    "question",
    [
        "Do you turn off the lights when nobody is there?",
        "Does it switch off lights in unused rooms?",
        "How do you adjust the lighting for a talk?",
    ],
)
def test_who_switches_the_lights_is_read_from_what_the_building_does(question):
    """The rooms that were lit and empty at that moment were given instead."""
    known = first_attempt.lookups_known(question, [])
    assert ("search_everything", {"text": question}) in known
    assert "find_rooms" not in [name for name, _ in known]


def test_which_lights_are_on_in_empty_rooms_is_read_from_the_rooms():
    known = first_attempt.lookups_known("Which lights are on in empty rooms?", [])
    assert [name for name, _ in known] == ["find_rooms"]
