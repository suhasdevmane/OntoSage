# -*- coding: utf-8 -*-
"""What the re-ask of the third everyday set still got wrong, one test for each cause.

"Which floor has the most free desks right now?" ended in the request's timeout; "which rooms get
stuffy?" was called not recorded beside 280 CO2 sensors; the work orders closed in a month were
counted from those that had also begun in it. (BUG-2009 to BUG-2014.) The building is made up.
"""

import asyncio
import importlib
from datetime import timedelta
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import due
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import full, held, judgement, loop
from orchestrator.services.agent import question_notes as qn
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import tables
from orchestrator.services.agent import toolbox as tb
from tests.test_agent_loop import Model, Tools
from tests.test_agent_loop import call as asks
from tests.test_agent_tables import (  # noqa: F401
    DAY,
    JOBS,
    Log,
    Reader,
    box,
    call,
    fresh_copies,
    graph,
    no_copies,
)
from tests.test_generate_with_tools import (  # noqa: F401
    CALL,
    MESSAGES,
    TOOLS,
    Reply,
    manager,
    transport,
)

pytestmark = pytest.mark.unit

lm = importlib.import_module("orchestrator.llm_manager")


# --- how full ------------------------------------------------------------------------------------


def test_a_room_takes_the_lower_of_its_seats_and_its_capacity():
    assert full.holds({"capacity": 20, "seats": 16}) == 16
    assert full.holds({"capacity": 20}) == 20 and full.holds({}) is None


def test_places_left_are_never_below_none():
    assert full.of_a_room(3, 12) == {
        "recorded_to_hold": 12,
        "places_left": 9,
        "percent_full": 25,
    }
    over = full.of_a_room(15, 12)
    assert over["places_left"] == 0 and over["more_than_it_holds_by"] == 3


def test_a_floor_counts_only_rooms_with_a_recorded_number():
    got = full.of_several([(3.0, 12), (0.0, 8)], without=5)
    assert (got["they_hold"], got["places_left"], got["rooms_without_a_recorded_number"]) == (
        20,
        17,
        5,
    )


def test_a_ranking_of_people_carries_the_places_left(box, monkeypatch):
    """BUG-2009: the count of people alone does not say where there is room."""
    tools = box()

    async def sizes(rooms):
        return {r.iri: {"seats": 12} for r in rooms if r.said == "Room 1.1"}

    monkeypatch.setattr(tools, "_sizes", sizes)
    room = SimpleNamespace(iri="http://example.org/by#Room1.1", said="Room 1.1", floor=1)
    other = SimpleNamespace(iri="http://example.org/by#Room2.1", said="Room 2.1", floor=2)
    result = {"rooms": [{"room": "Room 1.1"}, {"room": "Room 2.1"}]}
    asyncio.run(tools._add_how_full_each(result, [(room, 3.0, 0), (other, 1.0, 0)]))
    assert result["rooms"][0]["places_left"] == 9 and "places_left" not in result["rooms"][1]
    assert result["most_places_left_first"][0]["room"] == "Room 1.1"
    assert result["rooms_with_a_recorded_number"] == 1


def test_a_ranking_says_which_rooms_hold_more_than_they_may(box, monkeypatch):
    """'Are any meeting rooms over their capacity?' was answered from three of them (BUG-2214)."""
    tools = box()

    async def sizes(rooms):
        return {r.iri: {"seats": 4} for r in rooms}

    monkeypatch.setattr(tools, "_sizes", sizes)
    rooms = [SimpleNamespace(iri=str(i), said=f"Room 1.{i}", floor=1) for i in range(8)]
    for people, over in ((3.0, None), (6.0, 8)):
        result = {"rooms": [{"room": "Room 1.0"}]}
        asyncio.run(tools._add_how_full_each(result, [(r, people, 0) for r in rooms]))
        said = result["rooms_with_more_people_than_they_hold"]
        if over:
            assert len(said) == over and said[0]["more_than_it_holds_by"] == 2
        else:
            assert said == "none of the 8 rooms with a recorded number"


