"""An alert of one's own: what it watches, what is asked back, when it is met, how it is told.

BUG-645, BUG-705, BUG-958. The building is a small one in memory, the store of alerts and the
model's reading of the words are fakes, and nothing here depends on which building is active.
"""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import watch
from orchestrator.services.agent.readings import Newest
from tests.test_agent_toolbox import (  # noqa: F401
    NOW,
    Policy,
    Reader,
    box,
    fresh_copies,
    graph,
)

pytestmark = pytest.mark.unit

T31, T31B, T32, T33, PEOPLE = (f"0000000{n}" for n in range(1, 6))
WARM = {T31: Newest(22.0, NOW), T32: Newest(23.5, NOW), T33: Newest(26.4, NOW)}


class Client:
    """The three list calls the notices use."""

    def __init__(self):
        self.lists = {}

    async def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)

    async def ltrim(self, key, start, end):
        self.lists[key] = self.lists[key][start:]

    async def expire(self, key, seconds):
        return True

    async def lrange(self, key, start, end):
        return list(self.lists.get(key, []))

    async def delete(self, key):
        self.lists.pop(key, None)


@pytest.fixture
def redis(monkeypatch):
    from orchestrator import redis_manager as rm

    held, client = {}, Client()

    async def get(key):
        return held.get(key)

    async def put(key, value, ttl=0):
        held[key] = value
        return True

    async def drop(key):
        held.pop(key, None)
        return True

    async def ensure():
        return client

    monkeypatch.setattr(rm.redis_manager, "get_cache", get)
    monkeypatch.setattr(rm.redis_manager, "set_cache", put)
    monkeypatch.setattr(rm.redis_manager, "delete_cache", drop)
    monkeypatch.setattr(rm.redis_manager, "_ensure_client", ensure)
    return SimpleNamespace(held=held, client=client)


class Store:
    """The alerts of everybody, in memory."""

    def __init__(self):
        self.docs = []

    async def create_alert(self, user_id, building_id, trigger, action, name="", watch=None):
        doc = {"id": f"a{len(self.docs) + 1}", "user_id": user_id, "building_id": building_id}
        doc.update(trigger=trigger, action=action, name=name, watch=watch)
        doc["created_at"] = f"{len(self.docs)}"
        self.docs.append(doc)
        return doc["id"]

    async def list_alerts(self, user_id, building_id):
        return [d for d in self.docs if d["user_id"] == user_id]

    async def get_all_building_alerts(self, building_id):
        return list(self.docs)

    async def delete_alert(self, user_id, building_id, rule_id):
        self.docs = [d for d in self.docs if d["id"] != rule_id]
        return True


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    sent = []

    class Channels:
        async def dispatch(self, **kw):
            sent.append(kw)

        def has_channel_type(self, kind):
            return False

    from orchestrator.services import notification_service as ns

    monkeypatch.setattr(ns, "get_notification_service", lambda *_: Channels())
    monkeypatch.setattr(watch, "enabled", lambda: True)
    return sent


def set_one(**kw):
    given = {"quantity": "temperature", "direction": "above", "limit": "a_number", **kw}
    return [("set", given)]


def say(toolbox, store, message, orders, history=()):
    return asyncio.run(
        watch.answer(message, list(history), "u1", "occupant", orders=orders, tools=toolbox,
                     store=store)  # fmt: skip
    )


# --- what the words order -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "said",
    [
        "alert me when CO2 in Room 7.31 goes above 1000",
        "Please notify me if it drops below 18 degrees in the lab",
        "let me know when the humidity goes over 60%",
        "set up an alert for noise in the library",
        "show my alerts",
        "delete that alert",
        "turn off all my notifications",
        "what alerts do I have?",
        "which alerts do I have?",
        "do I have any alerts set?",
        "how many alerts have I set?",
    ],
)
def test_words_that_order_an_alert(said):
    assert watch.ordered(said)


@pytest.mark.parametrize(
    "said",
    [
        "what alarms went off last night?",
        "let me know if the lift is working",
        "tell me if Room 7.31 is free",
        "how warm is it on level 7?",
        "which alerts did the building raise yesterday?",
        "which alerts are active in the building?",
        "do any rooms have alerts?",
    ],
)
def test_words_that_do_not(said):
    assert not watch.ordered(said)


