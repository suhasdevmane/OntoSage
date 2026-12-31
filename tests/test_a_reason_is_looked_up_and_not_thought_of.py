"""What a reading is set beside is looked up: the outside, the usual, and the place spoken of.

Plan of 24 December 2026, v3, step S5: BUG-1909 to BUG-1914, all found by reading 28 held
conversations. "Outside temperature" asked of a room was answered with the room's own; the reason
for a fall in electricity use was given as six work orders; "is there a quieter room?" was
answered yes from the quietest one.
"""

import asyncio
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import reasons
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import toolbox as tb

pytestmark = pytest.mark.unit

ONE = {"start": "2026-08-10T00:00", "end": "2026-08-11T00:00"}
OTHER = {"start": "2026-08-03T00:00", "end": "2026-08-04T00:00"}


@pytest.fixture(autouse=True)
def the_loop_is_asked_first(monkeypatch):
    """Switched on here, and not by whichever building's settings happen to be active."""
    monkeypatch.setattr(fa, "enabled", lambda: True)


# --- what has changed is read, and what will change is forecast ----------------------------------


@pytest.mark.parametrize(
    "question, looked_up",
    [
        ("What patterns do you see in the water use?", True),
        ("Has CO2 on floor 2 been rising since Monday?", True),
        ("What will the temperature on floor 2 be tomorrow?", False),
        ("Is humidity likely to rise this afternoon?", False),
        ("Plot the CO2 trend of floor 2", False),
    ],
)
def test_a_trend_of_the_past_is_looked_up_and_a_forecast_is_not(question, looked_up, monkeypatch):
    monkeypatch.setattr(fa, "lanes", lambda: frozenset({"analytics", "sensor_data"}))
    assert fa.wanted("trend", "sparql", question, {})[0] is looked_up


def test_an_early_answer_about_the_past_stands_when_the_lane_is_read_as_a_trend():
    assert fa.keeps_its_answer("trend", "Has the noise on floor 2 gone down since Monday?", {})
    assert not fa.keeps_its_answer("trend", "Will the noise on floor 2 go down?", {})


# --- a quantity said to be the outside's is read outside -----------------------------------------


@pytest.mark.parametrize(
    "said, read",
    [
        ("outside temperature", "temperature"),
        ("outdoor humidity", "humidity"),
        ("temperature outside", "temperature"),
    ],
)
def test_the_outside_temperature_of_a_room_is_read_outside(said, read):
    given = {"place": "Room 3.08", "quantity": said}
    assert tb._of_the_outside("read_now", given) is None
    assert given == {"place": "outside", "quantity": read}


def test_two_periods_of_the_outside_are_both_read_outside():
    given = {
        "quantity": "outside temperature",
        "sides": [{"place": "the building", **ONE}, {"place": "the building", **OTHER}],
    }
    tb._of_the_outside("compare", given)
    assert [s["place"] for s in given["sides"]] == ["outside", "outside"]
    assert given["sides"][0]["start"] == ONE["start"]


def test_a_room_set_beside_the_outside_stays_the_room():
    given = {
        "quantity": "outside temperature",
        "sides": [{"place": "Room 3.08"}, {"place": "outside"}],
    }
    tb._of_the_outside("compare", given)
    assert [s["place"] for s in given["sides"]] == ["Room 3.08", "outside"]


def test_rooms_are_not_ranked_by_the_outside():
    refused = tb._of_the_outside("rank_places", {"quantity": "outside temperature"})
    assert refused["status"] == tb.BAD_ARGUMENTS and "'outside'" in refused["error"]


@pytest.mark.parametrize("said", ["temperature", "ambient temperature", "supply air temperature"])
def test_any_other_quantity_is_left_as_it_was_said(said):
    given = {"place": "Room 3.08", "quantity": said}
    assert tb._of_the_outside("read_now", given) is None
    assert given == {"place": "Room 3.08", "quantity": said}


@pytest.mark.parametrize(
    "said, is_it", [("outside", True), ("outdoors", True), ("Room 3.08", False)]
)
def test_what_names_the_outside(said, is_it):
    assert cat.is_outside(said) is is_it


# --- what else changed ---------------------------------------------------------------------------