def test_no_recorded_number_adds_nothing(box, monkeypatch):
    tools = box()

    async def sizes(rooms):
        return {}

    monkeypatch.setattr(tools, "_sizes", sizes)
    room = SimpleNamespace(iri="x", said="Room 1.1", floor=1)
    result = {"rooms": [{"room": "Room 1.1"}]}
    asyncio.run(tools._add_how_full_each(result, [(room, 3.0, 0)]))
    assert result == {"rooms": [{"room": "Room 1.1"}]}


# --- closed in a period --------------------------------------------------------------------------


def test_the_closed_ones_of_a_period_are_those_closed_in_it(box):
    """BUG-2012: 28 was said to be closed in a month in which 64 were."""
    start, end = str(DAY.date()), str((DAY + timedelta(days=1)).date())
    asked = dict(kind="work order", start=start, end=end)
    got = call(box(events=Log(JOBS)), "query_events", where={"status": "closed"}, **asked)
    assert got["closed_in_the_period"] == 3 and "started_in_the_period" not in got
    every = call(box(events=Log(JOBS)), "query_events", **asked)
    assert "closed_in_the_period" not in every and every["finished_in_the_period"] == 3


def test_called_off_is_not_closed():
    assert tb._means_finished("done") and tb._means_finished("completed")
    assert not tb._means_finished("cancelled") and not tb._means_finished("open")


# --- a name for a table --------------------------------------------------------------------------


def test_a_log_keeps_the_name_the_tool_gives_it():
    assert tables.log_name("arrivals") == "arrivals_log"
    assert tables.log_name("work order") == "work_order_log"


def test_a_register_is_found_by_its_title_as_well():
    book = SimpleNamespace(titles={"AssetStatus": "Asset status record", "Permit": "Permit"})
    assert tables.by_title(book) == {"asset_status_record": "asset_status"}


# --- judged against something ---------------------------------------------------------------------


@pytest.fixture
def recipes(monkeypatch):
    held_ = {
        "noise_comfort": {"quiet_max": 35, "good_max": 45, "acceptable_max": 55, "unit": "dB",
                          "source": "a guide"},
        "illuminance_comfort": {"good_min": 300, "good_max": 750, "unit": "lux", "source": "b"},
    }  # fmt: skip
    monkeypatch.setattr(judgement, "_recipe", lambda name: held_.get(name, {}))


def test_noise_is_judged_by_what_the_room_is_for(recipes):
    """BUG-2014: 41.8 dB was called "higher than typical study environments", from nothing."""
    got = judgement.recommended("noise", "dB", {"value": 41.8})
    assert got["value_is"] == (
        "quiet enough for an office and a lively space, too loud for quiet study"
    )
    assert got["up_to_for_quiet_study"] == 35 and got["source"] == "a guide"


def test_light_has_a_range_and_an_unknown_unit_has_none(recipes):
    got = judgement.recommended("illuminance", "lux", {"value": 182.0})
    assert (got["from"], got["to"], got["value_is"]) == (300, 750, "below it")
    assert judgement.recommended("illuminance", "klx", {"value": 182.0}) is None
    assert judgement.recommended("noise", "%", {"value": 40.0}) is None


def test_the_shipped_recipes_hold_both():
    assert judgement.recommended("noise", "dB", {})["source"]
    assert judgement.recommended("illuminance", "lux", {})["source"]


# --- measured here, and not read ------------------------------------------------------------------

NOT_RECORDED = "The records do not contain any complaint about stuffy rooms."


def test_what_is_measured_is_read_before_it_is_called_not_recorded():
    """BUG-2011."""
    steps = [{"tool": "search_documents", "status": tb.OK, "result": {}}]
    said = sa.objection_to(NOT_RECORDED, steps, "Which rooms get stuffy?", measured={"co2": 280})
    assert "co2 (280 sensors)" in said
    read = [*steps, {"tool": "rank_places", "status": tb.OK, "result": {}}]
    assert not sa.measured_and_not_read(NOT_RECORDED, read, {"co2": 280})
    assert not sa.measured_and_not_read("Room 5.61 is the stuffiest.", steps, {"co2": 280})
    assert not sa.measured_and_not_read(NOT_RECORDED, steps, {})


