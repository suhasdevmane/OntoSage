# -*- coding: utf-8 -*-
"""Everything a building holds is searched by meaning before the model is asked."""

from __future__ import annotations

import asyncio
import types

import numpy as np
import pytest

from orchestrator.services.agent import by_meaning as bm
from orchestrator.services.agent import loop
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import toolbox as tb

pytestmark = pytest.mark.unit

#: Words that mean the same get the same direction, as an embedding would give them.
_ALIKE = (
    {"found", "lost", "property", "hand", "handed"},
    {"gas", "smell", "smells", "leak"},
    {"lift", "lifts", "elevator", "broken", "breakdowns", "outage", "failures"},
    {"plumbing", "jobs", "job", "repairs", "maintenance"},
    {"warranty", "warranties", "guarantee"},
    {"cafe", "coffee", "food"},
)


async def _embed(texts):
    out = []
    for text in texts:
        words = set(text.lower().replace("?", " ").replace(".", " ").replace(",", " ").split())
        one = [float(len(words & alike)) for alike in _ALIKE]
        out.append(one + [0.3])
    return out


def _fact(**known):
    base = dict(label="", lay_terms="", answer="", location="")
    return types.SimpleNamespace(**{**base, **known})


def _book():
    book = reg.Registers()
    book.rows = {
        "Warranty": [
            reg.Record("x#W1", "Warranty", "WTY-1", {"coveredScope": "Chiller", "effectiveTo": "2027-01-01"}),  # fmt: skip
            reg.Record("x#W2", "Warranty", "WTY-2", {"coveredScope": "Boiler plant", "effectiveTo": "2028-01-01"}),  # fmt: skip
        ]
    }
    book.titles = {"Warranty": "Warranty"}
    return book


LOGS = {
    "outage": [
        {
            "asset": "Lift_1",
            "place": "Passenger lift",
            "started": "2026-12-01 08:00:00",
            "status": "done",
        },  # fmt: skip
        {
            "asset": "Lift_1",
            "place": "Passenger lift",
            "started": "2026-12-20 08:00:00",
            "status": "open",
        },  # fmt: skip
        {"asset": "wifi_Floor3", "started": "2026-12-02 08:00:00", "status": "done"},
    ],
    "work order": [
        {"trade": "plumbing", "place": "Room 7", "started": "2026-12-03 08:00:00", "status": "done"}
    ],
    "booking": [],
}


def _entries():
    return [
        *bm.of_registers(_book(), {"Warranty": "warranty, guarantee, covered"}),
        *bm.of_topics(
            [
                _fact(label="Lost property", answer="Handed in at the front desk."),
                _fact(label="Gas leak", answer="Leave, and call 0800 000 000."),
                _fact(label="Cafe", location="ground floor", lay_terms="coffee, food"),
            ]
        ),
        *bm.of_logs(LOGS),
    ]


@pytest.fixture
def shelf(monkeypatch):
    monkeypatch.setattr(bm, "_file", lambda: None)
    monkeypatch.setattr(bm, "_VECTORS", {})
    return asyncio.run(bm.shelved(_entries(), _embed))


def _first(shelf, question):
    [asked] = asyncio.run(_embed([question]))
    return shelf.nearest(asked, question)[0][0]


@pytest.mark.parametrize(
    "question, source, name",
    [
        ("Where do I hand in something I found?", "topic", "Lost property"),
        ("It smells of gas near the stairs", "topic", "Gas leak"),
        ("How often has the lift broken down?", "log:outage", "Lift_1"),
        ("How long does a plumbing job take?", "log:work order", "plumbing"),
        ("Which warranties run out soon?", "Warranty", "WTY-1"),
    ],
)
def test_the_source_that_holds_the_answer_comes_first(shelf, question, source, name):
    found = _first(shelf, question)
    assert (found.source, found.name) == (source, name)


def test_a_log_shows_the_newest_row_of_an_asset_and_how_many_there_are(shelf):
    lift = next(e for e in shelf.entries if e.name == "Lift_1")
    assert lift.shown["rows"] == 2 and lift.shown["newest"]["started"].startswith("2026-12-20")
    assert "query_events" in lift.more and "Lift_1" in lift.more


