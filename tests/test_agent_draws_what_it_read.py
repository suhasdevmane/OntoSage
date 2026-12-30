# -*- coding: utf-8 -*-
"""A chart or a file is made of what the lookups returned (S6 of the plan of 24 December).

"Show me that as a chart" drew other readings than the answer's, in 29 seconds, and a file of a
room's CO2 held head counts. The building here is a small one in memory; nothing is drawn or
written by these tests except the drawing program itself, once.
"""

import ast
import asyncio
import base64
import json
import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestrator.services.agent import abilities, drawn
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent.readings import Bucket, Stat
from tests.test_agent_toolbox import (  # noqa: F401
    DAY,
    Log,
    Policy,
    Reader,
    box,
    call,
    fresh_copies,
    graph,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]

HOURS = {"start": "2026-08-11T00:00", "end": "2026-08-11T23:59", "every": "hour"}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(drawn, "enabled", lambda: True)


def step(tool, result, **arguments):
    return {"tool": tool, "status": result.get("status"), "arguments": arguments, "result": result}


@pytest.mark.parametrize(
    "question, form",
    [
        ("Show me a chart of the CO2 on floor 2 yesterday", drawn.CHART),
        ("plot the temperature of 2.14 this week", drawn.CHART),
        ("Can you draw me that?", drawn.CHART),
        ("Can I download last week's CO2 for room 2.14?", drawn.FILE),
        ("Give me yesterday's readings for floor 2 as a file", drawn.FILE),
        ("export the open work orders to excel", drawn.FILE),
        ("Send me a list I can print", drawn.FILE),
        ("Give me a printable version of that", drawn.FILE),
        ("Where can I print this?", ""),
        ("How do I print it out?", ""),
        # Made by other lanes, or not made of readings.
        ("Draw a chart of the forecast for tomorrow", ""),
        ("Show me the floor plan of floor 2", ""),
        ("Give me a PDF report of last week", ""),
        ("Which pumps draw the most power?", ""),
        ("How warm is it on floor 2?", ""),
    ],
)
def test_what_is_to_be_made_is_read_from_the_words(on, question, form):
    assert drawn.asked(question) == form


def test_it_is_off_by_default_and_the_lane_makes_it(monkeypatch):
    from shared.config import Settings

    assert Settings.model_fields["AGENT_DRAWS"].default is False
    monkeypatch.setattr(drawn, "enabled", lambda: False)
    asked = "Show me a chart of the CO2 on floor 2 yesterday"
    assert drawn.asked(asked) == ""
    monkeypatch.setattr(fa, "enabled", lambda: True)
    assert fa.wanted("sensor_data", "sparql", asked, {})[0] is False


def test_the_loop_is_asked_whatever_lane_would_have_drawn_it(on, monkeypatch):
    monkeypatch.setattr(fa, "enabled", lambda: True)
    asked = "Show me a chart of the CO2 on floor 2 yesterday"
    assert fa.wanted("visualization", "visualization", asked, {})[0]
    assert fa.wanted("export", "export", "download the CO2 of floor 2 yesterday", {})[0]
    assert not fa.wanted("privacy_refusal", "privacy_refusal", asked, {})[0]
    assert not fa.wanted("visualization", "visualization", "plot tomorrow's forecast", {})[0]


def _hours(toolbox, place="Room 7.31"):
    toolbox.making = drawn.CHART
    given = {"place": place, "quantity": "temperature", **HOURS}
    return step("read_over_time", call(toolbox, "read_over_time", **given), **given)


def test_a_chart_has_the_figures_the_lookup_returned_and_shows_its_gaps(box):  # noqa: F811
    slices = [Bucket(i, 6, 20.0 + i / 4) for i in range(24) if i not in (3, 4)]
    made = _hours(box(Reader(buckets={"00000001": slices})))
    spec = drawn.picture_of([made])
    [line] = spec["series"]
    assert line["y"][0] == 20.0 and line["y"][3] is None and line["y"][6] == 21.5
    assert len(line["y"]) == len(made["result"]["_to_draw"]["at"]) == 24
    assert spec["title"] == "Temperature in Room 7.31" and "Tue 11 Aug 2026" in spec["under"]
    assert spec["ticks"][0] == (0, "00:00") and len(spec["ticks"]) <= 9