def _measured(question, monkeypatch, found, reads=None):
    """``held.measured`` over two sensors that read ``reads``, for a word read as ``found``."""
    from orchestrator.services import sensor_binder

    book = SimpleNamespace(
        sensors=lambda specs: [("p1", None), ("p2", None)],
        quantities_of=lambda point: frozenset({reads or found}),
    )

    async def the_map():
        return book

    spec = SimpleNamespace(name=found)
    monkeypatch.setattr(sensor_binder, "detect_quantities", lambda *a, **k: [spec])
    return asyncio.run(held.measured(SimpleNamespace(_map=the_map), question))


def test_the_quantity_of_a_question_is_named_with_its_sensors(monkeypatch):
    assert _measured("Is it warm?", monkeypatch, "temperature") == {"temperature": 2}


def test_a_feeling_is_named_for_what_is_read_there(monkeypatch):
    assert _measured("Is it cold?", monkeypatch, "too_cold", "temperature") == {"temperature": 2}


def test_a_word_for_people_counts_only_when_people_are_meant(monkeypatch):
    asked = "The projector failed. Has anyone logged it?"
    assert _measured(asked, monkeypatch, "occupancy") == {}
    assert _measured("How busy is it?", monkeypatch, "occupancy") == {"occupancy": 2}


def test_the_cause_of_a_smell_has_no_sensor(monkeypatch):
    assert _measured("Why does it smell on this floor?", monkeypatch, "voc") == {}


# --- a cause nobody recorded -----------------------------------------------------------------------


def test_an_open_job_is_not_offered_as_the_cause_of_a_flicker():
    """BUG-2013."""
    asked = "Why is the light flickering in the corridor?"
    said = "A plumbing job is open in Room 1.1 and could be affecting the corridor lighting."
    assert "no record gives" in sa.objection_to(said, [], asked)
    plain = "Nothing recorded explains it. A job is open in Room 1.1; the record gives no link."
    assert not sa.a_cause_nobody_recorded(asked, plain)
    assert not sa.a_cause_nobody_recorded("Why is it warm in here?", said)


# --- told to look, it has to ------------------------------------------------------------------------


class Asked(Model):
    async def __call__(self, messages, tools, force_answer=False, **how):
        got = await super().__call__(messages, tools, force_answer)
        self.seen[-1]["how"] = how
        return got


def test_the_second_time_a_lookup_is_required():
    model = Asked(
        {"content": "I cannot tell which floor that is."},
        {"tool_calls": [asks("rank_places", {"quantity": "occupancy"})]},
        {"content": "Floor 5 has the most."},
    )
    tools = Tools(rank_places={"status": tb.OK})
    out = asyncio.run(
        loop.answer("Which floor has most room?", tools, model, "2026-08-11 10:05", may_ask=False)
    )
    assert [s["how"] for s in model.seen] == [{}, {"must_call": True}, {}]
    assert out["tool_calls"] == 1


def test_a_question_back_is_not_made_into_a_lookup():
    model = Asked({"content": "Which study do you mean?"}, {"content": "Which study do you mean?"})
    asyncio.run(loop.answer("Is it done?", Tools(), model, "2026-08-11 10:05", may_ask=False))
    assert all(not s["how"] for s in model.seen)


def test_a_required_call_is_asked_of_the_provider(transport):
    sent, script = transport
    script.append(Reply(message={"content": "", "tool_calls": [CALL]}))
    asyncio.run(
        manager("openai", {"api_key": "k"}).generate_with_tools(MESSAGES, TOOLS, must_call=True)
    )
    assert sent[0]["json"]["tool_choice"] == "required"


def test_a_provider_that_does_not_know_it_is_asked_without_it(transport):
    sent, script = transport
    script.extend([Reply(status=400, text="unknown tool_choice"), Reply(message={"content": "x"})])
    m = manager("openai", {"api_key": "k"})
    out = asyncio.run(m.generate_with_tools(MESSAGES, TOOLS, must_call=True))
    assert [s["json"]["tool_choice"] for s in sent] == ["required", "auto"]
    assert out["content"] == "x" and m._breaker.failed == 0