def _reads(*replies):
    """What ``read`` makes of the calls a model answers with, one reply after the other."""
    left = list(replies)

    async def model(messages, tools, must_call=False):
        assert must_call and "They have no alert" in messages[0]["content"]
        call = left.pop(0)
        if call is None:
            return {"tool_calls": [], "content": "Sure, at what value?"}
        fn = {"name": call[0], "arguments": json.dumps(call[1])}
        return {"tool_calls": [{"function": fn}]}

    orders = asyncio.run(watch.read("alert me ...", [], [], ask=model))
    return orders, len(replies) - len(left)


def test_one_call_can_be_for_several_places_and_two_limits():
    given = {"quantity": "CO2", "places": ["Room 1", "Room 2"], "above": 1000, "below": 300}
    orders, _ = _reads(("set_alert", given))
    assert [(o["place"], o["direction"], o["value"]) for _, o in orders] == [
        ("Room 1", "above", 1000),
        ("Room 1", "below", 300),
        ("Room 2", "above", 1000),
        ("Room 2", "below", 300),
    ]


def test_two_quantities_in_one_message_are_two_alerts():
    seen = []
    calls = [("set_alert", {"quantity": "CO2", "above": 1000}),
             ("set_alert", {"quantity": "temperature", "below": 18}), ("no_more", {})]  # fmt: skip

    async def model(messages, tools, must_call=False):
        name, given = calls[len(seen)]
        seen.append([t["function"]["name"] for t in tools])
        fn = {"name": name, "arguments": json.dumps(given)}
        return {"tool_calls": [{"id": f"c{len(seen)}", "function": fn}]}

    said = "alert me when CO2 is over 1000 or the temperature under 18"
    orders = asyncio.run(watch.read(said, [], [], ask=model))
    assert [(o["quantity"], o["direction"]) for _, o in orders] == [
        ("CO2", "above"),
        ("temperature", "below"),
    ]
    assert "no_more" not in seen[0] and "no_more" in seen[1] and len(seen) == 3


def test_words_without_a_number_say_which_end_of_the_range_is_meant():
    for said, way, limit in [
        ("too_high", "above", "recommended"),
        ("too_low", "below", "recommended"),
        ("not_said", "above", "not_said"),
    ]:
        ((_, order),), _n = _reads(("set_alert", {"quantity": "humidity", "no_number": said}))
        assert (order["direction"], order["limit"]) == (way, limit)


def test_the_fields_are_flat():
    # A served model that is not shown the names inside a list of objects makes its own up.
    for tool in watch.TOOLS:
        for field in tool["function"]["parameters"]["properties"].values():
            assert field["type"] != "object" and field.get("items", {}).get("type") != "object"


@pytest.mark.parametrize(
    "first", [None, ("set_alert", {"measurement": "CO2", "threshold": 1000}), ("make_alert", {})]
)
def test_an_answer_that_is_no_order_is_asked_for_once_more(first):
    orders, asked = _reads(first, ("set_alert", {"quantity": "CO2", "above": 1000}))
    assert asked == 2 and orders[0][1]["quantity"] == "CO2"


# --- setting one --------------------------------------------------------------------------------


def test_it_watches_the_sensor_of_the_room_that_was_named(box, redis):  # noqa: F811
    store = Store()
    out = say(box(Reader(newest=WARM)), store, "alert me when it is above 25 in room 7.31",
              set_one(place="Room 7.31", value=25))  # fmt: skip
    doc = store.docs[0]
    assert [p["uuid"] for p in doc["watch"]["points"]] == [T31]
    assert doc["trigger"] == {"op": ">", "threshold": 25.0, "duration_min": 0}
    assert "**25°C**" in out["text"] and "It reads 22°C at 10:00" in out["text"]
    assert "with the next answer I give you" in out["text"] and "No message is sent" in out["text"]


def test_with_no_place_every_room_is_watched_and_the_ones_over_it_are_named(
    box, redis
):  # noqa: F811
    store = Store()
    out = say(box(Reader(newest=WARM)), store, "alert me when temperature goes above 25",
              set_one(value=25))  # fmt: skip
    assert {p["uuid"] for p in store.docs[0]["watch"]["points"]} == {T31, T32, T33}
    assert "any of the 3 places" in out["text"]
    assert "1 is above it already: Room 7.33" in out["text"]


