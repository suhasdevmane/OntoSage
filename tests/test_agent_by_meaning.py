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


def test_the_same_facility_on_every_floor_is_shown_once_with_the_others_named():
    """Six toilets, one for each floor, hid the lift and the ramp behind them."""
    toilets = [
        (bm.Entry("topic", f"Toilet - Floor {n}", ["t"], {"says": "x"}), 0.9) for n in range(6)
    ]
    ramp = (bm.Entry("topic", "Ramp at the door", ["r"], {"says": "y"}), 0.8)
    log = (bm.Entry("log:outage", "Lift_1", ["l"], {"asset": "Lift_1"}), 0.79)
    got = bm.chosen([*toilets, ramp, log])
    assert [e.name for e, _ in got] == ["Toilet - Floor 0", "Ramp at the door", "Lift_1"]
    assert got[0][0].shown["others_like_it"] == [f"Toilet - Floor {n}" for n in range(1, 6)]
    assert "others_like_it" not in got[1][0].shown
    assert "others_like_it" not in toilets[0][0].shown  # what is kept in the index is not changed


def test_a_misspelled_word_is_searched_as_the_building_writes_it():
    texts = ["Energy use of the mill", "Energy tariff and lighting", "Lighting of the hall"]
    entries = [bm.Entry("topic", t, [t]) for t in texts]
    bm._VECTORS.update({t: np.ones(2, np.float32) for t in texts})
    held = bm._made(entries)

    def is_a_word(word):
        return word in ("lightning", "tested", "where", "seating")

    assert bm.as_spelled_here(held, "how to cut eneergy use", is_a_word) == "how to cut energy use"
    assert bm.as_spelled_here(held, "how to cut enregy use", is_a_word) == "how to cut energy use"
    for asked in ("is the lightning rod tested", "Where is the seating"):
        assert bm.as_spelled_here(held, asked, is_a_word) == asked
    # Nothing is put right where no list of words can say that it is wrong.
    for none in (None, lambda word: None):
        assert bm.as_spelled_here(held, "how to cut eneergy use", none) == "how to cut eneergy use"


def test_a_record_is_held_by_the_name_that_its_field_and_its_register_make():
    """ "What is our electricity tariff?" was opened with "Nothing is recorded here under the name
    'electricity tariff'", and then told the tariff (BUG-2798)."""
    from orchestrator.services.agent import supposed

    rows = [
        ("Tariff", {"id": "T-1", "utilityKind": "Electricity", "unitRate": "0.28"}),
        ("EvacuationProvision", {"id": "E-8", "kind": "assisted", "tested": "no"}),
        ("Meter", {"id": "M-1", "note": "An older one, and by no means a smart one"}),
    ]
    entries = [bm.Entry(r, f["id"], [f["id"]], {"register": r, **f}) for r, f in rows]
    entries.append(bm.Entry("topic", "Gas", ["Gas"], {"fuel": "Gas"}))  # no record, no kind
    bm._VECTORS.update({t: np.ones(2, np.float32) for e in entries for t in e.texts})
    held = bm._made(entries).beside

    def unheld(name):
        told = f"The {name} is the one on record."
        return supposed.described_though_nowhere(f"What is the {name}?", told, [], held)

    assert unheld("electricity tariff") == "" and unheld("assisted evacuation provision") == ""
    assert unheld("gas tariff") == "gas tariff"  # no such tariff is recorded
    assert unheld("smart meter") == "smart meter"  # said in a sentence, and not what it is
    assert ("no", "evacuation") not in held


def test_a_register_is_also_searched_by_what_the_ontology_says_it_answers():
    row = types.SimpleNamespace(
        id="S1", label="LED lamps", fields={"cost": "low"}, shown=lambda: {}
    )
    book = types.SimpleNamespace(
        rows={"SavingMeasure": [row]}, titles={"SavingMeasure": "Saving measure"}
    )
    plain = bm.of_registers(book, {"SavingMeasure": "payback, saving"})[0]
    told = {"SavingMeasure": ["How can the building be made greener?"]}
    described = bm.of_registers(book, {"SavingMeasure": "payback, saving"}, told)[0]
    assert described.texts == [
        *plain.texts,
        "Saving measure. How can the building be made greener?",
    ]
    assert described.shown == plain.shown