class Tools:
    """The three readers ``reasons.look`` uses, answering from what a test gives them."""

    def __init__(self, kind="room", outdoor=False, **figures):
        self.main = SimpleNamespace(kind=kind, outdoor=outdoor)
        self.figures, self.asked, self._events = figures, [], object()

    async def _place(self, place):
        return None, SimpleNamespace(main=self.main, said=place), None

    async def compare(self, quantity, sides):
        self.asked.append((quantity, sides[0]["place"]))
        got = self.figures.get(quantity)
        if got is None:
            return {"status": tb.NO_ROWS, "note": "no readings"}
        return {"status": tb.OK, "sides": [{"average": v} for v in got], "unit": "u"}

    async def compare_with_usual(self, place, quantity, start="", end=""):
        self.asked.append((quantity, place))
        got = self.figures.get(quantity)
        if got is None:
            return {"status": tb.NO_ROWS, "note": "no readings"}
        return {"status": tb.OK, "average": got[0], "usual_average": got[1], "unit": "u"}

    async def query_events(self, kind, start, end, place=""):
        self.asked.append((kind, place))
        got = self.figures.get(kind)
        n = got[0 if start == ONE["start"] else 1] if got else 0
        return {"status": tb.OK, "arrivals": n, "started_in_the_period": n}


def beside(tools, place="Room 3.08", quantity="co2"):
    return asyncio.run(
        reasons.look(tools, place, quantity, ONE["start"], ONE["end"], OTHER["start"], OTHER["end"])
    )


def test_what_differs_is_kept_apart_from_what_does_not():
    got = beside(Tools(people=(9.0, 3.0), temperature=(18.0, 17.5), booking=(4, 4)))
    assert [r["what"] for r in got["differs"]] == ["people"]
    assert {r["what"] for r in got["much_the_same"]} == {"outside temperature", "bookings"}
    assert got["differs"][0]["difference"] == 6 and "not a proven one" in got["note"]


def test_with_nothing_that_differs_the_records_give_no_reason():
    got = beside(Tools(people=(3.0, 3.0), temperature=(18.0, 17.5), booking=(4, 4)))
    assert "differs" not in got and "do not give the reason" in got["note"]


def test_a_whole_buildings_people_are_counted_at_the_entrance():
    tools = Tools(kind="building", arrivals=(100, 300), temperature=(18.0, 17.5))
    got = beside(tools, place="the building", quantity="electricity")
    assert [r["what"] for r in got["differs"]] == ["people who arrived"]
    assert ("people", "the building") not in tools.asked


@pytest.mark.parametrize("kind, metered", [("floor", True), ("building", True), ("room", False)])
def test_the_reason_of_a_power_reading_is_that_of_the_meter(kind, metered):
    """18 kW by the meter was given for a floor, and 3.74 kW of a few sensors was explained."""
    read = {"electricity": (40.0, 60.0), "electric power": (3.7, 3.7)}
    tools = Tools(kind=kind, people=(2.0, 9.0), arrivals=(20, 90), **read)
    got = beside(tools, place="Floor 1", quantity="electric power")
    assert got["the_reading"]["in_the_period"] == (40 if metered else 3.7)
    assert got["asked_of"] == ("electricity" if metered else "electric power")
    # A place whose meter says nothing is read as it was asked.
    tools = Tools(kind=kind, people=(2.0, 9.0), **{"electric power": (3.7, 3.7)})
    got = beside(tools, place="Floor 1", quantity="electric power")
    assert got["the_reading"]["in_the_period"] == 3.7


def test_what_cannot_be_read_is_named_and_is_no_reason():
    got = beside(Tools(temperature=(18.0, 12.0)))
    assert [r["what"] for r in got["differs"]] == ["outside temperature"]
    assert any(line.startswith("people:") for line in got["not_known"])


def test_an_entrance_log_that_had_stopped_is_not_an_empty_building():
    tools = Tools(kind="building", arrivals=(9391, 0), temperature=(18.0, 17.5))
    got = beside(tools, place="the building", quantity="electricity")
    assert "differs" not in got and "gaps" in " ".join(got["not_known"])
    assert "what could not be read" in got["note"]


def test_the_weather_is_not_explained_by_the_weather():
    tools = Tools(outdoor=True, people=(3.0, 3.0))
    got = beside(tools, place="outside", quantity="temperature")
    assert "outside temperature" not in str(got)


def test_without_a_second_period_it_is_set_beside_what_is_usual():
    tools = Tools(people=(9.0, 3.0), temperature=(18.0, 17.5))
    got = asyncio.run(reasons.look(tools, "Room 3.08", "co2", ONE["start"], ONE["end"]))
    assert got["differs"][0]["usual for these hours"] == 3


# --- which turn asks for a reason, and of what ---------------------------------------------------

READ = {"tool": "read_period", "arguments": {"place": "Room 3.08", "quantity": "co2", **ONE}}
COMPARED = {
    "tool": "compare",
    "arguments": {
        "quantity": "electricity",
        "sides": [{"place": "the building", **ONE}, {"place": "the building", **OTHER}],
    },
}