def test_a_limit_nobody_gave_is_asked_for_and_nothing_is_set(box, redis):  # noqa: F811
    store = Store()
    out = say(box(Reader(newest=WARM)), store, "alert me about the temperature in room 7.31",
              set_one(place="Room 7.31", limit="not_said"))  # fmt: skip
    assert not store.docs and out["waits"]
    assert "At what value of temperature in Room 7.31" in out["text"] and "22°C" in out["text"]


def test_a_number_the_model_made_up_is_not_a_limit(box, redis):  # noqa: F811
    store = Store()
    out = say(box(Reader(newest=WARM)), store, "alert me if it gets warm in room 7.31",
              set_one(place="Room 7.31", value=27))  # fmt: skip
    assert not store.docs and out["waits"]


def test_a_limit_from_an_earlier_turn_is_one_that_was_given(box, redis):  # noqa: F811
    store = Store()
    before = [{"role": "user", "content": "is 7.31 over 25 degrees?"},
              {"role": "assistant", "content": "No, it is 22 °C."}]  # fmt: skip
    say(box(Reader(newest=WARM)), store, "alert me if it does",
        set_one(place="Room 7.31", value=25), before)  # fmt: skip
    assert store.docs


def test_too_warm_takes_the_recommended_limit_and_says_whose_it_is(
    box, redis, monkeypatch
):  # noqa: F811
    monkeypatch.setattr(watch, "_recommended",
                        lambda *_: {"from": 20, "to": 26, "unit": "°C", "source": "Guide X"})  # fmt: skip
    store = Store()
    out = say(box(Reader(newest=WARM)), store, "alert me when it is too warm in room 7.31",
              set_one(place="Room 7.31", limit="recommended"))  # fmt: skip
    assert store.docs[0]["trigger"]["threshold"] == 26.0
    assert "the recommended maximum, Guide X" in out["text"]


def test_the_limit_is_found_under_the_buildings_own_name_for_it():
    """An alert for "VOC" read a "tvoc_level", and the limit is held under "tvoc"."""
    assert watch._recommended(["tvoc_level"], "ppb") is None
    assert watch._recommended(["tvoc_level", "tvoc"], "ppb")["to"] > 0


def test_a_limit_in_another_unit_is_put_in_the_sensors_own(box, redis):  # noqa: F811
    store = Store()
    out = say(box(Reader(newest=WARM)), store, "alert me above 77 F in room 7.31",
              set_one(place="Room 7.31", value=77, unit="F"))  # fmt: skip
    assert store.docs[0]["trigger"]["threshold"] == 25.0
    assert "**25°C**" in out["text"] and "77°F" in out["text"]


def test_a_place_without_such_a_sensor_gets_no_alert_and_is_told_what_it_has(
    box, redis
):  # noqa: F811
    store = Store()
    out = say(box(Reader()), store, "alert me when occupancy is above 5 in room 7.32",
              set_one(quantity="occupancy", place="Room 7.32", value=5))  # fmt: skip
    assert not store.docs
    assert "Room 7.32 has no sensor for occupancy" in out["text"] and "temperature" in out["text"]


def test_what_no_sensor_here_measures_is_said_before_any_place_is_asked_for(
    box, redis
):  # noqa: F811
    store = Store()
    out = say(box(Reader()), store, "alert me when the lift breaks down",
              set_one(quantity="breakdown", place="lift", limit="not_said"))  # fmt: skip
    assert not store.docs and not out["waits"]
    assert "no sensor here measures breakdown" in out["text"]


def test_how_loud_is_too_loud_is_asked_with_what_is_recommended_for_each_use(
    box, redis, monkeypatch
):  # noqa: F811
    steps = {"up_to_for_quiet_study": 40, "up_to_for_an_office": 50, "unit": "dB", "source": "G"}
    monkeypatch.setattr(watch, "_recommended", lambda *_: steps)
    store = Store()
    out = say(box(Reader(newest=WARM)), store, "alert me when it is too loud in room 7.31",
              set_one(place="Room 7.31", limit="recommended"))  # fmt: skip
    assert not store.docs and out["waits"]
    assert "up to 40 dB for quiet study, up to 50 dB for an office (G)" in out["text"]