def test_the_descriptions_are_read_from_the_classes_of_the_ontology(monkeypatch):
    says = "how much did the lights save? -> SavingMeasure; read measuredSavingPerYear"

    async def sparql(query):
        assert "ontosage:Record" in query
        one = {"c": {"value": "http://x.org/v#SavingMeasure"}, "says": {"value": says}}
        return {"results": {"bindings": [one, one]}}

    got = asyncio.run(bm._described(types.SimpleNamespace(_sparql=sparql)))
    assert got == {"SavingMeasure": ["how much did the lights save?"]}

    async def fails(query):
        raise RuntimeError("no graph")

    monkeypatch.setattr(bm, "_PARTS", {})
    monkeypatch.setattr(bm, "_MISSED", set())
    tools = types.SimpleNamespace(_sparql=fails)
    got = asyncio.run(bm.part("descriptions", lambda: bm._described(tools), {}))
    assert got == {} and bm._MISSED == {"descriptions"}


def test_a_misspelt_question_is_put_right_with_the_index_in_hand(monkeypatch):
    monkeypatch.setattr(bm, "_KEPT", {})
    assert bm.put_right("how to cut eneergy use") == "how to cut eneergy use"
    texts = ["Energy use of the mill", "Energy tariff and lighting"]
    bm._VECTORS.update({t: np.ones(2, np.float32) for t in texts})
    held = bm._made([bm.Entry("topic", t, [t]) for t in texts])
    monkeypatch.setattr(bm, "_KEPT", {"shelf": held, "is_a_word": lambda word: False})
    assert bm.put_right("how to cut eneergy use") == "how to cut energy use"


@pytest.mark.parametrize(
    "question, telling",
    [
        ("Can you please guide me to the nearest washroom?", "nearest washroom"),
        ("washroom floor 3", ""),  # it is short already
        ("What is it?", ""),
    ],
)
def test_a_question_is_also_searched_by_its_telling_words(question, telling):
    assert bm.in_its_telling_words(question) == telling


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


@pytest.fixture
def renewed(monkeypatch):
    """Renew an index of one row and one topic, whose topics may not answer."""
    monkeypatch.setattr(bm, "_file", lambda: None)
    for name in ("_VECTORS", "_PARTS", "_KEPT"):
        monkeypatch.setattr(bm, name, {})
    monkeypatch.setattr(bm, "_MISSED", set())
    embedded = []

    async def counting(texts):
        embedded.extend(texts)
        return await _embed(texts)

    def _renew(answers=True):
        async def _topics():
            if not answers:
                raise TimeoutError
            return [bm.Entry("topic", "Quiet room", ["a quiet room to pray"])]

        async def _all(_tools):
            row = bm.Entry("register", "Green roof", ["a green roof of sedum"])
            return [row] + await bm.part("topics", _topics, [])

        monkeypatch.setattr(bm, "everything", _all)
        embedded.clear()
        asyncio.run(bm.warm(types.SimpleNamespace(), counting))
        held = [e.name for e in bm._KEPT["shelf"].entries]
        due_in = bm._KEPT_S - (bm.time.monotonic() - bm._KEPT["at"])
        return held, list(embedded), due_in

    return _renew


def test_a_part_that_does_not_answer_stays_as_it_was(renewed):
    """A slow store cost the index all its topics, and their vectors were worked out again."""
    held, embedded, due_in = renewed()
    assert held == ["Green roof", "Quiet room"] and len(embedded) == 2 and due_in > 800
    held, embedded, due_in = renewed(answers=False)
    assert held == ["Green roof", "Quiet room"] and embedded == []
    assert due_in <= bm._AGAIN_S  # and it is asked again soon
    held, embedded, due_in = renewed()
    assert held == ["Green roof", "Quiet room"] and embedded == [] and due_in > 800