# --- the shapes of the questions --------------------------------------------------------------------


def test_the_way_is_asked_with_there_as_well():
    assert qn.asks_the_way("My lecture is in 1.1, how do I get there from the third floor?")
    assert not qn.asks_the_way("How do I get a visitor pass?")


@pytest.mark.parametrize(
    "text, asks",
    [
        ("How far is it from reception to 1.1?", True),
        ("How far is the canteen from the entrance?", True),
        ("How long does it take to walk from the entrance to the top floor?", True),
        ("How long will it take me to get to floor 4 by lift?", True),
        ("How far is the CO2 from the limit?", False),
        ("How far is it off the target?", False),
        ("How far back does the data go?", False),
        ("How long does it take to get to 21 degrees in the morning?", False),
        ("How long does it take to get a fault fixed?", False),
        ("Is there a step-free way to the lecture hall?", True),
        ("What is the quickest way to get to 1.1?", True),
        ("Is there a way to dim the lights?", False),
        ("Is there a way to see which rooms are hardly used?", False),
        ("What is the best way to get a permit?", False),
    ],
)
def test_a_distance_is_asked_of_the_walking_times(text, asks):
    """ "How far is it from reception to 5.16?" was said not to be recorded."""
    assert qn.asks_the_way(text) is asks


def test_what_gets_stuffy_in_the_afternoon_is_a_habit():
    assert qn.asks_what_is_usual("Which rooms get stuffy in the afternoon?")
    assert not qn.asks_what_is_usual("Did it get stuffy yesterday afternoon?")


@pytest.mark.parametrize(
    "asked, holds",
    [
        ("Is it safe to use the lift at the moment?", "never say that it is"),
        ("Which rooms keep having the same fault?", "query_tables"),
        ("Which contractors are on site this week?", "permits"),
    ],
)
def test_a_question_carries_what_its_answer_must_not_claim(asked, holds):
    assert holds in qn.cautions(asked)


def test_a_due_thing_is_found_by_its_plural():
    assert due._is_about(["pump"], "AEP-008 Chiller Pump 1")
    assert not due._is_about(["pump"], "Goods entrance roller shutter")


# --- time ---------------------------------------------------------------------------------------------


def test_the_lane_asked_after_the_loop_has_a_limit(monkeypatch):
    """BUG-2010: it waited five minutes for one model call and the person got nothing."""
    monkeypatch.setattr(fa, "enabled", lambda: True)
    assert fa.lane_limit_s("deliberate") and fa.lane_limit_s("sparql") is None
    assert fa.lane_limit_s("general_guidance") and fa.lane_limit_s("general_knowledge")
    # Once the loop has been asked, the lanes after it share what is left of one turn.
    spent = [{"lane": "agent_first", "duration_ms": 90_000}]
    bus = {fa.RESULT_KEY: {"ran": True}, "lane_outcomes": spent}
    left = fa.lane_limit_s("sparql", bus)
    assert 60 < left < fa._TURN_LIMIT_S - 90
    spent.append({"lane": "sparql", "duration_ms": 400_000})
    assert fa.lane_limit_s("recommend", bus) == fa._LEAST_S
    assert fa.lane_limit_s("response", bus) is None
    monkeypatch.setattr(fa, "enabled", lambda: False)
    assert fa.lane_limit_s("deliberate") is None


# --- a walk between two floors --------------------------------------------------------------------


ROUTES = [
    SimpleNamespace(fields={"fromFloor": "1", "toFloor": "2", "walkingMinutes": "3"}),
    SimpleNamespace(fields={"fromFloor": "2", "toFloor": "3", "walkingMinutes": "9"}),
]


@pytest.mark.parametrize(
    "where",
    [
        {"fromFloor": "2", "toFloor": "1"},
        {"fromFloor": "Room 1.1", "toFloor": "the second floor"},
        {"fromFloor": 1, "toFloor": "floor 2"},
    ],
)
def test_a_walk_is_found_whichever_way_it_is_asked(box, where):
    got = asyncio.run(box()._between_floors(where, ROUTES))
    assert got == {"fromFloor": "1", "toFloor": "2"}