@pytest.mark.parametrize(
    "said",
    [
        "Why?",
        "What is the likely reason for the change?",
        "What caused the drop?",
        "What's the explanation?",
        "Why did it drop?",
    ],
)
def test_a_reason_asked_of_a_reading_is_looked_up_with_it(said):
    assert fa.lookups_known(said, [READ]) == [
        ("read_period", READ["arguments"]),
        ("what_else_changed", READ["arguments"]),
    ]


def test_a_reason_for_a_change_is_looked_up_for_both_periods():
    name, given = fa.lookups_known("What is the likely reason for the change?", [COMPARED])[1]
    assert name == "what_else_changed"
    assert (given["start"], given["compare_start"]) == (ONE["start"], OTHER["start"])


@pytest.mark.parametrize(
    "said",
    [
        "What is the reason for the closure of the café on floor 1?",
        "What caused the incident on 12 May?",
        "Why is the CO2 limit 1000 ppm?",
    ],
)
def test_a_reason_for_something_the_question_names_is_another_question(said):
    assert fa.lookups_known(said, [READ]) == []


def test_two_rooms_compared_have_no_one_place_to_explain():
    sides = [{"place": "Room 3.08", **ONE}, {"place": "Room 3.09", **ONE}]
    assert reasons.of_the_last_lookup({"tool": "compare", "arguments": {"sides": sides}}) is None


# --- a comparative with nothing said after it ----------------------------------------------------


def test_a_quieter_room_is_quieter_than_the_one_spoken_of():
    bus = {fa.EARLIER_KEY: [READ]}
    said = fa._than_what("Is there a quieter room on the same floor?", bus)
    assert "than room 3.08" in said.lower() and "the answer is no" in said
    assert "about noise" in said  # and not about the CO2 that was read before


@pytest.mark.parametrize(
    "word, of",
    [
        ("cooler", "temperature"),
        ("less busy", "number of people"),
        ("fresher", "CO2"),
        ("darker", "illuminance"),
        ("bigger", "size"),
        ("more humid", "humidity"),
    ],
)
def test_a_comparative_names_what_it_is_read_from(word, of):
    said = fa._than_what(f"Is there a {word} room?", {fa.EARLIER_KEY: [READ]})
    assert of in said.split(",")[0]


@pytest.mark.parametrize("said", ["Is it quieter than Room 3.09?", "Which room is quiet?"])
def test_a_comparison_that_says_its_other_side_is_left_alone(said):
    assert fa._than_what(said, {fa.EARLIER_KEY: [READ]}) == ""


def test_a_comparative_with_no_place_before_it_is_left_alone():
    assert fa._than_what("Is there a quieter room?", {}) == ""


# --- the last test, may I, and names of tools ----------------------------------------------------


@pytest.mark.parametrize(
    "said, name",
    [
        ("When was the last fire alarm test?", "fire alarm test"),
        ("When is the next lift inspection due?", "lift inspection"),
        ("When was the most recent water hygiene check?", "water hygiene check"),
    ],
)
def test_the_last_test_is_found_by_its_name(said, name):
    assert fa.lookups_known(said, []) == [("find_record", {"name": name})]


@pytest.mark.parametrize("said", ["When was its last service?", "When was the last fire alarm?"])
def test_a_check_that_is_not_named_is_not_looked_up(said):
    assert fa.lookups_known(said, []) == []


@pytest.mark.parametrize(
    "said, may",
    [
        ("Can I open the window in room 2.20?", True),
        ("Are we done?", False),
        ("Can you open the window?", False),
        ("Can I turn the heating up?", False),
        ("Open the window in room 2.20", False),
    ],
)
def test_asking_whether_one_may_is_not_an_order(said, may):
    assert bool(fa._MAY_I_RE.match(said)) is may


def test_whether_one_may_is_looked_up_in_the_documents_and_the_directory():
    begun = fa.lookups_known("Can I open the window in room 2.20?", [])
    assert [name for name, _ in begun] == ["search_documents", "query_records"]
    assert "windows" in begun[0][1]["query"] and begun[1][1]["where"] == {"looks_after": "windows"}


def test_when_nothing_says_whether_one_may_the_answer_says_so():
    """BUG-1924: it was handed on, and told the person they may not control building systems."""
    kept = {"accepted": False, "outcome": "answered", "reason": "its lookups matched nothing"}
    said = fa._nobody_says("Can I open the window in room 2.20?", kept)
    assert said["accepted"] and "may open that window" in said["text"]
    assert said["kind"]["kind"] == "not_in_model" and said["kind"]["established"]
    # Not when a document did say, not when nothing could be read, and not for another question.
    for question, attempt in (
        ("Can I open the window?", {**kept, "accepted": True}),
        ("Can I open the window?", {**kept, "outcome": "time_limit"}),
        ("Which windows are open?", kept),
    ):
        assert fa._nobody_says(question, attempt) is attempt