@pytest.mark.parametrize(
    "shown, part, said",
    [
        ("average", [], ""),
        ("average", [2], "; Fri 14 Aug in part only"),
        ("average", [0, 2], "; Wed 12 Aug and Fri 14 Aug in part only"),
        ("total", [2], "; the lighter column is not a whole one"),
        ("total", [0, 2], "; the lighter columns are in part"),
    ],
)
def test_a_part_of_a_day_is_named_in_the_words_of_what_is_drawn(shown, part, said):
    """A line of seven days was said to have a lighter column."""
    last = {
        "place": "Room 1", "quantity": "temperature", "unit": "°C", "every": "day",
        "shown": shown, "basis": "", "y": [20.0, 21.0, 19.0], "in_part": part,
        "at": ["2026-08-12T00:00", "2026-08-13T00:00", "2026-08-14T00:00"],
    }  # fmt: skip
    under = drawn._lines([step("read_over_time", {"_to_draw": last})], last)["under"]
    assert under == f"{shown} for each day, 12 Aug 2026 to 14 Aug 2026{said}"


def test_nothing_is_added_to_a_result_when_no_chart_is_wanted(box):  # noqa: F811
    slices = [Bucket(i, 6, 20.0) for i in range(24)]
    toolbox = box(Reader(buckets={"00000001": slices}))
    given = {"place": "Room 7.31", "quantity": "temperature", **HOURS}
    assert "_to_draw" not in call(toolbox, "read_over_time", **given)


def test_two_places_of_one_quantity_are_two_lines(box):  # noqa: F811
    slices = [Bucket(i, 6, 20.0 + i) for i in range(24)]
    toolbox = box(Reader(buckets={"00000001": slices, "00000004": slices}))
    spec = drawn.picture_of([_hours(toolbox), _hours(toolbox, "Room 7.33")])
    assert [s["name"] for s in spec["series"]] == ["Room 7.31", "Room 7.33"]


def test_a_ranking_is_drawn_as_it_was_ordered():
    rows = [{"room": "A1", "value": 23.0}, {"room": "A2", "value": 22.1}]
    result = {"status": "ok", "quantity": "temperature", "unit": "°C", "statistic": "latest",
              "within": "floor 1", "order": "highest first", "rooms": rows,
              "rooms_compared": 40}  # fmt: skip
    spec = drawn.picture_of([step("rank_places", result)])
    assert (spec["names"], spec["values"]) == (["A1", "A2"], [23.0, 22.1])
    assert spec["title"] == "Temperature by room, floor 1" and "first 2 of 40" in spec["under"]


def test_a_period_until_midnight_ends_on_the_day_before():
    counts = {"HIGH": 4, "LOW": 2}
    result = {"status": "ok", "event": "work_order", "count_by": "priority", "counts": counts,
              "from": "2026-12-01 00:00", "to": "2026-12-08 00:00"}  # fmt: skip
    spec = drawn.picture_of([step("query_events", result)])
    assert spec["under"] == "1 Dec 2026 to 7 Dec 2026" and spec["values"] == [4, 2]


