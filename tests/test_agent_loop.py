"""The second attempt's loop stops within its limits and says how it ended.

Plan of 24 December 2026, W2. The model is scripted and the tools are fakes: nothing here
reaches a provider, a graph or a store.
"""

import asyncio
import importlib
import json
from typing import Any, Dict, List

import pytest

from orchestrator.services.agent import loop
from orchestrator.services.agent import toolbox as tb

pytestmark = pytest.mark.unit


def run(coro):
    return asyncio.run(coro)


def call(name: str, arguments: Any, call_id: str = "c1") -> Dict[str, Any]:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "function": {"name": name, "arguments": raw}}


class Model:
    """Replies in order; an Exception in the script is raised instead of returned."""

    def __init__(self, *script):
        self.script, self.seen = list(script), []

    async def __call__(self, messages, tools, force_answer=False, **_):
        self.seen.append({"messages": len(messages), "force": force_answer, "tools": len(tools)})
        step = self.script.pop(0) if self.script else {"content": "", "tool_calls": []}
        if isinstance(step, Exception):
            raise step
        return {"finish_reason": "stop", "content": "", "tool_calls": [], **step}


class Tools:
    """Records each call; answers from a table of name -> result."""

    def __init__(self, **results):
        self.results, self.calls = results, []

    async def call(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        self.calls.append((name, arguments))
        return self.results.get(name, {"status": tb.NOTHING_MATCHED})


POINTS = {"status": tb.OK, "points": [{"uuid": "bbbbbbbb-0000"}]}
LATEST = {"status": tb.OK, "latest": [{"uuid": "bbbbbbbb-0000", "value": 22.25}]}


def test_tools_are_called_until_the_model_answers():
    model = Model(
        {"tool_calls": [call("find_record", {"name": "Room 7.31"})]},
        {"tool_calls": [call("read_now", {"points": [{"uuid": "bbbbbbbb-0000"}]})]},
        {"content": "It is 22.25 °C in Room 7.31, read at 10:00."},
    )
    tools = Tools(find_record=POINTS, read_now=LATEST)
    out = run(loop.answer("How warm is Room 7.31 now?", tools, model, "2026-08-11 10:05"))
    assert (out["outcome"], out["tool_calls"], out["model_calls"]) == (loop.ANSWERED, 2, 3)
    assert out["answer"].startswith("It is 22.25")
    assert [s["status"] for s in out["steps"]] == [tb.OK, tb.OK]
    assert out["established"] == {
        "found": True,
        "nothing": None,
        "lookups_ran": 2,
        "refused": False,
        "asks_which": False,
    }
    assert [name for name, _ in tools.calls] == ["find_record", "read_now"]


def test_the_question_carries_the_buildings_time_and_what_was_already_found():
    seen = []

    async def model(messages, tools, force_answer=False, **_):
        seen.extend(messages)
        return {"content": "Nothing to add.", "tool_calls": [], "finish_reason": "stop"}

    run(
        loop.answer(
            "And the humidity?",
            Tools(),
            model,
            "2026-08-11 10:05",
            context="Room 7.31 is in the building model.",
        )
    )
    assert seen[0]["role"] == "system" and "status" in seen[0]["content"]
    assert "2026-08-11 10:05" in seen[1]["content"]
    assert "Room 7.31 is in the building model." in seen[1]["content"]
    assert seen[1]["content"].endswith("Question: And the humidity?")


def test_nothing_is_said_not_to_be_recorded_before_it_is_looked_for():
    """BUG-1933: with nothing looked up the turn went to a lane, for 19 to 66 s."""
    script = (
        {"content": "The building's records do not say who tests the doors."},
        {"tool_calls": [call("find_record", {"name": "door test"})]},
        {"content": "Room 7.31's door is tested by the estates team."},
    )
    out = run(loop.answer("Who tests the doors?", Tools(find_record=POINTS), Model(*script), "x"))
    assert (out["tool_calls"], out["established"]["found"]) == (1, True)
    # A question back is an answer to a question that names no place.
    asks = Model({"content": "Which door do you mean? There are several."})
    assert run(loop.answer("Is this door safe?", Tools(), asks, "x"))["model_calls"] == 1


def _wrong_until(said):
    """A check that refuses an answer until it says ``said``."""
    return lambda text, steps: "" if said in text else "it states 25 µg/m³, which no result gives"


def test_an_answer_that_fails_the_check_is_corrected_once_and_judged_again():
    """BUG-1852: one unsupported figure cost the whole answer, and the lane then took 99 to 173 s."""
    read = {"tool_calls": [call("read_now", {"place": "Room 7.31"})]}
    model = Model(read, {"content": "It is above the 25 µg/m³ limit."}, {"content": "It is 22.25."})
    tools = Tools(read_now=LATEST)
    out = run(loop.answer("q?", tools, model, "now", check=_wrong_until("22.25")))
    assert (out["outcome"], out["answer"]) == (loop.ANSWERED, "It is 22.25.")
    assert "25 µg/m³" in out["told_to_correct"] and out["model_calls"] == 3

    # It may look something up to correct itself. A figure still loose is asked to be left out,
    # once more and not until it passes (BUG-1999).
    compare = {"tool_calls": [call("compare", {"quantity": "temperature"})]}
    model = Model(read, {"content": "0.97 more."}, compare, {"content": "still 0.97 more."})
    out = run(loop.answer("q?", tools, model, "now", check=_wrong_until("22.25")))
    assert out["answer"] == "still 0.97 more." and out["model_calls"] == 5


def test_a_correction_that_fails_leaves_the_first_answer_to_be_judged():
    read = {"tool_calls": [call("read_now", {"place": "Room 7.31"})]}
    for second in (RuntimeError("HTTP 500"), {"content": ""}):
        model = Model(read, {"content": "It is 25."}, second, second)
        out = run(loop.answer("q?", Tools(read_now=LATEST), model, "now", check=_wrong_until("x")))
        assert (out["outcome"], out["answer"]) == (loop.ANSWERED, "It is 25.")


def test_an_answer_that_passes_the_check_costs_no_further_call():
    read = {"tool_calls": [call("read_now", {"place": "Room 7.31"})]}
    model = Model(read, {"content": "It is 22.25."})
    out = run(loop.answer("q?", Tools(read_now=LATEST), model, "now", check=lambda t, s: ""))
    assert out["model_calls"] == 2 and out["told_to_correct"] == ""


def test_the_same_call_twice_is_not_run_twice():
    same = call("read_now", {"quantity": "temperature", "place": "Room  7.31"})
    again = call("read_now", {"place": "Room 7.31", "quantity": "temperature"}, "c2")
    model = Model({"tool_calls": [same]}, {"tool_calls": [again]}, {"content": "Done."})
    tools = Tools(read_now=LATEST)
    out = run(loop.answer("q", tools, model, "now"))
    assert len(tools.calls) == 1  # canonical arguments: order and spacing do not make a new call
    assert out["steps"][1]["status"] == tb.FAILED
    assert "already made" in out["steps"][1]["result"]["error"]


def test_a_model_that_keeps_asking_for_what_it_has_is_asked_for_its_answer():
    """One ranking was asked for five times, with an empty floor and without, until time ran out."""
    same = [{"of": "floors", "floor": ""}, {"of": "floors"}, {"of": "floors", "floor": ""}]
    model = Model(
        *({"tool_calls": [call("rank_places", a)]} for a in same), {"content": "Floor 4 used most."}
    )
    tools = Tools(rank_places=LATEST)
    out = run(loop.answer("Which floor used most?", tools, model, "now"))
    assert len(tools.calls) == 1 and [s["force"] for s in model.seen] == [False] * 3 + [True]
    assert out["outcome"] == loop.ANSWERED and out["answer"].startswith("Floor 4")


def test_the_last_call_there_is_time_for_is_the_answer(monkeypatch):
    clock = {"now": 0.0}
    monkeypatch.setattr(loop.time, "monotonic", lambda: clock["now"])
    script = Model(
        {"tool_calls": [call("find_record", {"name": "a"})]}, {"content": "It is 22.25 °C."}
    )

    async def slow(*args, **kwargs):
        clock["now"] += 40.0
        return await script(*args, **kwargs)

    out = run(loop.answer("How warm?", Tools(find_record=LATEST), slow, "now", time_limit_s=90))
    assert [s["force"] for s in script.seen] == [False, True]
    assert out["outcome"] == loop.ANSWERED


def test_at_the_call_limit_the_model_must_answer_from_what_it_holds():
    script = [{"tool_calls": [call("find_places", {"name_or_kind": f"r{i}"})]} for i in range(3)]
    model = Model(*script, {"content": "From what I found: two rooms."})
    out = run(loop.answer("q", Tools(), model, "now", max_tool_calls=3))
    assert out["outcome"] == loop.ANSWERED and out["hit_call_limit"]
    assert [s["force"] for s in model.seen] == [False, False, False, True]


def test_calls_asked_for_together_are_finished_up_to_a_few_beyond_the_limit():
    """Three floors of five were read, because the other two stood past the sixth call."""
    many = [call("find_places", {"name_or_kind": f"r{i}"}, f"c{i}") for i in range(9)]
    model = Model({"tool_calls": many}, {"content": "Enough."})
    tools = Tools()
    out = run(loop.answer("q", tools, model, "now", max_tool_calls=3))
    assert len(tools.calls) == 3 + loop.MORE_AT_ONCE
    beyond = [s for s in out["steps"] if "call limit" in str(s["result"].get("error"))]
    assert len(beyond) == 2 and model.seen[-1]["force"]  # and then it must answer


def test_a_call_asked_for_after_the_limit_is_not_run():
    script = [{"tool_calls": [call("find_places", {"name_or_kind": f"r{i}"})]} for i in range(4)]
    tools = Tools()
    run(loop.answer("q", tools, Model(*script, {"content": "Enough."}), "now", max_tool_calls=3))
    assert len(tools.calls) == 3


def test_arguments_that_are_not_json_are_an_unreadable_call():
    model = Model({"tool_calls": [call("find_places", "{not json")]}, {"content": "ok"})
    tools = Tools()
    out = run(loop.answer("q", tools, model, "now"))
    assert tools.calls == [] and out["steps"][0]["status"] == tb.BAD_ARGUMENTS


def test_a_provider_failure_after_lookups_gets_one_answer_without_tools():
    model = Model(
        {"tool_calls": [call("find_record", {"place": "Room 7.31", "quantity": "co2"})]},
        RuntimeError("HTTP 500"),
        {"content": "Room 7.31 has one CO2 point."},
    )
    out = run(loop.answer("q", Tools(find_record=POINTS), model, "now"))
    assert out["outcome"] == loop.ANSWERED and out["answer"].startswith("Room 7.31")
    assert model.seen[-1]["force"] is True and "HTTP 500" in out["error"]


def test_a_provider_that_fails_before_any_lookup_gives_no_answer_and_says_why():
    out = run(loop.answer("q", Tools(), Model(RuntimeError("gateway down")), "now"))
    assert (out["outcome"], out["answer"], out["tool_calls"]) == (loop.PROVIDER_FAILED, "", 0)
    assert "gateway down" in out["error"]
    assert out["established"]["lookups_ran"] == 0


def test_an_empty_reply_is_no_answer_not_an_answer():
    out = run(loop.answer("q", Tools(), Model({"content": "  "}), "now"))
    assert out["outcome"] == loop.NO_ANSWER and "empty answer" in out["error"]


def test_the_time_cap_ends_the_loop_before_another_model_call():
    model = Model({"content": "never asked"})
    out = run(loop.answer("q", Tools(), model, "now", time_limit_s=-1))
    assert out["outcome"] == loop.TIME_LIMIT and model.seen == []


@pytest.mark.parametrize(
    "statuses, expected",
    [
        ([tb.NOT_FOUND, tb.OK], {"found": True, "nothing": None, "lookups_ran": 2}),
        ([tb.NOTHING_MATCHED, tb.NOT_FOUND], {"found": False, "nothing": tb.NOT_FOUND}),
        ([tb.NOT_FOUND, tb.NO_ROWS], {"found": False, "nothing": tb.NO_ROWS}),
        ([tb.NOTHING_MATCHED, tb.FAILED], {"found": False, "nothing": tb.NOTHING_MATCHED}),
        # Lookups that did not run establish nothing about the building.
        ([tb.FAILED, tb.BAD_ARGUMENTS], {"found": False, "nothing": None, "lookups_ran": 0}),
        ([], {"found": False, "nothing": None, "lookups_ran": 0}),
        # A policy refusal outranks a nothing found beside it, and is flagged beside a find.
        (
            [tb.NOT_FOUND, tb.NOT_PERMITTED],
            {"found": False, "nothing": tb.NOT_PERMITTED, "refused": True},
        ),
        ([tb.OK, tb.NOT_PERMITTED], {"found": True, "refused": True}),
        ([tb.OK], {"found": True, "refused": False}),
    ],
)
def test_what_the_lookups_establish_is_read_from_their_statuses(statuses, expected):
    got = loop.established([{"status": s} for s in statuses])
    assert {k: got[k] for k in expected} == expected


def test_what_was_searched_is_one_line_a_step():
    steps: List[Dict[str, Any]] = [
        {"tool": "find_record", "arguments": {"name": "north gate"}, "status": "ok"},
        {"tool": "read_now", "arguments": {"place": "Room 7.31"}, "status": "no_rows_in_window"},
    ]
    assert loop.searched(steps) == [
        'find_record(name="north gate"): ok',
        'read_now(place="Room 7.31"): no_rows_in_window',
    ]


def test_the_prompt_names_every_status_a_tool_can_return():
    for status in tb.STATUSES:
        assert f'"{status}"' in loop.SYSTEM_PROMPT


# --- the lookup the answer rests on decides (BUG-1763) -----------------------------------------


def step(tool, status):
    return {"tool": tool, "status": status}


def test_locating_a_room_is_not_finding_its_temperature():
    steps = [step("find_places", tb.OK), step("read_period", tb.NO_ROWS)]
    got = loop.established(steps, "There are no readings for Room 7.31 in that period.")
    assert (got["found"], got["nothing"]) == (False, tb.NO_ROWS)


def test_a_refusal_after_a_find_follows_its_last_lookup():
    steps = [step("find_record", tb.OK), step("read_now", tb.NOTHING_MATCHED)]
    refusal = loop.established(steps, "I couldn't find a radon sensor in Room 7.31.")
    assert (refusal["found"], refusal["nothing"]) == (False, tb.NOTHING_MATCHED)
    answer = loop.established(steps, "The turnstile was last tested on 12 August 2026.")
    assert answer["found"] is True


def test_a_decline_after_a_find_is_neither_an_answer_nor_a_proved_absence():
    """The room was found and its floor area is no field of it: the lane has the floor plans."""
    got = loop.established(
        [step("find_places", tb.OK)], "I couldn't find a floor area for Room 7.31."
    )
    assert (got["found"], got["nothing"]) == (False, None)


def test_a_list_of_places_is_an_answer_when_places_were_asked_for():
    assert loop.established([step("find_places", tb.OK)], "Two rooms.")["found"] is True


def test_ending_on_an_ambiguous_name_is_recorded_as_asking_which():
    got = loop.established([step("read_now", tb.AMBIGUOUS)], "Which fire exit do you mean?")
    assert got["asks_which"] is True and got["found"] is False and got["lookups_ran"] == 0


# --- the conversation, and an empty answer ------------------------------------------------------


def test_earlier_turns_are_given_without_their_footers_and_the_oldest_dropped():
    seen = []

    async def model(messages, tools, force_answer=False, **_):
        seen.append(list(messages))
        return {"content": "45 %.", "tool_calls": [], "finish_reason": "stop"}

    history = [{"role": "user", "content": f"old {i}"} for i in range(9)] + [
        {"role": "assistant", "content": "It is 22 °C.\n\n---\n**You might also ask:** x"},
        {"role": "tool", "content": "never shown"},
    ]
    run(loop.answer("And the humidity there?", Tools(), model, "now", history=history))
    first = seen[0]
    said = [m["content"] for m in first[1:-1]]
    assert len(said) == loop.HISTORY_TURNS and said[-1] == "It is 22 °C."
    assert "old 0" not in said and first[-1]["content"].endswith("And the humidity there?")


def test_an_empty_answer_after_lookups_is_asked_for_once_more():
    """BUG-1764: at the call limit the model sometimes returned a tool call and no words."""
    model = Model(
        {"tool_calls": [call("read_now", {"place": "Room 7.31"})]},
        {"content": ""},
        {"content": "It is 22.25 °C."},
    )
    out = run(loop.answer("q", Tools(read_now=LATEST), model, "now"))
    assert out["outcome"] == loop.ANSWERED and out["answer"] == "It is 22.25 °C."
    assert model.seen[-1]["force"] is True


def test_a_time_is_shown_to_the_model_without_its_seconds():
    """ "12:28:32" was written as "12:28 32"."""
    shown = loop.for_the_model({"at": "2026-08-11 12:28:32", "to": "2026-08-12T00:00:00", "n": 5})
    assert '"2026-08-11 12:28"' in shown and '"2026-08-12T00:00"' in shown and "5" in shown


def test_keys_kept_for_the_evidence_record_are_not_shown_to_the_model():
    assert "_series" not in loop.for_the_model({"status": "ok", "_series": ["store"]})


def test_a_call_the_provider_could_not_parse_is_written_again_after_being_told():
    """BUG-1773: the same messages at temperature 0 write the same broken call again."""
    lm = importlib.import_module("orchestrator.llm_manager")
    seen = []
    script = [
        {"tool_calls": [call("find_record", {"name": "Reader fault"})]},
        lm.MalformedToolCallError("unexpected end of JSON input"),
        {"tool_calls": [call("read_now", {"place": "Room 7.31", "quantity": "co2"}, "c2")]},
        {"content": "It is 612 ppm."},
    ]

    freedom = []

    async def model(messages, tools, force_answer=False, temperature=0.0, **_):
        seen.append([dict(m) for m in messages])
        freedom.append(temperature)
        step = script.pop(0)
        if isinstance(step, Exception):
            raise step
        return {"content": "", "tool_calls": [], "finish_reason": "stop", **step}

    out = run(loop.answer("q", Tools(), model, "now"))
    assert out["outcome"] == loop.ANSWERED and out["answer"] == "It is 612 ppm."
    assert "could not be read" in seen[2][-1]["content"]
    # Asked again exactly as before it can repeat one token to the limit (BUG-1892).
    assert freedom == [0.0, 0.0, loop._AGAIN_TEMPERATURE, 0.0]
    assert out["tool_calls"] == 2  # the unreadable call is not counted as a lookup


@pytest.mark.parametrize(
    "again, answer",
    [
        ({"tool_calls": [call("read_now", {"place": "Room 7.31", "quantity": "co2"}, "c2")]},
         "It is 612 ppm."),
        ({"content": "There is no such reading."}, "There is no such reading."),
        ({"content": '```json\n{"place": "Floor 2"}\n```'}, ""),
    ],
)  # fmt: skip
def test_a_calls_arguments_written_as_text_are_not_an_answer(again, answer):
    """'{"place":"Floor 2","quantity":"occupancy"}' was sent to a person."""
    looked = {"tool_calls": [call("read_now", {"place": "Room 7.30", "quantity": "co2"})]}
    model = Model(
        looked, {"content": '{"place":"Floor 2","quantity":"occupancy"}'}, again,
        {"content": "It is 612 ppm."} if "tool_calls" in again else {"content": ""},
    )  # fmt: skip
    out = run(loop.answer("Is energy wasted in unused rooms?", Tools(), model, "now"))
    assert out["answer"] == answer and "{" not in out["answer"]


def test_an_answer_after_a_call_that_did_not_run_is_sent_back_once():
    """BUG-1788: one unreadable call and the model answered, so the lane had to."""

    class Fussy(Tools):
        async def call(self, name, arguments):
            if name == "query_records" and "date_from" in arguments:
                return {"status": tb.BAD_ARGUMENTS, "error": "this register holds no dates"}
            return await super().call(name, arguments)

    dated = {"register": "provisions", "date_from": "2026-01-01"}
    model = Model(
        {"tool_calls": [call("query_records", dated)]},
        {"content": "I could not find any."},
        {"tool_calls": [call("query_records", {"register": "provisions"}, "c2")]},
        {"content": "Four."},
    )
    four = {"status": tb.OK, "matched": 4}
    out = run(loop.answer("q", Fussy(query_records=four), model, "now"))
    assert out["answer"] == "Four." and out["established"]["found"] is True

    stubborn = Model(
        {"tool_calls": [call("query_records", dated)]},
        {"content": "None."},
        {"content": "None."},
    )
    out = run(loop.answer("q", Fussy(), stubborn, "now"))
    assert out["model_calls"] == 3 and out["established"]["lookups_ran"] == 0


def test_what_a_turn_was_about_is_carried_to_the_next_as_data():
    """BUG-1775: given only the earlier text, "there" became the whole building, now."""
    period = {
        "place": "Room 7.31",
        "quantity": "noise",
        "start": "2026-08-11T09:00",
        "end": "2026-08-11T12:00",
    }
    model = Model(
        {"tool_calls": [call("find_places", {"text": "Room 7.31"})]},
        {"tool_calls": [call("read_period", period, "c2")]},
        {"content": "48 dB on average."},
    )
    first = run(loop.answer("q", Tools(read_period={"status": tb.OK}), model, "now"))
    assert first["focus"] == [{"tool": "read_period", "arguments": period}]

    seen = []

    async def second(messages, tools, force_answer=False, **_):
        seen.extend(messages)
        return {"content": "Which one?", "tool_calls": [], "finish_reason": "stop"}

    out = run(
        loop.answer("And the humidity?", Tools(), second, "now", earlier_focus=first["focus"])
    )
    asked = seen[-1]["content"]
    assert "Room 7.31" in asked and "2026-08-11T09:00" in asked
    assert asked.endswith("Question: And the humidity?")
    assert out["focus"] == first["focus"]  # a turn that looked nothing up keeps the subject


def test_a_failed_lookup_is_not_what_the_turn_was_about():
    step = {"tool": "read_now", "arguments": {"place": "x"}, "status": tb.FAILED}
    assert loop.focus([step]) == []


def test_reading_one_room_after_another_is_told_of_the_one_call_that_reads_them_all():
    def read(place, quantity="temperature"):
        return {"tool_calls": [call("read_period", {"place": place, "quantity": quantity})]}

    class Sees(Model):
        async def __call__(self, messages, tools, force_answer=False, **_):
            self.last = messages[-1].get("content") or ""
            self.tips = getattr(self, "tips", []) + ["give the floor as the place" in self.last]
            return await super().__call__(messages, tools, force_answer)

    model = Sees(read("Room 1"), read("Room 2"), read("Room 2", "humidity"), {"content": "Done."})
    run(loop.answer("Which rooms were warm?", Tools(read_period=LATEST), model, "2026-08-11"))
    assert model.tips == [False, False, True, False]


def test_lookups_known_beforehand_are_made_before_the_model_is_asked():
    """BUG-1905: "Why?" was answered with no lookup in one run of three."""
    seen = []

    async def model(messages, tools, force_answer=False, **_):
        seen.append(list(messages))
        return {"content": "It is 22.25 °C.", "tool_calls": [], "finish_reason": "stop"}

    tools = Tools(read_now=LATEST, find_record=POINTS)
    begin = [("find_record", {"name": "Room 7.31"}), ("read_now", {"place": "Room  7.31"})]
    out = run(loop.answer("Why?", tools, model, "2026-08-11 10:05", begin_with=begin))
    assert (out["outcome"], out["tool_calls"], out["model_calls"]) == (loop.ANSWERED, 2, 1)
    assert [name for name, _ in tools.calls] == ["find_record", "read_now"]
    asked, *results = seen[0][-3:]
    assert [c["function"]["name"] for c in asked["tool_calls"]] == ["find_record", "read_now"]
    assert [r["tool_call_id"] for r in results] == [c["id"] for c in asked["tool_calls"]]
    assert "22.25" in results[1]["content"]
    assert out["focus"][-1] == {"tool": "read_now", "arguments": {"place": "Room 7.31"}}


def test_the_model_does_not_make_a_lookup_again_that_was_begun_for_it():
    again = {"tool_calls": [call("read_now", {"place": "Room 7.31"})]}
    model, tools = Model(again, {"content": "It is 22.25 °C."}), Tools(read_now=LATEST)
    begin = [("read_now", {"place": "Room 7.31"})]
    out = run(loop.answer("Why?", tools, model, "2026-08-11 10:05", begin_with=begin))
    assert len(tools.calls) == 1
    assert "already made" in out["steps"][1]["result"]["error"]


def test_not_recorded_is_not_said_before_it_was_looked_for():
    """BUG-1907: the cost of a repair was refused from the list of faults, unlooked for."""
    begin = [("read_now", {"place": "Room 7.31"})]
    refused = {"content": "I could not find any repair costs in the records."}
    look = {"tool_calls": [call("find_record", {"name": "repair"})]}
    model = Model(refused, look, {"content": "The repair is committed at 14800."})
    tools = Tools(read_now=LATEST, find_record={"status": tb.OK, "committed": 14800})
    out = run(loop.answer("What will it cost?", tools, model, "2026-08-11", begin_with=begin))
    assert out["answer"].endswith("14800.") and [n for n, _ in tools.calls] == [
        "read_now", "find_record",
    ]  # fmt: skip
    # Said again after being told, it stands: once is enough.
    twice = Model(refused, refused)
    out = run(loop.answer("What will it cost?", Tools(), twice, "2026-08-11", begin_with=begin))
    assert out["model_calls"] == 2 and out["answer"] == refused["content"]


def test_the_lookups_begun_leave_the_model_one_of_its_own():
    model, tools = Model({"content": "Nothing."}), Tools()
    begin = [("find_record", {"name": str(i)}) for i in range(9)]
    run(loop.answer("Why?", tools, model, "2026-08-11", begin_with=begin, max_tool_calls=4))
    assert len(tools.calls) == 3


def test_an_answer_from_the_conversation_alone_is_looked_up_before_it_is_given():
    """BUG-1809: "on which day was it higher?" was right, from the two answers above it."""
    before = [
        {"role": "user", "content": "How humid was it on the 22nd?"},
        {"role": "assistant", "content": "49.7 %."},
    ]
    script = (
        {"content": "The 21st, at 51 %."},
        {"tool_calls": [call("compare", {"quantity": "humidity"})]},
        {"content": "It was higher on the 21st, at 51 %."},
    )
    found = Tools(compare=LATEST)
    out = run(loop.answer("Which day was higher?", found, Model(*script), "x", history=before))
    assert (out["tool_calls"], out["model_calls"]) == (1, 3) and "higher" in out["answer"]
    # Said once: a model that answers without a lookup again is not asked a third time.
    out = run(
        loop.answer("Thanks!", Tools(), Model(*[{"content": "Fine."}] * 3), "x", history=before)
    )
    assert (out["tool_calls"], out["model_calls"]) == (0, 2)


LAST = (("find_facility_or_topic", {"text": "Q"}), ("search_documents", {"query": "Q"}))


def test_the_facilities_and_documents_are_read_before_not_recorded_is_accepted():
    """BUG-1950: the lift's door width was refused with the facility that states it unread."""
    refused = {"content": "The register does not record the width of the lift door."}
    routes = {"tool_calls": [call("query_records", {"register": "Route"})]}
    held = {"status": tb.OK, "facts": [{"answer": "door clear width 90 cm"}]}
    tools = Tools(query_records={"status": tb.OK, "rows": []}, find_facility_or_topic=held)
    model = Model(routes, refused, {"content": "The lift door is 90 cm wide."})
    out = run(loop.answer("How wide is it?", tools, model, "2026-08-11", last_look=LAST))
    assert out["answer"] == "The lift door is 90 cm wide."
    assert [s["tool"] for s in out["steps"]][:2] == ["query_records", "find_facility_or_topic"]
    assert out["established"]["found"]


@pytest.mark.parametrize(
    "text, is_one",
    [
        ("Room 2.14 is not free tomorrow, as the log shows a booking from 08:00.", False),
        ("It is not free because the register lists a class from 09:00.", False),
        ("No, it is not open, and the record states why.", False),
        ("The register does not record the width of the door.", True),
        ("No record here gives the width of the door.", True),
        ("The documents searched do not state who pays.", True),
    ],
)
def test_a_no_that_gives_its_reason_is_not_a_not_recorded(text, is_one):
    assert loop._says_not_recorded(text) is is_one


def test_the_first_answer_stands_when_the_last_look_brought_nothing():
    """BUG-2249: a room booked and closed was then "not mentioned in the documents as free"."""
    first = {"content": "Closed until 4 January; no booking is listed after 17:10 on the 28th."}
    look = {"tool_calls": [call("query_events", {"kind": "booking"})]}
    then = {"content": "The passages do not mention room 2.14 being free."}
    tools = Tools(
        query_events={"status": tb.OK, "rows": [{"end": "17:10"}]},
        find_facility_or_topic={"status": tb.OK, "facts": [{"answer": "opens at 8"}]},
        search_documents={"status": tb.NOT_FOUND},
    )
    asked = "Is room 2.14 free tomorrow?"
    out = run(loop.answer(asked, tools, Model(look, first, then), "2026-12-27", last_look=LAST))
    assert out["answer"] == first["content"] and out["established"]["found"]
    # Not when the first answer would have been sent back, and not when the second adds a figure.
    out = run(
        loop.answer(
            asked, tools, Model(look, first, then), "x", last_look=LAST,
            check=lambda text, _steps: "wrong" if "Closed" in text else "",
        )
    )  # fmt: skip
    assert out["answer"] == then["content"]
    dated = {"content": "No record of it in January; the last was on 9 November."}
    out = run(loop.answer(asked, tools, Model(look, first, dated), "x", last_look=LAST))
    assert out["answer"] == dated["content"]


def test_a_last_look_that_settles_nothing_leaves_the_finding_as_it_was():
    refused = {"content": "The building has no record of a barber shop."}
    look = {"tool_calls": [call("find_record", {"name": "barber"})]}
    tools = Tools(
        find_record={"status": tb.NOT_FOUND},
        find_facility_or_topic={"status": tb.OK, "facts": [{"answer": "a cafe"}]},
        search_documents={"status": tb.NOT_FOUND},
    )
    model = Model(look, refused, refused)
    out = run(loop.answer("Is there a barber?", tools, model, "2026-08-11", last_look=LAST))
    assert out["established"]["nothing"] == tb.NOT_FOUND
    # What it read there is kept, for a date the answer gives from it (BUG-1964).
    assert [s["tool"] for s in out["steps"]] == ["find_record", LAST[0][0]]
    assert [f["tool"] for f in out["focus"]] == ["find_record"]
    # Nothing came back, or the model had asked those tools itself: no further model call.
    for script, tools in (
        ((look, refused), Tools(find_record={"status": tb.NOT_FOUND},
            find_facility_or_topic={"status": tb.NOT_FOUND},
            search_documents={"status": tb.NOT_FOUND})),
        (({"tool_calls": [call(n, a) for n, a in LAST]}, refused), Tools()),
    ):  # fmt: skip
        out = run(loop.answer("Q", tools, Model(*script), "2026-08-11", last_look=LAST))
        assert out["model_calls"] == 2 and out["answer"] == refused["content"]