def _step(tool, status="ok", result=None, **arguments):
    return {"tool": tool, "status": status, "arguments": arguments, "result": result or {}}


def test_a_reading_is_not_called_absent_before_anybody_looked():
    """BUG-1930: "I don't have a noise reading for Room 3.08", after reading four others."""
    others = [_step("read_now", place=f"Room3.0{n}", quantity="noise") for n in range(1, 5)]
    listed = _step("find_places", result={"places": ["Room 3.08"]}, floor="3", text="room")
    said = "I don't have a noise reading for Room 3.08, so I can't compare it."
    assert sa.absence_not_looked_for([listed, *others], said) == "3.08"
    assert "3.08" in sa.objection_to(said, [listed, *others], "Is there a quieter room?")
    looked = _step("read_now", "nothing_matched", place="Room 3.08", quantity="noise")
    for steps, text in (
        ([*others, looked], said),
        ([_step("rank_places", quantity="noise")], said),
        ([_step("find_places", text="noise sensor")], "Room 3.08 has no noise sensor."),
        (others, "There is no reading for Room 3.01."),
        (others, "Room 3.09 is not free."),
    ):
        assert sa.absence_not_looked_for(steps, text) == ""


def test_an_answer_does_not_name_tools_or_fields():
    steps = [{"tool": "read_period", "result": {"alarms_most_urgent_first": [{"share_above": 1}]}}]
    said = sa.in_plain_words(
        "Taken from the `read_period` result. The alarms_most_urgent_first list, returned by "
        "what_is_wrong_now, names Lift_Main and pump_a.",
        steps,
    )
    assert "read_period" not in said and "what_is_wrong_now" not in said
    assert "alarms most urgent first" in said and "Lift_Main" in said and "pump_a" in said


def test_thinking_written_in_front_of_an_answer_is_left_out():
    """It was sent to a person as the beginning of an answer (one turn of 32)."""
    leaked = (
        'We have outage data. Need door? question: "Has anything unusual happened?" The entrance is '
        "out of service. We need to answer. So answer: no door incidents this week. Provide that. "
        "No door-related incidents were recorded during the week.\nThe entrance on Floor 3 is out."
    )
    said = (
        "No door-related incidents were recorded during the week.\nThe entrance on Floor 3 is out."
    )
    assert sa.without_the_working(leaked) == said and sa.in_plain_words(leaked, []) == said
    for plain in (
        said,
        "We have CO2 data. It is 612 ppm in Room 3.01, which is within the range.",
        "The question asks for a limit, and none is recorded. The reading is 41 dB.",
    ):
        assert sa.without_the_working(plain) == plain
    assert not sa._NOTES_TO_SELF_RE.match("I could not find any fault record for Room 5.01.")


def test_a_register_that_stopped_does_not_show_that_nothing_happened():
    from orchestrator.services.agent import toolbox as tb

    kept = ["2026-07-09", "2026-08-01", "2026-09-01", "2026-09-17T10:56"]
    assert tb._has_ended(kept, "2026-12-21") and not tb._has_ended(kept, "2026-09-25")
    assert not tb._has_ended(["2025-01-10", "2025-07-10", "2026-01-10"], "2026-05-01")
    result = {"register_title": "Access event", "nothing_recorded_after": "2026-09-17"}
    steps = [{"tool": "query_records", "status": "nothing_matched", "result": result}]
    told = sa.an_ended_register_read_as_none("No door events were recorded this week.", steps)
    assert "Access event: 2026-09-17" in told
    for said in ("The log ends on 17 September 2026, so nothing is known since.", "148 events."):
        assert sa.an_ended_register_read_as_none(said, steps) == ""


def test_one_average_is_not_the_average_of_each_day():
    steps = [{"tool": "read_period", "status": "ok", "result": {"value": 48.8}}]
    asked = "give me the daily average for that floor last week as a table"
    denied = "The sensors do not store daily averages; the week's is 48.8 dB."
    assert "every 'day'" in sa.one_figure_for_many_days(asked, denied, steps)
    assert sa.one_figure_for_many_days("What was the average last week?", denied, steps) == ""
    assert sa.one_figure_for_many_days(asked, "Monday 48.1, Tuesday 49.0.", steps) == ""
    read = [*steps, {"tool": "read_over_time", "status": "ok", "result": {}}]
    assert sa.one_figure_for_many_days(asked, denied, read) == ""