def test_other_conditions_are_left_alone(box):
    where = {"status": "open", "toFloor": "nowhere"}
    assert asyncio.run(box()._between_floors(where, ROUTES)) == where


@pytest.mark.parametrize(
    "asked, ends",
    [
        (
            "My lecture is in 0.01, how do I get there from the third floor?",
            ("0.01", "third floor"),
        ),
        ("How do I get to room 3.15 from the main entrance?", ("0", "3.15")),
    ],
)
def test_the_two_ends_of_a_walk_are_read_from_the_question(asked, ends):
    [(lifts, about), (tool, given)] = fa.lookups_known(asked, [])
    assert (lifts, about) == ("what_is_wrong_now", {"about": "lift"})
    assert tool == "query_records"
    assert given["where"] == {"fromFloor": ends[0], "toFloor": ends[1]}


@pytest.mark.parametrize(
    "asked, tool",
    [
        ("Which rooms keep having the same fault?", "query_tables"),
        ("Are there any recurring problems in the building?", "query_tables"),
        ("Which floor is the least efficient for its size?", "rank_places"),
        ("Rank the floors by energy per square metre", "rank_places"),
    ],
)
def test_a_count_or_a_ranking_is_made_before_the_model_is_asked(asked, tool):
    assert [name for name, _given in fa.lookups_known(asked, [])] == [tool]


@pytest.mark.parametrize(
    "asked",
    [
        "Why does the sensor in room 5.12 keep failing?",
        "Which floor used the most water for its size?",
        "Which floor was the most efficient for its size last month?",  # the model sets the dates
        "Which rooms on the floor are the most efficient?",
    ],
)
def test_and_not_for_a_question_about_something_else(asked):
    assert fa.lookups_known(asked, []) == []


def test_a_remark_under_a_list_is_not_a_refusal():
    from orchestrator.services.agent import loop

    listed = "Two rooms had it.\n\n- Room 1.1: 4 jobs\n- Room 1.2: 3 jobs\n\nThe log does not specify why."
    assert not loop._says_not_recorded(listed)
    assert loop._says_not_recorded("The log does not specify which rooms.\n\n- Room 1.1")


# --- what set D found -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "asked, tool",
    [
        ("I feel unwell, is there somewhere I can lie down?", "find_facility_or_topic"),
        ("What equipment will need replacing in the next two years?", "what_is_due"),
        ("Are the emergency lights being tested?", "what_is_due"),
        ("How many people are allowed in the building at once?", "about_this_building"),
        ("What is the capacity of the building?", "about_this_building"),
        ("How far apart in time are the CO2 readings?", "what_is_measured"),
    ],
)
def test_the_first_lookup_is_known_from_the_question(asked, tool):
    assert fa.lookups_known(asked, [])[0][0] == tool


@pytest.mark.parametrize(
    "asked",
    [
        "How many people are in the building?",
        "Is the air in room 2.01 checked?",
        "How many people are allowed in room 2.01?",
        "Which batteries need replacing?",
    ],
)
def test_and_left_to_the_model_otherwise(asked):
    known = [t for t, _ in fa.lookups_known(asked, [])]
    assert not {"about_this_building", "find_record", "what_is_due"} & set(known)


def test_how_long_a_thing_will_last_is_worked_out_from_its_survey():
    from orchestrator.services.agent import due

    def row(name, years, note=""):
        fields = {
            "coveredScope": name,
            "remainingLifeYears": years,
            "effectiveFrom": "2026-07-02",
            "note": note,
        }
        return SimpleNamespace(id=name, label="", fields=fields)

    rows = [row("Boiler 1", "0", "beyond repair"), row("Lift", "2.5"), row("Roof", "14")]
    rows.append(SimpleNamespace(id="x", label="", fields={"effectiveFrom": "2026-07-02"}))
    book = SimpleNamespace(rows={"Survey": rows}, titles={"Survey": "Condition survey"})
    got = due._worn_out(book, "2028-12-31")
    assert [g["what"] for g in got] == ["Boiler 1", "Lift"]
    assert got[0]["note"] == "beyond repair" and got[1]["expected_to_last_until"] == "2028-12-31"