@pytest.mark.parametrize("words", ["upstairs", "the upper floors", "the floors above ground"])
def test_upstairs_is_every_floor_above_the_ground_floor(
    words, box, redis, monkeypatch  # noqa: F811
):
    """It was told that there is no room or area called upstairs (BUG-2766)."""

    async def above(tools):
        return [3, 7]  # one of them has no sensor for it

    monkeypatch.setattr(watch.upstairs, "floors", above)
    toolbox, store = box(Reader(newest=WARM)), Store()
    order = set_one(place=words, value=26)
    told = say(toolbox, store, f"tell me when it gets above 26 degrees {words}", order)["text"]
    assert "no room or area" not in told
    assert len(store.docs) == 1 and "(floors 3 and 7)" in told
    assert {p["uuid"] for p in store.docs[0]["watch"]["points"]} >= {T31, T32, T33}


def test_a_place_that_is_not_here_gets_no_alert(box, redis):  # noqa: F811
    store = Store()
    out = say(box(Reader()), store, "alert me above 25 in room 9.99",
              set_one(place="Room 9.99", value=25))  # fmt: skip
    assert not store.docs and "no room or area called 'Room 9.99'" in out["text"]


def test_what_a_reader_may_not_be_given_is_not_watched_for_them(box, redis):  # noqa: F811
    store = Store()
    toolbox = box(Reader(newest={PEOPLE: Newest(2, NOW)}), policy=Policy(refuse="presence"))
    out = say(toolbox, store, "alert me when people in room 7.31 are above 0",
              set_one(quantity="occupancy", place="Room 7.31", value=0))  # fmt: skip
    assert not store.docs and "nothing" in out["text"]


def test_no_reading_at_all_is_said(box, redis):  # noqa: F811
    store = Store()
    out = say(box(Reader()), store, "alert me above 25 in room 7.31",
              set_one(place="Room 7.31", value=25))  # fmt: skip
    assert store.docs and "no reading there in the last day" in out["text"]


def test_an_alert_is_changed_and_not_doubled(box, redis):  # noqa: F811
    store = Store()
    toolbox = box(Reader(newest=WARM))
    say(toolbox, store, "alert me above 25 in room 7.31", set_one(place="Room 7.31", value=25))
    out = say(toolbox, store, "make it 24", set_one(place="Room 7.31", value=24, instead_of="a1"))
    assert [d["trigger"]["threshold"] for d in store.docs] == [24.0]
    assert out["text"].startswith("Changed.")


# --- listing and stopping -----------------------------------------------------------------------


def test_the_list_gives_what_each_reads_now(box, redis):  # noqa: F811
    store = Store()
    toolbox = box(Reader(newest=WARM))
    say(toolbox, store, "above 25 in 7.31", set_one(place="Room 7.31", value=25))
    say(toolbox, store, "above 25 anywhere", set_one(value=25))
    text = say(toolbox, store, "show my alerts", [("show_alerts", {})])["text"]
    assert "You have 2 alerts" in text
    assert "Room 7.31: 22°C at 10:00" in text and "1 of 3 above it now" in text


def test_the_only_alert_is_stopped_without_its_id(box, redis):  # noqa: F811
    store = Store()
    toolbox = box(Reader(newest=WARM))
    say(toolbox, store, "above 25 in 7.31", set_one(place="Room 7.31", value=25))
    text = say(toolbox, store, "stop that alert", [("stop_alerts", {})])["text"]
    assert not store.docs and "Stopped: Temperature above 25°C in Room 7.31" in text
    assert not redis.held  # and nothing is remembered of it


@pytest.mark.parametrize("order", [{}, {"ids": ["a1"]}])
def test_the_only_alert_is_kept_when_another_one_was_meant(box, redis, order):  # noqa: F811
    store = Store()
    toolbox = box(Reader(newest=WARM))
    say(toolbox, store, "above 25 in 7.31", set_one(place="Room 7.31", value=25))
    out = say(toolbox, store, "stop the one for 7.32", [("stop_alerts", order)])
    assert store.docs and out["waits"] and "None of your alerts is about 7.32" in out["text"]
    say(toolbox, store, "stop the one for 25 degrees", [("stop_alerts", order)])
    assert not store.docs


def test_two_set_at_once_are_told_once_how_they_will_be_heard(box, redis):  # noqa: F811
    store = Store()
    orders = set_one(place="Room 7.31", value=25) + set_one(place="Room 7.32", value=25)
    text = say(box(Reader(newest=WARM)), store, "above 25 in 7.31 and 7.32", orders)["text"]
    assert len(store.docs) == 2 and text.count("I am watching") == 2
    assert text.count("I check it every minute") == 1 and text.count("show my alerts") == 1