def test_one_figure_is_drawn_over_the_period_it_is_of(box, monkeypatch):  # noqa: F811
    """ "Chart the CO2 of this room yesterday" is a course, also when one average was looked up."""
    seen = {}

    async def painter(spec):
        seen.update(spec)
        return "cGl4ZWxz"

    monkeypatch.setattr(drawn, "_drawn", painter)
    import orchestrator.workflow._orchestrator as flow

    monkeypatch.setattr(flow, "_save_chart_png", lambda png, name: "http://files/chart.png")
    slices = [Bucket(i, 6, 20.0 + i) for i in range(24)]
    toolbox = box(Reader(buckets={"00000001": slices}))
    toolbox.making = drawn.CHART
    one = step("read_period", {"status": "ok", "average": 31.5}, place="Room 7.31",
               quantity="temperature", start="2026-08-11", end="2026-08-11T23:59")  # fmt: skip
    made = asyncio.run(drawn.make(toolbox, drawn.CHART, "chart it", [one]))
    assert made["media"]["data"] == "cGl4ZWxz" and "(http://files/chart.png)" in made["text"]
    assert seen["series"][0]["y"][:2] == [20.0, 21.0]


def test_with_nothing_to_draw_it_is_said_and_no_other_readings_are_drawn(box):  # noqa: F811
    found = step("search_documents", {"status": "ok", "passages": []})
    made = asyncio.run(drawn.make(box(), drawn.CHART, "show me that as a chart", [found]))
    assert "have not drawn a chart" in made["text"] and "media" not in made
    made = asyncio.run(drawn.make(box(), drawn.FILE, "download that", []))
    assert "have not made a file" in made["text"]


def _reading(box, monkeypatch, readings, **kw):  # noqa: F811
    """The rows a file of one room's day is written from."""
    kept = {}

    class Agent:
        async def export(self, data, label, fmt, title):
            kept.update(rows=data, label=label, fmt=fmt, title=title)
            return {"success": True, "filename": f"{label}.{fmt}", "row_count": len(data),
                    "download_url": "http://files/x.csv"}  # fmt: skip

    import orchestrator.agents.data_export_agent as exports

    monkeypatch.setattr(exports, "DataExportAgent", Agent)
    toolbox = box(readings, **kw)
    given = {"place": "Room 7.31", "quantity": "temperature",
             "start": "2026-08-11", "end": "2026-08-11T23:59"}  # fmt: skip
    one = step("read_period", {"status": "ok"}, **given)
    made = asyncio.run(drawn.make(toolbox, drawn.FILE, "download it as csv", [one]))
    return made, kept


def _ten_minutes():
    day = DAY.replace(hour=0)
    held = Stat(144, 20.0, 22.0, 21.0, 3024.0, day, day + timedelta(minutes=1430))
    return Reader(stats={"00000001": held},
                  buckets={"00000001": [Bucket(i, 1, 20.0 + i / 100) for i in range(144)]})  # fmt: skip


def test_a_file_holds_every_reading_of_what_was_looked_up(box, monkeypatch):  # noqa: F811
    reader = _ten_minutes()
    made, kept = _reading(box, monkeypatch, reader)
    assert reader.seconds == 600 and len(kept["rows"]) == 144  # the sensor's own step
    first = kept["rows"][0]
    assert first["value"] == 20.0 and first["place"] == "Room 7.31" and first["unit"]
    assert first["time"].startswith("2026-08-11 00:00")  # the building's clock, not the store's
    assert "144 rows" in made["text"] and "one row a reading" in made["text"]


def test_readings_a_person_may_not_be_given_are_in_no_file(box, monkeypatch):  # noqa: F811
    made, kept = _reading(box, monkeypatch, _ten_minutes(), policy=Policy(refuse="too fine"))
    assert not kept and "may not be given" in made["text"]


def test_a_file_of_records_holds_every_one_and_not_the_few_shown(box, monkeypatch):  # noqa: F811
    toolbox = box()
    toolbox.making = drawn.FILE
    result = call(toolbox, "query_records", register="Work order")
    assert len(result["_every_row"]) == result["matched"]
    rows, what = drawn._every_row([step("query_records", result)])
    assert len(rows) == result["matched"] and "every one found" in what