def test_a_shared_word_that_nobody_holds_does_not_make_a_common_one_decide(shelf):
    """'More than two degrees off the average' shared one word with a kitchen, and it came first."""
    entry = next(e for e in shelf.entries if e.name == "Cafe")
    asked = np.zeros(7, dtype=np.float32) + 0.1
    alone = dict((e.name, s) for e, s in shelf.nearest(asked, "food"))
    among = dict((e.name, s) for e, s in shelf.nearest(asked, "food zebra quagga okapi"))
    assert among[entry.name] < alone[entry.name]


def test_a_long_topic_is_searched_to_its_end():
    """The green roof was the fifth of nine items, past what the embedding model reads."""
    long = " ".join(f"({i}) {'solar panels and glazing ' * 4}item {i};" for i in range(1, 9))
    answer = f"{long} (9) Green roof on the second-floor terrace."
    [entry] = bm.of_topics([_fact(label="Sustainability", answer=answer)])
    assert len(entry.texts) > 2 and all(len(t) <= bm._TEXT for t in entry.texts)
    assert all(t.startswith("Sustainability. ") for t in entry.texts)
    assert "Green roof on the second-floor terrace" in entry.texts[-1]


def test_a_place_the_model_describes_is_found_by_its_description():
    from orchestrator.services.agent.catalogue import Place

    places = {
        "#roof": Place("#roof", "room", "Rooftop Green Space - Mill"),
        **{f"#r{i}": Place(f"#r{i}", "room", f"Room {i}") for i in range(3)},
    }
    says = "Planted wildflower roof area supporting biodiversity."
    comments = [
        {"s": "#roof", "c": says},
        {"s": "#sensor", "c": "A sensor on no place of its own."},
        *({"s": f"#r{i}", "c": f"made by the generator, version {i}"} for i in range(3)),
    ]
    [entry] = bm.of_places(places, comments)
    assert (entry.source, entry.name) == ("place", "Rooftop Green Space")
    assert entry.shown["described_as"] == says and "biodiversity" in entry.texts[0]


def test_an_index_not_yet_made_is_not_nothing_held(monkeypatch):
    """Just after a start, "nothing held is near 'green roof'" was said of an empty index."""
    from orchestrator.services.agent import toolbox as tb

    async def nothing(*_a, **_k):
        return []

    monkeypatch.setattr(bm, "nearest", nothing)
    box = tb.Toolbox(sparql=None, reader=None, namespace="#", building_id="bx", tz="UTC")
    monkeypatch.setattr(bm, "ready", lambda *_a: None)
    assert asyncio.run(box.search_everything("green roof"))["status"] == tb.FAILED
    monkeypatch.setattr(bm, "ready", lambda *_a: object())
    assert asyncio.run(box.search_everything("green roof"))["status"] == tb.NOTHING_MATCHED


def test_a_name_of_no_place_is_looked_for_in_the_descriptions(monkeypatch):
    """The terrace is no room, and the topic on sustainability has the green roof on it."""
    says = "Rainwater is reused. A green roof covers the second-floor terrace. Lifts are new."
    fact = types.SimpleNamespace(label="Sustainability", answer=says, lay_terms="", location="")
    held = asyncio.run(bm.shelved(bm.of_topics([fact]) + _entries(), _embed))
    monkeypatch.setattr(bm, "ready", lambda tools, embed: held)
    tools = types.SimpleNamespace(embed_many=_embed)
    assert bm.that_mention(tools, "the terrace") == [
        {"topic": "Sustainability", "says": "A green roof covers the second-floor terrace."}
    ]
    assert bm.that_mention(tools, "the ballroom") == []
    assert bm.that_mention(tools, "the") == []
    # BUG-2255: "Room 8411" was "spoken of" wherever there is a room, as in "shower room".
    assert bm.that_mention(tools, "terrace 8411") == []


def test_nothing_near_is_nothing_found(shelf):
    asked = [0.0] * 6 + [1.0]
    assert bm.chosen([(e, 0.3) for e in shelf.entries]) == []
    assert shelf.nearest(asked, "zebra")  # ranked all the same; ``chosen`` decides