A_LOG = (
    ["place", "trade", "status", "finished"],
    [
        {"place": "a", "trade": "fabric", "status": "open", "finished": 0},
        {"place": "b", "trade": "fabric", "status": "assigned", "finished": 0},
        {"place": "c", "trade": "hvac", "status": "done", "finished": 1},
    ],
)


@pytest.mark.parametrize(
    "asked, sql, said",
    [
        ("Which trade has the biggest backlog?", "SELECT trade, COUNT(*) FROM j GROUP BY trade", "1 of the 3"),
        ("Which jobs are open?", "SELECT place FROM j WHERE status = 'open'", "1 'assigned'"),
        ("Which jobs are open?", "SELECT place FROM j WHERE finished = 0", ""),
        ("Which jobs are open?", "SELECT status, COUNT(*) FROM j GROUP BY status", ""),
        ("Which jobs are done?", "SELECT place FROM j WHERE status = 'done'", ""),
        ("Which trade has most jobs?", "SELECT trade, COUNT(*) FROM j GROUP BY trade", ""),
    ],
)  # fmt: skip
def test_what_is_outstanding_is_not_counted_with_what_is_done(asked, sql, said):
    from orchestrator.services.agent import tables

    why = tables.finished_too(sql, {"j": A_LOG}, asked)
    assert said in why if said else why == ""


def test_an_empty_room_is_no_stuck_sensor():
    from datetime import datetime, timedelta

    from orchestrator.services.anomaly.detectors import stuck

    began = datetime(2026, 12, 1)
    busy = [(began + timedelta(minutes=10 * i), float(3 + i % 9)) for i in range(600)]
    empty = [(busy[-1][0] + timedelta(minutes=10 * i), 0.0) for i in range(1, 300)]
    assert stuck(busy + empty, "u", "occupancy") == []
    held_at_five = [(t, 5.0) for t, _ in empty]
    assert stuck(busy + held_at_five, "u", "occupancy")
    # A small room holds nought, one or two, and its flag nought or one (BUG-2062).
    few = [(t, float(1 + i % 2)) for i, (t, _) in enumerate(busy)]
    assert stuck(few + empty, "u", "occupancy_status") == []
    assert stuck(few + [(t, 3.0) for t, _ in empty], "u", "occupancy")


def test_a_usual_figure_is_not_said_to_be_missing_before_it_is_worked_out():
    said = "The data do not contain a usual weekend energy figure for any floor."
    assert "what_is_usual" in sa.measured_and_not_read(said, [{"tool": "rank_places"}], {})
    assert sa.measured_and_not_read(said, [{"tool": "what_is_usual"}], {}) == ""


def test_when_do_they_end_names_no_period():
    from orchestrator.services.agent import toolbox as tb

    def says_when(q):
        return bool(tb._SAYS_WHEN_RE.search(tb._ASKS_WHEN_RE.sub(" ", q)))

    assert not says_when("Which suppliers do we have contracts with, and when do they end?")
    assert says_when("Which contracts end next year, and when do they end?")


def test_a_name_is_found_with_another_ending_and_no_other_thing_is():
    from orchestrator.services.agent import registers as reg

    def record(name):
        return reg.Record(iri=f"x#{len(name)}", label=name, register="Asset")

    book = reg.Registers.__new__(reg.Registers)
    book.rows = {"Asset": [record("Emergency lighting"), record("Gas boiler")]}
    assert [r.label for r, _ in book.find("emergency lights")] == ["Emergency lighting"]
    assert book.find("biomass heater") == []


def test_what_wears_out_is_only_what_was_asked_about():
    row = SimpleNamespace(
        id="1", label="", fields={"coveredScope": "Generator", "remainingLifeYears": "0", "effectiveFrom": "2026-07-02"}
    )  # fmt: skip
    book = SimpleNamespace(rows={"Survey": [row]}, titles={})
    assert due._worn_out(book, "2027-01-01", ["emergency", "light"]) == []
    assert due._worn_out(book, "2027-01-01", ["equipment"]) and due._worn_out(book, "2027-01-01")