def _sandbox():
    """The code executor's own source, read and not run: it is another service's module."""
    tree = ast.parse((ROOT / "code-executor" / "sandbox.py").read_text(encoding="utf-8"))
    held = {
        t.id: n.value
        for c in tree.body
        if isinstance(c, ast.ClassDef) and c.name == "CodeSandbox"
        for n in c.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name)
    }
    names = {k.value for k in held["SAFE_BUILTINS"].keys if isinstance(k, ast.Constant)}
    turned_away = next(
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "forbidden_patterns"
    )
    return ast.literal_eval(held["ALLOWED_IMPORTS"]), names, ast.literal_eval(turned_away)


SPEC = {
    "form": "bars", "title": "It's \"quoted\"\nin Open (plan) office", "under": "eval(x)",
    "axis": "a", "names": ["'); import os", "file (1)"], "values": [1.0, 2.0],
}  # fmt: skip


def test_the_drawing_program_is_one_the_sandbox_runs():
    """It was turned away for one import, so no chart was drawn and every test here passed."""
    allowed, builtins_, turned_away = _sandbox()
    code = drawn.code_of(SPEC)
    tree = ast.parse(code)
    imported = {n.name for t in ast.walk(tree) if isinstance(t, ast.Import) for n in t.names}
    assert imported and imported <= allowed
    assert not [p for p in turned_away if re.search(p, code)]
    called = {
        n.func.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    made_here = {
        t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) for t in n.targets
        if isinstance(t, ast.Name)
    } | {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}  # fmt: skip
    assert called - made_here <= builtins_


def test_the_figures_go_into_the_program_as_data():
    held = re.search(r'b64decode\("([^"]+)"\)', drawn.code_of(SPEC)).group(1)
    sent = json.loads(base64.b64decode(held).decode())
    assert sent["names"] == SPEC["names"] and sent["values"] == SPEC["values"]
    assert sent["title"] == ['It\'s "quoted" in Open (plan) office']


def test_the_words_beside_a_picture_do_not_draw_it_again():
    table = "| Hour | CO2 |\n|---|---|\n| 00:00 | 412 |\n| 01:00 | 415 |\n"
    text = (
        f"**CO2 on floor 2**\n\n{table}\nIt was highest at 14:00, 820 ppm.\n\n```\n####\n##\n```\n"
    )
    assert drawn.words_beside(text, {"media": {"data": "x"}}) == "It was highest at 14:00, 820 ppm."
    # Nothing made: the table is all the person has.
    assert drawn.words_beside(text, {"text": "The chart could not be drawn"}) == text
    # Nothing but a table: better a table than no words.
    assert drawn.words_beside(table, {"media": {"data": "x"}}) == table


def test_the_shape_of_a_line_is_left_to_the_chart_that_shows_it():
    """ "A steady plateau around 24-25 °C" stood over a chart that rises and falls every day."""
    drawn_one = {"media": {"data": "x"}}
    text = (
        "The highest was 25.0 °C on 17 December at 13:00 and the lowest 18.35 °C. The chart would "
        "display a gradual rise in the first days, a steady plateau around 24–25 °C in the middle "
        "of the week, and a decline toward the end."
    )
    kept = "The highest was 25.0 °C on 17 December at 13:00 and the lowest 18.35 °C."
    assert drawn.words_beside(text, drawn_one) == kept
    assert drawn.words_beside("It shows a clear decline.", drawn_one) == "Here is the chart."
    # A change that is a figure stays, and so does every word when there is no chart to look at.
    fell = "It fell by 2.61 °C from the first third to the last."
    assert drawn.words_beside(fell, drawn_one) == fell
    assert drawn.words_beside(text, {"text": "The chart could not be drawn"}) == text


def test_a_file_that_was_not_made_is_not_handed_over():
    """BUG-2367: "[inspection.csv](file://...)", over "I have not made a file"."""
    none = {"text": drawn._NOTHING_TO_WRITE}
    said = "Here is the record as a file: **[inspection.csv](file://inspection.csv)**"
    assert drawn.words_beside(said, none) == "There was nothing to put in it."
    both = f"They were inspected on 2026-01-22. {said}"
    assert drawn.words_beside(both, none) == "They were inspected on 2026-01-22."