def test_which_of_several_is_asked(box, redis):  # noqa: F811
    store = Store()
    toolbox = box(Reader(newest=WARM))
    for limit in (25, 26):
        say(toolbox, store, f"above {limit} in 7.31", set_one(place="Room 7.31", value=limit))
    out = say(toolbox, store, "stop the alert", [("stop_alerts", {})])
    assert len(store.docs) == 2 and out["waits"] and "Which one" in out["text"]


# --- when it is met -----------------------------------------------------------------------------


def _doc(limit=25.0, op=">", minutes=0):
    points = [{"uuid": T31, "where": "Room 7.31", "limit": limit, "unit": "°C"}]
    return {
        "id": "a1",
        "user_id": "u1",
        "name": "Temperature above 25°C in Room 7.31",
        "trigger": {"op": op, "threshold": limit, "duration_min": minutes},
        "watch": {"points": points, "unit": "°C"},
    }


def _run(doc, series):
    """The readings one after the other: how often it was told."""
    held, told = {}, []
    for minute, value in series:
        at = NOW + timedelta(minutes=minute)
        newest = {T31: Newest(value, at)} if value is not None else {}
        tell, held = watch.crossed(doc, newest, held, at)
        told += [minute] * bool(tell)
    return told


def test_it_is_told_once_while_it_stays_over():
    assert _run(_doc(), [(0, 24), (1, 26), (2, 27), (3, 26)]) == [1]


def test_it_is_told_again_after_it_was_back_and_not_of_every_flutter():
    assert _run(_doc(), [(0, 26), (5, 24), (10, 26), (20, 24), (90, 26)]) == [0, 90]


def test_it_must_last_as_long_as_was_asked():
    assert _run(_doc(minutes=10), [(0, 26), (5, 27), (6, 24), (7, 26), (12, 26), (17, 26)]) == [17]


def test_a_missing_reading_is_neither_over_nor_back():
    assert _run(_doc(), [(0, 26), (1, None), (2, 26)]) == [0]


def test_below_is_below():
    assert _run(_doc(limit=18.0, op="<"), [(0, 19), (1, 17)]) == [1]


# --- telling ------------------------------------------------------------------------------------


def test_who_set_it_is_told_once_with_the_place_the_value_and_the_time(
    box, redis, quiet
):  # noqa: F811
    store = Store()
    store.docs = [_doc()]
    reader = Reader(newest={T31: Newest(26.4, NOW)})
    assert asyncio.run(watch.check("bx", tools=box(reader), store=store)) == 1
    assert asyncio.run(watch.check("bx", tools=box(reader), store=store)) == 0
    assert asyncio.run(watch.told("u2", "occupant", "bx")) == ""
    text = asyncio.run(watch.told("u1", "occupant", "bx"))
    assert "Room 7.31 read 26.4°C" in text and "10:00" in text
    assert asyncio.run(watch.told("u1", "occupant", "bx")) == ""
    assert len(quiet) == 1 and "26.4°C" in quiet[0]["message"]


def test_what_was_over_when_it_was_set_is_not_told_a_minute_later(box, redis):  # noqa: F811
    store = Store()
    toolbox = box(Reader(newest={T33: Newest(26.4, NOW)}))
    out = say(toolbox, store, "above 25 in 7.33", set_one(place="Room 7.33", value=25))
    assert "already above" in out["text"]
    assert asyncio.run(watch.check("bx", tools=toolbox, store=store)) == 0


def test_the_notice_stands_under_the_answer_and_not_under_its_evidence():
    panel = '\n\n---\n<details type="evidence">\nrows\n</details>'
    assert watch.under("It is 22 °C." + panel, "NEWS") == "It is 22 °C.\n\nNEWS" + panel
    assert watch.under("It is 22 °C.", "NEWS") == "It is 22 °C.\n\nNEWS"


def test_nobody_in_particular_is_told_nothing(redis):
    assert asyncio.run(watch.told("openwebui_user", "readonly", "bx")) == ""
    assert asyncio.run(watch.told("", "", "bx")) == ""


# --- the turn -----------------------------------------------------------------------------------


def _state(message, bus=None, before=()):
    turns = [SimpleNamespace(role=r, content=c) for r, c in (*before, ("user", message))]
    bus = {"user_id": "u1", "user_role": "occupant", **(bus or {})}
    return SimpleNamespace(messages=turns, intermediate_results=bus, conversation_id="c1")