def test_a_part_never_read_is_left_out_and_asked_for_again(renewed):
    held, _embedded, due_in = renewed(answers=False)
    assert held == ["Green roof"] and due_in <= bm._AGAIN_S
    held, embedded, _due_in = renewed()
    assert held == ["Green roof", "Quiet room"] and embedded == ["a quiet room to pray"]


def test_a_renewal_that_fails_keeps_the_index_and_waits(renewed, monkeypatch):
    """Each question began another one while the store was down."""
    renewed()

    async def _down(_tools):
        raise TimeoutError

    monkeypatch.setattr(bm, "everything", _down)
    asyncio.run(bm.warm(types.SimpleNamespace(), _embed))
    assert len(bm._KEPT["shelf"].entries) == 2
    assert 0 < bm._KEPT_S - (bm.time.monotonic() - bm._KEPT["at"]) <= bm._AGAIN_S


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


def test_a_facility_under_another_name_is_found_by_meaning(monkeypatch):
    """ "exit route" matched no name, and the fire exits and the evacuation procedure were there."""
    import asyncio

    async def nothing(_text):
        return []

    async def near(_tools, text, least=0.0):
        assert text == "exit route"
        shown = {"name": "Emergency Evacuation", "answer": "Leave by the nearest marked exit."}
        return [(bm.Entry("topic", "Emergency Evacuation", ["evacuation"], shown, "read it"), 0.6)]

    monkeypatch.setattr(bm, "nearest", near)
    tools = tb.Toolbox(capability_resolve=nothing)
    monkeypatch.setattr(tb, "by_meaning_on", lambda: False)
    alone = asyncio.run(tools.find_facility_or_topic("exit route"))
    assert alone["status"] == tb.NOTHING_MATCHED and "near_in_meaning" not in alone
    monkeypatch.setattr(tb, "by_meaning_on", lambda: True)
    found = asyncio.run(tools.find_facility_or_topic("exit route"))
    assert found["status"] == tb.OK and found["matched"] == 0
    assert found["near_in_meaning"][0]["nearest"][0]["name"] == "Emergency Evacuation"
    assert "under another name" in found["note"]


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


@pytest.mark.parametrize(
    "question, follows, found, first",
    [
        ("do you have to be very intelligent", False, False, ["what_can_be_done"]),
        ("How do you stay polite?", False, False, ["what_can_be_done"]),
        ("do you have a pool?", False, True, [tb.SEARCH]),
        ("do you have to be let in there?", True, False, []),
        ("is it far to walk?", False, False, []),
    ],
)
def test_a_question_to_the_assistant_begins_with_what_it_can_do(
    monkeypatch, question, follows, found, first
):
    """ "Do you have to be very intelligent?" was looked for as a record of that name."""

    async def _measured(_tools, _question):
        return {}

    async def _nearest(_tools, _text, least=0.0):
        return []

    monkeypatch.setattr(sa, "_what_is_measured", _measured)
    monkeypatch.setattr(sa.by_meaning, "nearest", _nearest)

    class Box:
        async def search_everything(self, _text):
            return {"status": tb.OK if found else tb.NOTHING_MATCHED}

    got = asyncio.run(sa._found_by_meaning(Box(), question, follows))
    assert [tool for tool, _ in got] == first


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


