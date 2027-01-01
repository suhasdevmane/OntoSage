"""What the assistant can and cannot do here: when it is asked, and that its files decide it.

One real survey question in six asks this and no sensor reading answers it. No test depends on
which building is active.
"""

import asyncio
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import abilities

pytestmark = pytest.mark.unit


def test_how_to_get_a_file_is_about_the_assistant():
    assert abilities.asked("how do I get a file of it for one room")
    assert not abilities.asked("How do I get to the file store?")


@pytest.mark.parametrize(
    "text",
    [
        "Will I be warned if the CO2 gets too high?",
        "Would the people who work here be given suggestions or warnings about their use?",
        "Can you detect leaks and tell somebody at once?",
        "can you alert me if a room gets too crowded?",
        "Could you determine if a sound was a scream?",
        "Can I adjust the temperature in my area?",
        "If I need the door open for a while, can I pause the door sensor?",
        "Does the system mask noise during loud meetings?",
        "Can you direct guests to the right place?",
        "Can you tell if someone is trying to break in?",
        "How can I change the temperature?",
        "Are you able to learn what I like?",
        "Could you close the blinds automatically when it gets hot?",
        "Do you have any control over the vehicles in the garage?",
        "Do you control the lifts?",
        "What capabilities do you have?",
        "Are you able to play music to one room?",
        "Can the building generate a dashboard for the directors?",
        "does the system offer an energy dashboard",
    ],
)
def test_a_question_about_what_it_can_do_is_known(text):
    assert abilities.asked(text)


@pytest.mark.parametrize(
    "text",
    [
        "Can you tell me the temperature in Room 7.31?",
        "Can you show me the energy use of floor 7 last week?",
        "Do you have any CO2 readings for March?",
        "Do you have an elevator?",
        "What controls does the lift have?",
        "Do you have access control on the doors?",
        "Is it warm in Room 7.31?",
        "Which rooms are below 21 degrees?",
        "What changed in the building last week?",
        "Can I book a room for Saturday?",
        # Orders, which have a lane of their own.
        "Alert me when CO2 in Room 7.31 goes above 1000 ppm",
        "Can you alert me when the CO2 is above 1000?",
        "Turn the lights off in Room 7.31",
        "Could you please turn off the heating in Room 7.31?",
        "It is cold in here, can you turn the heating up?",
        "Do I have any alerts set up?",
        "Remind me on Monday",
        # About the place, not about the assistant.
        "Does it feel crowded on floor 7?",
        "Does it open at the weekend?",
        # Of something, so it is an order for it.
        "Can the system create a dashboard of the energy use of floor 7?",
        "Can you generate a report on energy?",
    ],
)
def test_a_reading_a_record_or_an_order_is_not(text):
    assert not abilities.asked(text)


def _look(monkeypatch, quantities, rules=(), reached=False, settings=None):
    async def _map():
        return SimpleNamespace(quantities=[SimpleNamespace(name=q) for q in quantities])

    monkeypatch.setattr(abilities, "_rules", lambda building: list(rules))
    monkeypatch.setattr(abilities, "_reaches_somebody", lambda building: reached)

    async def _settings(building):
        return dict(settings or {})

    monkeypatch.setattr(abilities, "_settings", _settings)
    return asyncio.run(abilities.look(SimpleNamespace(_map=_map, building_id="bx")))


def test_a_rule_that_reaches_nobody_is_not_called_a_warning(monkeypatch):
    rule = "CO2 high: when it is > 1000 for 10 minutes"
    silent = _look(monkeypatch, ["co2"], [rule])["warnings"]
    assert silent["alert_rules_of_the_building"] == [rule]
    assert silent["who_gets_the_message"].startswith("nobody")
    assert "no message is sent" in silent["an_alert_of_ones_own"].lower()
    heard = _look(monkeypatch, ["co2"], [rule], reached=True)["warnings"]
    assert not heard["who_gets_the_message"].startswith("nobody")
    assert "no message is sent" not in heard["an_alert_of_ones_own"].lower()


def test_a_building_without_rules_says_so(monkeypatch):
    assert (
        _look(monkeypatch, ["co2"])["warnings"]["alert_rules_of_the_building"] == "none is set up"
    )


def test_a_sensor_is_mentioned_only_where_there_is_one(monkeypatch):
    with_sound = " ".join(_look(monkeypatch, ["noise", "occupancy_count"])["it_cannot"])
    assert "decibels" in with_sound and "no names" in with_sound
    without = " ".join(_look(monkeypatch, ["co2"])["it_cannot"])
    assert "decibels" not in without and "no names" not in without


def test_a_setting_that_may_be_changed_is_said_with_who_may_ask(monkeypatch):
    none = _look(monkeypatch, ["co2"])
    assert "it_may_change_when_asked" not in none
    assert none["it_cannot"][0].startswith("change anything in the building")
    some = _look(monkeypatch, ["co2"], settings={"settings": ["Supply air, floor 7"]})
    assert some["it_may_change_when_asked"]["settings"] == ["Supply air, floor 7"]
    assert some["it_cannot"][0].startswith("change any other thing")


def test_a_control_connection_is_read_from_the_buildings_own_file(monkeypatch):
    from orchestrator.services import writable_points
    from orchestrator.services.actuation import registry, sim_driver

    points = ["urn:bx:AHU-F7-SP"]
    drivers = {"b": sim_driver.SimDriver("b", points), "c": registry._NullDriver()}
    monkeypatch.setattr(
        registry,
        "get_actuation_registry",
        lambda: SimpleNamespace(driver_for=lambda building: drivers[building]),
    )

    async def described(uris, building, run_select=None):
        return writable_points.build_points(uris)

    monkeypatch.setattr(writable_points, "describe_points", described)
    got = asyncio.run(abilities._settings("b"))
    assert got["settings"] == ["Air handling unit F7 setpoint"] and "nothing moves" in got["note"]
    assert asyncio.run(abilities._settings("c")) == {}


def test_rules_that_cannot_be_read_are_not_said_to_be_none(monkeypatch):
    def broken(building):
        raise OSError("no such file")

    async def _map():
        return SimpleNamespace(quantities=[])

    monkeypatch.setattr(abilities, "_rules", broken)
    got = asyncio.run(abilities.look(SimpleNamespace(_map=_map, building_id="bx")))
    assert got["status"] == "ok" and "warnings" not in got


def test_a_dashboard_is_asked_of_the_assistant_and_not_looked_for_in_a_manual(monkeypatch):
    """Told that nothing about it is on record, by something that draws charts when asked."""
    from orchestrator.services.agent import first_attempt

    assert not first_attempt._for_a_lane_that_makes_it("Can the building produce a dashboard?")
    assert any("dashboard" in said for said in _look(monkeypatch, ["co2"])["it_cannot"])