def test_a_field_that_no_result_has_is_said_in_words_too():
    said = sa.in_plain_words("There are no `about_hours_above` values for pump_a.", [])
    assert said == "There are no about hours above values for pump_a."


def test_a_sentence_that_lists_tools_is_left_out():
    said = (
        "VOCs are measured by 41 sensors at 21.4 ppb. The assistant can fetch these with read_now for "
        "the current value, read_period for a range, or rank_places for the highest. Ask for a room."
    )
    kept = sa.in_plain_words(said, [])
    assert kept == "VOCs are measured by 41 sensors at 21.4 ppb. Ask for a room."
    alone = "Use read_now or read_period."
    assert "read_" not in sa.in_plain_words(alone, []) and sa.in_plain_words(alone, [])


def test_which_one_is_not_asked_when_every_one_was_read():
    each = [{"place": "Server Room", "floor": "2", "value": 21.0}]
    read = {
        "tool": "read_now",
        "status": "ok",
        "result": {"name_asked": "server room", "each": each},
    }
    ask = "Which server room are you referring to: Floor 2, Floor 4 or Floor 5?"
    assert "every one was read" in sa.asks_which_though_each_was_read(ask, [read])
    told = "They read 21, 22 and 22.6 °C. None is too warm. Do you want one of them?"
    assert sa.asks_which_though_each_was_read(told, [read]) == ""
    assert (
        sa.asks_which_though_each_was_read(ask, [{"tool": "read_now", "status": "ambiguous"}]) == ""
    )


def test_a_place_that_the_descriptions_speak_of_is_not_denied():
    says = "Green roof on the second-floor terrace."
    gone = {"place": "terrace", "mentioned_in": [{"topic": "Sustainability", "says": says}]}
    steps = [{"tool": "read_now", "status": "not_found", "result": gone}]
    denied = "I couldn't find a place named terrace, and no document mentions one."
    assert says in sa.a_mention_left_out(denied, steps)
    told = "No sensor is held for the terrace itself. The green roof there reads 9.4 °C."
    assert sa.a_mention_left_out(told, steps) == ""
    assert sa.a_mention_left_out(denied, [{"tool": "read_now", "status": "not_found"}]) == ""


def test_plain_text_is_returned_as_it_is():
    said = "Room 3.08 is at 21.4 °C, so compare it with Room 3.09."
    assert sa.in_plain_words(said, []) == said


def test_what_nothing_is_recorded_about_is_not_said_to_be_missing():
    """No register lists sockets, and "there is no plug in Room 1.09" was told of that."""

    def looked(text, status, **more):
        return {
            "tool": "find_facility_or_topic",
            "arguments": {"text": text},
            "result": {"status": status, **more},
        }

    steps = [looked("plug", "nothing_matched"), looked("screen", "nothing_matched")]
    told = sa.none_there_though_unrecorded("There is no plug or screen in Room 1.09.", steps)
    assert "not recorded" in told
    for fine in (
        "No plug or screen is recorded for Room 1.09.",
        "There is no record of a plug in Room 1.09.",
        "There are no recorded plugs in Room 1.09.",
        "There is no lift on that side.",
    ):
        assert sa.none_there_though_unrecorded(fine, steps) == "", fine
    # Recorded elsewhere, "none on this floor" is a finding.
    held = [*steps, looked("plug", "ok", facts=[{"label": "Plugs and screens", "on_floor": "2"}])]
    assert sa.none_there_though_unrecorded("There is no plug or screen on floor 3.", held) == ""


def test_what_a_search_found_nothing_like_is_not_said_to_be_missing():
    """A search by meaning always finds something: "prayer room" found the meeting rooms."""

    def searched(found, *more):
        step = {
            "tool": "search_everything",
            "status": "ok",
            "arguments": {"text": "prayer room"},
            "result": {"status": "ok", "found": found},
        }
        return [step, *more]

    none = "There is no prayer room in the building."
    told = sa.none_there_though_unrecorded(none, searched([{"name": "Meeting room"}]))
    assert "not recorded" in told
    # Said by the building itself, it is an answer.
    said = searched([{"name": "Prayer room", "in_place": "No"}])
    assert sa.none_there_though_unrecorded(none, said) == ""
    # Read from a register, what is missing is known to be missing.
    register = {"tool": "query_records", "status": "ok", "result": {"status": "ok", "rows": []}}
    assert sa.none_there_though_unrecorded(none, searched([], register)) == ""