def test_a_row_shown_names_the_others_like_it_and_not_a_list_of_events():
    def row(source, name):
        return bm.Entry(source, name, [name], {"name": name}, "")

    exits = [row("FireSafetyAsset", f"Fire exit - Floor {n} North") for n in range(1, 4)]
    ground = row("place", "Fire Exit, Ground Floor North")
    trips = [row("AlarmEvent", f"Breaker trip - panel floor {n}") for n in (1, 1, 2, 3)]
    cycles = [row("ComplianceCheck", f"Fire door inspection (cycle -{n})") for n in range(3)]
    everything = [*exits, ground, *trips, *cycles]

    got = dict(
        (e.name, e.shown)
        for e, _ in bm._with_the_rows_like_them(
            [(ground, 0.9), (exits[0], 0.8), (trips[0], 0.7), (cycles[0], 0.6)], everything
        )
    )
    assert got[ground.name]["others_like_it"] == [exits[1].name, exits[2].name]
    assert "others_like_it" not in got[exits[0].name]  # named once
    assert "others_like_it" not in got[trips[0].name]
    assert "others_like_it" not in got[cycles[0].name]
    assert "others_like_it" not in ground.shown


def test_a_heading_that_leads_does_not_push_out_the_row_that_answers():
    """ "How often are the air filters changed?" was shown the heading of the schedule alone."""
    heading = bm.Entry("ServiceSchedule", "Planned service", ["x"], {"rows": 25, "fields": "x"}, "")
    change = bm.Entry("ServiceSchedule", "Filter change", ["x"], {"id": "SVC-11"}, "")
    lift = bm.Entry("ServiceSchedule", "Lift service", ["x"], {"id": "SVC-02"}, "")
    got = [e.name for e, _ in bm.chosen([(heading, 1.03), (change, 0.82), (lift, 0.63)])]
    assert got == ["Planned service", "Filter change"]
    assert [e.name for e, _ in bm.chosen([(heading, 1.03)])] == ["Planned service"]


def test_one_entry_far_ahead_does_not_hide_what_comes_right_behind_it():
    """ "Accessible in an emergency?" was shown one group of people and no provision (0.98, 0.78)."""
    ahead = (bm.Entry("StakeholderGroup", "People who need a level way", [""]), 0.98)
    behind = [(bm.Entry("place", f"Refuge {n}", [""]), 0.79 - n / 100) for n in range(3)]
    behind += [(bm.Entry("rule", f"Rule {n}", [""]), 0.76 - n / 100) for n in range(3)]
    far = (bm.Entry("log", "Far", [""]), 0.70)
    names = [e.name for e, _ in bm.chosen([ahead, *behind, far])]
    assert len(names) == bm._AT_LEAST and names[0] == "People who need a level way"
    assert "Refuge 0" in names and "Rule 0" in names and "Far" not in names
    # As many near ones as before are shown where there are enough of them.
    near = [(bm.Entry(f"s{n}", f"N{n}", [""]), 0.98 - n / 100) for n in range(9)]
    assert len(bm.chosen(near)) == bm._SHOWN


@pytest.mark.parametrize(
    "asked, wanted",
    [
        ("How does the system respond to high occupancy?", True),
        ("Does the building adjust the heating by itself?", True),
        ("What happens when a room gets too full?", True),
        ("What does the building do if the power fails?", True),
        ("Will it react to an open window?", True),
        ("How many people are in the building?", False),
        ("How do I adjust the chair in Room 2.01?", False),
        ("What happened on Tuesday?", False),
    ],
)
def test_what_a_building_does_when_something_happens_is_read_from_its_functions(asked, wanted):
    """ "How does the system respond to high occupancy?" was shown that people are counted only."""

    def function(name, score):
        return (bm.Entry("BuildingFunction", name, [""], {"functionInPlace": "yes"}), score)

    counted = function("People counted", 0.80)
    fresh, stopped = function("Fresh air follows the CO2", 0.74), function("Entry stopped", 0.72)
    far = function("Birds watched", 0.60)
    topic = (bm.Entry("topic", "Occupancy limits", [""], {"says": "x"}), 0.85)
    near, ranked = [topic, counted], [topic, counted, fresh, stopped, far]
    names = [e.name for e, _ in bm.with_what_it_does(asked, near, ranked)]
    more = ["Fresh air follows the CO2", "Entry stopped"] if wanted else []
    assert names == ["Occupancy limits", "People counted", *more]