def test_the_words_beside_a_file_hold_no_link_of_the_models_own():
    text = (
        "The CO2 of floor 2 ranged from 400 to 820 ppm. You can download it here: "
        "[data](https://example.com/data.csv)."
    )
    made = {"url": "/exports/x.csv", "text": "**[Download x.csv](/exports/x.csv)**"}
    assert drawn.words_beside(text, made) == "The CO2 of floor 2 ranged from 400 to 820 ppm."
    assert drawn.words_beside("The file holds 24 rows.", made) == "Here it is."
    left = "You can download the file below. It includes each order's room and status."
    assert drawn.words_beside(left, made) == "Here is the list."
    left = "It contains the count per trade. Plumbing has the most, 23."
    assert drawn.words_beside(left, made) == "Plumbing has the most, 23."
    rows = {"_every_row": [{"place": "RM1"}]}
    step = {"tool": "query_events", "arguments": {"kind": "work order"}, "result": rows}
    assert drawn._every_row([step])[1].lower() == "work orders, every one found"


@pytest.mark.parametrize(
    "question, whether",
    [
        ("Can you make charts?", True),
        ("Could you export data?", True),
        ("Can you draw me a chart of the CO2 on floor 2?", False),
        ("Can you plot that?", False),
        ("Could I download yesterday's humidity of room 118?", False),
    ],
)
def test_whether_charts_can_be_made_is_not_an_order_for_one(on, monkeypatch, question, whether):
    """It was answered no, from general knowledge, by a system that draws them."""
    monkeypatch.setattr(fa, "enabled", lambda: True)
    assert abilities.whether_it_makes_them(question) is whether
    assert bool(drawn.asked(question)) is not whether
    assert fa.wanted("visualization", "visualization", question, {})[0]
    if whether:
        assert abilities.asked(question)


def test_the_picture_is_sent_after_the_words(monkeypatch):
    from orchestrator.workflow._orchestrator import WorkflowOrchestrator

    flow = WorkflowOrchestrator.__new__(WorkflowOrchestrator)
    flow._i18n = None
    sent = {}

    async def finish(state, text, media):
        sent.update(text=text, media=media)
        return state

    monkeypatch.setattr(flow, "_finish_response", finish, raising=False)
    made = {
        "text": "![CO₂](http://files/c.png)",
        "media": {"type": "image"},
        "url": "http://files/c.png",
    }
    state = SimpleNamespace(
        intermediate_results={
            fa.RESULT_KEY: {
                "text": "It rose to 21.5 °C.",
                "accepted": True,
                "steps": [],
                "made": made,
            }
        },
        user_message="chart it",
        current_intent="visualization",
        messages=[],
    )
    asyncio.run(flow._respond_from_loop(state))
    assert sent["text"].endswith("![CO₂](http://files/c.png)") and "21.5" in sent["text"]
    assert sent["media"] == {"type": "image"}
    assert "made" not in state.intermediate_results[fa.RESULT_KEY]
    assert state.intermediate_results["visualization_path"] == "http://files/c.png"


def test_an_earlier_picture_is_told_without_its_address():
    """The next chart came twice: once from an address the model had made out of the last one."""
    said = (
        "It peaked at 15:00.\n\n![CO2 on floor 2](http://localhost:8080/static/chart_1_2.png)\n\n"
        "**[Download co2.csv](http://localhost:8080/static/exports/co2.csv)**: 12 rows."
    )
    turns = [
        SimpleNamespace(role="assistant", content=said),
        SimpleNamespace(role="user", content="?"),
    ]
    [told] = fa.history(turns)
    assert "http" not in told["content"]
    assert "(a chart was shown: CO2 on floor 2)" in told["content"]
    assert "(a file was given: co2.csv): 12 rows." in told["content"]
    own = "It rose.\n\n![CO2](http://localhost:8080/static/chart_1_3.png)"
    for made in ({"media": {"data": "x"}}, {"text": "The chart could not be drawn"}):
        assert drawn.words_beside(own, made).strip() == "It rose."