def _asks(name, arguments, seen):
    async def model(messages, tools, must_call=False):
        seen.append(messages)
        fn = {"name": name, "arguments": json.dumps(arguments)}
        return {"tool_calls": [{"function": fn}]}

    return model


@pytest.fixture
def nothing_kept(monkeypatch):
    from orchestrator.services import user_alert_store as uas

    monkeypatch.setattr(uas, "get_user_alert_store", lambda: Store())


def _talked_of(state):
    """The turn before, of the same conversation, was about an alert."""
    asyncio.run(watch._keep_talk(SimpleNamespace(conversation_id="c1")))
    return state


def test_a_short_reply_goes_on_with_the_alert_just_talked_of(nothing_kept, redis):
    seen = []
    # A chat window's turn starts with nothing on its bus but who is asking.
    state = _talked_of(_state("900 then", {},
                   [("user", "alert me about CO2 in 7.31"), ("assistant", "At what value?")]))  # fmt: skip
    model = _asks("set_alert", {"quantity": "CO2", "places": ["7.31"], "above": 900}, seen)
    assert asyncio.run(watch.goes_on(state, ask=model))
    ((what, order),) = state.intermediate_results[watch.ORDERS_KEY]
    assert (what, order["quantity"], order["place"], order["value"]) == ("set", "CO2", "7.31", 900)
    assert "At what value?" in str(seen[0])


def test_another_question_after_an_alert_is_read_as_any_question(nothing_kept, redis):
    seen = []
    state = _talked_of(_state("how warm is it on level 7?"))
    assert not asyncio.run(watch.goes_on(state, ask=_asks("something_else", {}, seen)))
    # And the reply after that one no longer goes on with the alert.
    assert not asyncio.run(watch.goes_on(_state("900 then"), ask=_asks("x", {}, seen)))
    assert len(seen) == 1


def test_an_alert_talked_of_in_another_conversation_is_not_gone_on_with(nothing_kept, redis):
    seen = []
    state = _talked_of(_state("900 then"))
    state.conversation_id = "c2"
    assert not asyncio.run(watch.goes_on(state, ask=_asks("x", {}, seen)))
    assert not seen


def test_no_model_is_asked_about_a_message_that_has_nothing_to_do_with_alerts(nothing_kept, redis):
    seen = []
    assert not asyncio.run(watch.goes_on(_state("how warm is it?"), ask=_asks("x", {}, seen)))
    assert not seen


def test_somebody_not_signed_in_is_told_why(monkeypatch):
    state = _state("alert me above 25", {"user_id": "openwebui_user", "user_role": "readonly"})
    assert "signed in" in asyncio.run(watch.turn(state))


# --- the building's own rules engine ------------------------------------------------------------


def test_a_deleted_alert_stops_being_checked_and_a_watched_one_is_not_the_engines(monkeypatch):
    from orchestrator.services import user_alert_store as uas
    from orchestrator.services.rules_engine import RulesEngine

    old = {"id": "old1", "name": "x", "trigger": {"concept": "c", "op": ">", "threshold": 1.0}}
    docs = [old, {**_doc()}]

    async def everybodys(_building):
        return list(docs)

    monkeypatch.setattr(uas, "get_user_alert_store",
                        lambda: SimpleNamespace(get_all_building_alerts=everybodys))  # fmt: skip
    engine = RulesEngine("bx")
    asyncio.run(engine.load_user_rules())
    assert [r.id for r in engine.rules] == ["old1"]
    docs.pop(0)
    asyncio.run(engine.load_user_rules())
    assert engine.rules == []


def test_delete_it_after_the_only_alert_needs_no_reading(nothing_kept, redis, monkeypatch):
    async def one(store, user_id, building_id):
        return [{"id": "a1"}]

    monkeypatch.setattr(watch, "_alerts_of", one)
    seen = []
    state = _talked_of(_state("Delete it please"))
    assert asyncio.run(watch.goes_on(state, ask=_asks("something_else", {}, seen)))
    assert state.intermediate_results[watch.ORDERS_KEY] == [["stop_alerts", {"ids": ["a1"]}]]
    assert not seen
    # Not after a turn about something else: "it" is then no alert.
    assert not asyncio.run(watch.goes_on(_state("Delete it please"), ask=_asks("x", {}, seen)))