def test_one_source_does_not_fill_the_list_and_a_repeated_row_is_shown_once():
    rows = [(bm.Entry("AlarmEvent", f"alarm {i // 2}", [""]), 0.9) for i in range(12)]
    kept = bm.chosen([*rows, (bm.Entry("topic", "What to do", [""]), 0.85)])
    names = [e.name for e, _ in kept]
    assert names == ["alarm 0", "alarm 1", "alarm 2", "What to do"]


def test_only_a_new_text_is_embedded(monkeypatch):
    monkeypatch.setattr(bm, "_file", lambda: None)
    monkeypatch.setattr(bm, "_VECTORS", {})
    asked = []

    async def counting(texts):
        asked.extend(texts)
        return await _embed(texts)

    entries = _entries()
    asyncio.run(bm.shelved(entries, counting))
    first = len(asked)
    asyncio.run(bm.shelved([*entries, bm.Entry("topic", "New", ["a new topic"])], counting))
    assert asked[first:] == ["a new topic"]


def test_vectors_are_kept_on_disk(monkeypatch, tmp_path):
    monkeypatch.setattr(bm, "_file", lambda: tmp_path / "kept.npz")
    monkeypatch.setattr(bm, "_VECTORS", {})
    asyncio.run(bm.shelved(_entries(), _embed))
    monkeypatch.setattr(bm, "_VECTORS", {})

    async def never(_texts):
        raise AssertionError("worked out again")

    assert asyncio.run(bm.shelved(_entries(), never)).entries


def test_rows_of_one_source_are_shown_together_with_the_lookup_that_reads_more(shelf):
    warranties = [(e, 0.9) for e in shelf.entries if e.source == "Warranty"]
    [group] = bm.in_order(warranties)
    assert group["register"] == "Warranty" and len(group["nearest"]) == 3
    assert "query_records" in group["to_read_more"]


# ------------------------------------------------------------------ in the loop


def test_off_by_default_the_model_is_offered_what_it_was(monkeypatch):
    monkeypatch.setattr(tb, "by_meaning_on", lambda: False)
    assert tb.tools_offered() is tb.TOOL_SPECS
    monkeypatch.setattr(tb, "by_meaning_on", lambda: True)
    assert [t["function"]["name"] for t in tb.tools_offered()][-1] == tb.SEARCH


class _Tools:
    """A building that holds one topic."""

    def __init__(self):
        self.calls = []

    async def call(self, name, arguments):
        self.calls.append(name)
        if name == tb.SEARCH:
            return {"status": tb.OK, "found": [{"nearest": [{"topic": "Lost property", "says": "Front desk"}]}]}  # fmt: skip
        return {"status": tb.OK, "value": 3}


def _loop(replies, **how):
    tools, said = _Tools(), iter(replies)

    async def generate(_messages, _tools, force_answer=False, **_):
        return next(said)

    return tools, asyncio.run(
        loop.answer("Where do I hand it in?", tools, generate, "2026-12-26 10:00", **how)
    )


def test_an_answer_may_rest_on_what_was_found_by_meaning():
    tools, out = _loop(
        [{"content": "At the front desk."}],
        begin_with=[(tb.SEARCH, {"text": "Where do I hand it in?"})],
    )
    assert out["outcome"] == loop.ANSWERED and tools.calls == [tb.SEARCH]
    assert out["established"]["found"]


def test_what_was_found_unasked_is_not_carried_on_when_the_model_looked_itself():
    call = {"id": "1", "function": {"name": "read_now", "arguments": '{"place": "Room 7"}'}}
    _tools, out = _loop(
        [{"content": "", "tool_calls": [call]}, {"content": "It is 3."}],
        begin_with=[(tb.SEARCH, {"text": "x"})],
    )
    assert [f["tool"] for f in out["focus"]] == ["read_now"]


@pytest.mark.parametrize("measured, follows, made", [({}, False, True), ({"CO2": 3}, False, False), ({}, True, False)])  # fmt: skip
def test_a_question_about_readings_or_a_follow_up_needs_a_nearer_find(
    monkeypatch, measured, follows, made
):
    async def _measured(_tools, _question):
        return measured

    async def _nearest(_tools, _text, least=0.0):
        return [("entry", 0.7)] if least <= 0.7 else []

    monkeypatch.setattr(sa, "_what_is_measured", _measured)
    monkeypatch.setattr(sa.by_meaning, "nearest", _nearest)

    class Box:
        async def search_everything(self, _text):
            return {"status": tb.OK}

    out = asyncio.run(sa._found_by_meaning(Box(), "where is it", follows))
    assert bool(out) is made