def test_which_of_two_lines_is_higher_is_counted_and_not_claimed(box):  # noqa: F811
    """ "RM333 was consistently higher" stood above two lines that cross."""
    one = [Bucket(i, 6, 20.0 + i) for i in range(24)]
    other = [Bucket(i, 6, 25.0) for i in range(24)]
    toolbox = box(Reader(buckets={"00000001": one, "00000004": other}))
    spec = drawn.picture_of([_hours(toolbox), _hours(toolbox, "Room 7.33")])
    assert spec["beside"] == "Room 7.31 was the higher of the two in 18 of the 24 hours."
    said = "Both rose. Room 7.31 was consistently higher than Room 7.33."
    beside = drawn.words_beside(said, {"media": {"data": "x"}, "beside": spec["beside"]})
    assert beside == f"Both rose.\n\n{spec['beside']}"


def _counting(counts):
    class Tools:
        asked = []

        async def call(self, tool, given):
            self.asked.append((tool, given))
            held = counts.get(given.get("count_by"))
            return {"status": "ok" if held else "bad_arguments", "kind": "work order",
                    "count_by": given.get("count_by"), "counts": held}  # fmt: skip

    return Tools()


def test_a_list_is_counted_by_what_the_question_names():
    """ "A bar chart of the open work orders by priority" was not drawn: they were only listed."""
    tools = _counting({"priority": {"high": 6, "medium": 18}})
    listed = step(
        "query_events", {"status": "ok", "kind": "work order", "rows": []}, kind="work order"
    )
    ask = "Draw a bar chart of the open work orders by priority please"
    spec = drawn.picture_of(asyncio.run(drawn._counted_as_asked(tools, ask, [listed])))
    assert spec["title"] == "Work orders by priority" and spec["values"] == [6, 18]
    # The question names nothing to count by: their states are shown, when there are several.
    result = {"status": "ok", "kind": "work order", "by_status": {"open": 3, "closed": 9}}
    assert drawn.picture_of([step("query_events", result)])["title"] == "Work orders by status"


def test_a_chart_of_nothing_measured_adds_no_advice_to_the_words(box):  # noqa: F811
    """ "Name the quantity, the place and the period" was told to a person who had named all three."""
    empty = step("read_over_time", {"status": "no_rows_in_window"}, place="Room 7.31")
    assert asyncio.run(drawn.make(box(), drawn.CHART, "chart it", [empty])) == {"text": ""}


def _open_job(day, priority, status="open"):
    return {"event_type": "workorder", "subject_uuid": "", "start_dt": day, "end_dt": None,
            "status": status, "attrs": json.dumps({"priority": priority})}  # fmt: skip


@pytest.mark.parametrize(
    "question, counts",
    [
        ("Draw a bar chart of the open work orders by priority", {"high": 2, "low": 1}),
        ("Chart the open work orders raised since Monday by priority", {"high": 1}),
    ],
)
def test_the_open_ones_are_all_of_them_when_no_period_is_named(box, question, counts):  # noqa: F811
    """14 of 31 were drawn: the model gave this month as the period, which nobody had asked for."""
    log = Log([
        _open_job(DAY - timedelta(days=40), "high"),
        _open_job(DAY - timedelta(days=30), "low"),
        _open_job(DAY, "high"),
    ])  # fmt: skip
    asks = {"kind": "work order", "where": {"status": "open"}, "count_by": "priority",
            "start": "2026-08-10", "end": "2026-08-20"}  # fmt: skip
    got = call(box(events=log, question=question), "query_events", **asks)
    assert got["counts"] == counts
    under = drawn._bars_of_counts({**got, "counts": {"high": 2, "low": 1}}, {"high": 2, "low": 1})
    assert ("whenever they began" in under["under"]) is (len(counts) == 2)