def test_a_few_words_that_go_on_are_not_searched_for_alone(monkeypatch):
    """After a question on doors, "what about September?" was answered with September's waste."""

    async def near(*_a, **_k):
        raise AssertionError("searched")

    monkeypatch.setattr(bm, "nearest", near)
    for said in ("what about September", "which door most", "and on Monday?"):
        assert asyncio.run(sa._found_by_meaning(types.SimpleNamespace(), said, True)) == []


def test_a_few_words_that_go_on_are_searched_with_the_question_before_them():
    """ "Do we have a certificate for that?" found the fire alarm's, and was answered yes."""
    before = [
        {"role": "user", "content": "How green is this building?"},
        {"role": "assistant", "content": "It is designed to BREEAM Excellent."},
    ]
    with_before = sa._with_what_it_goes_on_from
    assert (
        with_before("do we have a certificate for that?", before)
        == "How green is this building? do we have a certificate for that?"
    )
    whole = "Which rooms have a projector and a whiteboard?"
    assert with_before(whole, before) == whole
    assert with_before("any problems?", []) == "any problems?"
    drill = [{"role": "user", "content": x} for x in ("When was the last fire drill?", "and next?")]
    assert with_before("were there any problems", drill).startswith("When was the last fire drill?")


def test_a_search_that_fails_costs_no_answer(monkeypatch):
    async def _fails(*_a, **_k):
        raise RuntimeError("no embedding service")

    monkeypatch.setattr(sa, "_what_is_measured", _fails)
    assert asyncio.run(sa._found_by_meaning(object(), "where is it", False)) == []


@pytest.mark.parametrize(
    "question, kinds",
    [
        ("When was the building's biomass boiler last inspected?", [("biomass", "boiler")]),
        ("Where is the chiller?", []),
        ("Is the main boiler working?", []),  # a word that says no kind
        ("Is the oldest boiler working?", []),
        ("Is the bioler plant working?", []),
        ("Is there a biomass store?", []),  # nothing here is called a store
        ("Do we justify boiler costs?", []),  # no thing is pointed to
    ],
)
def test_a_kind_the_building_holds_no_word_of(monkeypatch, question, kinds):
    """The gas boiler's date was given as the biomass boiler's (BUG-2220)."""
    entries = [
        bm.Entry("Asset", "Boiler plant", ["boiler plant, serviced each year"]),
        bm.Entry("Asset", "Chiller", ["chiller on the roof"]),
    ]
    monkeypatch.setitem(bm._KEPT, "shelf", asyncio.run(bm.shelved(entries, _embed)))
    assert bm.kinds_held_nowhere(types.SimpleNamespace(embed_many=_embed), question) == kinds
    assert bm.kinds_held_nowhere(types.SimpleNamespace(), question) == []


def test_a_thing_not_held_is_not_spoken_of_as_held():
    kinds = [("biomass", "boiler")]
    wrong = "The building's biomass boiler was last inspected on 3 January. No other is recorded."
    assert "biomass boiler" in sa.objection_to(wrong, [], "when was it", kinds=kinds)
    right = "No biomass boiler is recorded. The boiler service was last done on 3 January."
    assert sa.kind_given_as_held(right, kinds) == ""
    assert sa.kind_given_as_held(wrong, []) == ""
    assert "'biomass'" in sa.kinds_in_words(kinds) and sa.kinds_in_words([]) == ""


def test_a_place_the_text_gives_already_is_not_given_again():
    """Two things in two places, and one field with both places, became one thing in both."""
    says = "A defibrillator is held at reception, with first-aid kits in every floor's lift lobby."
    [entry] = bm.of_topics(
        [_fact(label="First aid", answer=says, location="reception and each floor's lift lobby")]
    )
    assert "location" not in entry.shown
    [entry] = bm.of_topics([_fact(label="First aid", answer=says, location="Room 7.31")])
    assert entry.shown["location"] == "Room 7.31"
