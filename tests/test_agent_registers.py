"""The registers as the tool loop reads them: every record, every field, over the class's rows.

Plan of 24 December 2026, step S1. The graph is a small one in memory and no test depends on
which building is active.
"""

import asyncio
import types
from datetime import datetime, timezone

import pytest
from rdflib import Graph

from orchestrator.services import record_registry as rr
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import toolbox as tb
from tests.building_files import runner

pytestmark = pytest.mark.unit

O = "http://ontosage.org/capabilities#"
TTL = f"""@prefix o: <{O}> . @prefix b: <http://example.org/b#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:P-1 a o:Permit , o:Record ; rdfs:label "Hot works, plant room" ; o:recordId "P-1" ;
  o:recordStatus "open" ; o:permitState "granted" ; o:issuedOn "2026-03-02" ;
  o:retrievedAt "2026-12-01T00:00:00" ; o:derivedFromDocument "permits.pdf" .
b:P-2 a o:Permit , o:Record ; rdfs:label "Roof access" ; o:recordId "P-2" ;
  o:recordStatus "closed" ; o:permitState "granted" ; o:issuedOn "2026-04-09T08:30:00" ;
  rdfs:comment "Harness was lent to the kitchen team" ;
  o:retrievedAt "2026-12-01T00:00:00" .
b:P-3 a o:Permit , o:Record ; rdfs:label "Hot works, kitchen" ; o:recordId "P-3" ;
  o:recordStatus "closed" ; o:permitState "lapsed" ; o:issuedOn "2026-05-20" ;
  o:retrievedAt "2026-12-01T00:00:00" .
b:J-7 a o:Job , o:Record ; rdfs:label "Renew the roof ladder" ; o:recordId "J-7" ; o:about "P-2" ;
  o:recordStatus "open" ; o:retrievedAt "2026-12-01T00:00:00" .
"""


@pytest.fixture(scope="module")
def book():
    graph = Graph()
    graph.parse(data=TTL, format="turtle")
    classes = [
        rr.RecordClass(n, n, k, rr._terms_for(n, n, ""))
        for n, k in (("Record", 4), ("Permit", 3), ("Job", 1))
    ]
    return asyncio.run(reg.Registers.load(runner(graph), classes))


def ids(rows):
    return [r.id for r in rows]


def test_what_was_written_beside_a_row_is_its_note(book):
    """BUG-2138: 22 registers held such lines, and no lookup gave one or could find by one."""
    from orchestrator.services.agent import by_meaning

    row = book.rows["Permit"][1]
    assert row.shown()["note"] == "Harness was lent to the kitchen team"
    assert ids(book.rows_where(book.rows["Permit"], "borrowed by", "kitchen team").rows) == ["P-2"]
    texts = [e.texts for e in by_meaning.of_registers(book, {}) if e.name == "Roof access"]
    assert "Roof access. Harness was lent to the kitchen team" in texts[0]


def test_a_record_belongs_to_its_own_register_and_not_the_class_it_inherits(book):
    assert {k: ids(v) for k, v in book.rows.items()} == {"Permit": ["P-1", "P-2", "P-3"], "Job": ["J-7"]}  # fmt: skip


def test_a_name_finds_its_record_and_half_a_name_finds_none(book):
    assert ids(r for r, _ in book.find("roof access")) == ["P-2"]
    assert ids(r for r, _ in book.find("p-2")) == ["P-2"]
    # Two permits are for hot works; both come back, and neither is chosen here.
    assert ids(r for r, _ in book.find("hot works")) == ["P-3", "P-1"]
    assert book.find("roof garden party") == []
    assert ids(book.linked_to(book.rows["Permit"][1])) == ["J-7"]


def test_a_name_also_brings_the_other_registers_that_say_its_words(book):
    """The examination of a lift is filed under another name than its status (BUG-1882)."""
    (row,) = book.saying("the roof", but={"Permit"})
    assert (row["id"], row["records_like_it"]) == ("J-7", 1)
    assert book.saying("roof", but={"Permit", "Job"}) == []
    assert book.saying("roof ladder 3", but={"Permit"})[0]["id"] == "J-7"  # numbers differ
    assert book.saying("roof garden", but={"Permit"}) == [] == book.saying("3")


def test_a_value_filed_under_another_field_is_found_there_and_said(book):
    rows = book.rows["Permit"]
    direct = book.rows_where(rows, "record status", "closed")
    assert ids(direct.rows) == ["P-2", "P-3"] and not direct.note
    moved = book.rows_where(rows, "record status", "granted")
    assert ids(moved.rows) == ["P-1", "P-2"] and "permitState" in moved.note
    none = book.rows_where(rows, "record status", "stolen")
    assert none.rows == [] and "no row has the value" in none.note


def test_rows_are_dated_by_the_field_that_tells_them_apart(book):
    rows = book.rows["Permit"]
    assert book.date_field(rows) == "issuedOn"  # retrievedAt is the same on every row
    assert ids(book.between(rows, "issuedOn", "2026-03-02", "2026-04-09")) == ["P-1", "P-2"]
    # A row that gives only a day is inside a period that begins at its midnight.
    day = ("2026-03-02T00:00", "2026-03-02T23:59")
    assert ids(book.between(rows, "issuedOn", *day)) == ["P-1"]
    # A row that gives a time is held to it.
    assert ids(book.between(rows, "issuedOn", "2026-04-09T09:00", "2026-04-09T23:59")) == []


def test_how_a_record_was_filed_is_not_shown_as_what_it_says(book):
    shown = book.rows["Permit"][0].shown()
    assert shown["name"] == "Hot works, plant room" and shown["permitState"] == "granted"
    assert "derivedFromDocument" not in shown and "retrievedAt" not in shown


def test_a_graph_change_drops_everything_held_from_the_graph(monkeypatch):
    dropped = []
    monkeypatch.setattr(tb.cat, "invalidate", lambda: dropped.append("map"))
    monkeypatch.setattr(tb.reg, "invalidate", lambda: dropped.append("registers"))
    monkeypatch.setattr(rr, "clear_cache", lambda: dropped.append("classes"))
    tb.forget_graph()
    assert dropped == ["map", "registers", "classes"]


def test_the_console_drops_them_too():
    from pathlib import Path

    source = Path("orchestrator/main.py").read_text(encoding="utf-8")
    body = source.split("async def _after_graph_change", 1)[1].split("\n@app.", 1)[0]
    assert "forget_graph()" in body


def test_a_place_is_the_same_place_with_and_without_its_space():
    """ "Room 3.27" to a reader is "Room3.27" in the graph: 8 of 13 timetable misses (part B)."""
    rows = [
        reg.Record(
            "s1", "Session", "Law", {"locatedInSpace": "Room3.27", "text": "Room 3.27 — Lab"}
        ),
        reg.Record(
            "s2", "Session", "Art", {"locatedInSpace": "Room3.2", "text": "Room 3.2 — Hall"}
        ),
    ]
    book = reg.Registers()
    assert [r.iri for r in book.rows_where(rows, "locatedInSpace", "Room 3.27").rows] == ["s1"]
    # A field the register does not have: the value is looked for in the ones it does.
    assert [r.iri for r in book.rows_where(rows, "room", "Room 3.2").rows] == ["s2"]
    assert [r.iri for r in book.rows_where(rows, "room", "Hall").rows] == ["s2"]
    # A field it does have is not widened to words inside another.
    assert book.rows_where(rows, "locatedInSpace", "Hall").rows == []


def test_the_words_a_record_does_not_say_are_named(book):
    record = book.rows["Permit"][1]
    assert book.words_missing("roof access permit", record) == []
    assert book.words_missing("helipad roof access", record) == ["helipad"]


def test_the_registers_that_hold_a_thing_are_named_with_the_state_it_is_in():
    """BUG-1923: "none" came from a register with no fire door in it; two others hold them."""
    doors = Graph()
    doors.parse(
        data=f"""@prefix o: <{O}> . @prefix b: <http://example.org/b#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:D-1 a o:Door ; rdfs:label "East lobby" ; o:kind "fire door" ; o:recordStatus "active" ; o:failStateOnPowerLoss "fail closed" .
b:D-2 a o:Door ; rdfs:label "West lobby" ; o:kind "fire door" ; o:recordStatus "defective" .
b:D-3 a o:Door ; rdfs:label "Side gate" ; o:kind "gate" ; o:recordStatus "active" .
b:I-1 a o:Incident ; rdfs:label "Fire door wedged open" ; o:recordStatus "closed" .
b:S-1 a o:Status ; rdfs:label "Pump" ; o:statusValue "failed" .
""",
        format="turtle",
    )
    classes = [
        rr.RecordClass(n, n, k, rr._terms_for(n, n, ""))
        for n, k in (("Door", 3), ("Incident", 1), ("Status", 1))
    ]
    book = asyncio.run(reg.Registers.load(runner(doors), classes))
    assert book.holding("fire doors", {"Status"}) == [
        {"register": "Door", "rows": 2, "where": {"kind": "fire doors"},
         "recordStatus": {"active": 1, "defective": 1}},
        {"register": "Incident", "rows": 1, "recordStatus": {"closed": 1}},
    ]  # fmt: skip
    assert book.holding("lifts", {"Status"}) == [] and book.holding("ab") == []

    async def held():
        return book, classes

    tools = tb.Toolbox(sparql=runner(doors), reader=None, namespace="http://example.org/b#")
    tools._book = held
    # Asked for as a record, the kind brings the register whose rows are of it, with its states.
    found = asyncio.run(tools.find_record("Fire door wedged open"))
    assert "other_registers_that_hold_it" not in found
    found = asyncio.run(tools.find_record("fire door"))
    assert [h["register"] for h in found["other_registers_that_hold_it"]] == ["Door"]
    assert found["other_registers_that_hold_it"][0]["recordStatus"] == {"active": 1, "defective": 1}


def test_a_passage_comes_with_the_states_of_the_register_it_is_from(book):
    """BUG-1932: "all routes are open" was read off a passage; two were restricted, one closed."""
    assert book.written_in(["permits"]) == [
        {"register": "Permit", "rows": 3, "recordStatus": {"closed": 2, "open": 1}}
    ]
    assert book.written_in(["Permits.pdf", "", None])[0]["rows"] == 3
    assert book.written_in(["house rules"]) == []

    async def held():
        return book, []

    async def search(query):
        return [{"doc_name": "permits", "score": 0.6, "text": "| P-1 | open |"}]

    tools = tb.Toolbox(sparql=None, reader=None, document_search=search)
    tools._book = held
    found = asyncio.run(tools.search_documents("hot works"))
    assert (
        list(found)[1] == "registers_in_these_documents" and "query_records" in found["read_next"]
    )


def test_a_list_names_the_few_rows_that_are_in_another_state():
    """BUG-1935: of sixteen routes "all are open except one" was said; three were not open."""
    states = ["open"] * 9 + ["restricted", "closed", "restricted"]
    rows = [reg.Record(f"b#R-{n}", "Route", f"Route {n}", {"recordStatus": s, "isStepFree": "true"})
            for n, s in enumerate(states)]  # fmt: skip
    book = reg.Registers()
    said = book.states_of(rows)
    assert said["states"] == {"recordStatus": {"open": 9, "restricted": 2, "closed": 1}}
    apart = said["rows_in_another_state_than_most"]
    assert [(r["name"], r["recordStatus"]) for r in apart] == [
        ("Route 9", "restricted"), ("Route 10", "closed"), ("Route 11", "restricted"),
    ]  # fmt: skip
    # Nothing to tell apart, or a list short enough to be read whole.
    assert book.states_of(rows[:9]) == {} and book.states_of(rows[8:11]) == {}
    # Half of the rows are not "the few".
    assert "rows_in_another_state_than_most" not in book.states_of(rows[7:])

    async def held():
        return book, []

    book.rows["Route"], book.titles["Route"] = rows, "Route"
    tools = tb.Toolbox(sparql=None, reader=None)
    tools._book = held
    found = asyncio.run(tools.query_records("Route"))
    assert list(found).index("states") < list(found).index("rows")


def test_a_period_nobody_asked_about_does_not_hide_rows():
    """BUG-1938: the model looked at this month alone, and two of three faults were missed."""
    rows = [
        reg.Record(f"b#E-{n}", "Provision", f"Chair {n}", {"checkedOn": day, "recordStatus": s})
        for n, (day, s) in enumerate(
            [("2026-08-02", "defective"), ("2026-12-03", "active"), ("2026-12-09", "active")]
        )
    ]
    book = reg.Registers()
    book.rows["Provision"], book.titles["Provision"] = rows, "Provision"

    async def held():
        return book, []

    tools = tb.Toolbox(sparql=None, reader=None, question="Are the chairs in order?")
    tools._book = held
    ask = {"date_from": "2026-12-01", "date_to": "2026-12-31"}
    tools.alone = True
    found = asyncio.run(tools.query_records("Provision", **ask))
    assert found["matched"] == 3 and "names no period" in found["note"]
    # A turn before may have named one, and so may the question.
    tools.alone = False
    assert asyncio.run(tools.query_records("Provision", **ask))["matched"] == 2
    # Nobody named one in the turns before: "what are we doing to improve?" was looked up for this
    # year and answered with one target of eight.
    tools.asked_before = "How are the chairs? Do we have a certificate for that?"
    assert asyncio.run(tools.query_records("Provision", **ask))["matched"] == 3
    tools.asked_before = "How were the chairs last month?"
    assert asyncio.run(tools.query_records("Provision", **ask))["matched"] == 2
    tools.alone, tools.question = True, "Which chairs were checked this month?"
    assert asyncio.run(tools.query_records("Provision", **ask))["matched"] == 2


@pytest.mark.parametrize(
    "question, start, named",
    [
        ("Which contracts are coming to an end?", "2026-12-26", ["K-2", "K-1"]),
        ("Which contracts are in force?", "2026-12-26", None),
        ("Which contracts will end after March?", "2027-03-01", ["K-2", "K-1"]),
        ("Which contracts ended this year?", "2026-01-01", None),
    ],
)
def test_what_ran_out_just_before_a_period_from_now_is_given_with_it(question, start, named):
    """The lift contract had ended two days before, "Active" in its row, and was not named."""
    rows = [
        reg.Record(
            f"b#K-{n}",
            "Contract",
            f"K-{n}",
            {"effectiveFrom": "2024-01-01", "effectiveTo": end, "recordStatus": "Active"},
        )
        for n, end in enumerate(["2026-05-03", "2026-10-25", "2026-12-24", "2027-03-29"])
    ]
    book = reg.Registers()
    book.rows["Contract"], book.titles["Contract"] = rows, "Contract"

    async def held():
        return book, []

    tools = tb.Toolbox(sparql=None, reader=None, question=question)
    tools._book, tools._now = held, lambda: "2026-12-26 11:50"
    found = asyncio.run(
        tools.query_records(
            "Contract", date_field="effectiveTo", date_from=start, date_to="2027-12-31"
        )
    )
    gone = found.get("ran_out_shortly_before_this_period")
    assert (gone and ["K-" + r["id"][-1] for r in gone["rows"]]) == named


@pytest.mark.parametrize(
    "question, matched",
    [
        ("Is there unusual access late at night?", 3),  # the hours of every night
        ("Who was refused at the doors?", 3),
        ("Is there unusual access tonight?", 0),
        ("Who was refused last night?", 0),
    ],
)
def test_a_long_log_that_ended_before_the_period_nobody_named_is_read_whole(
    monkeypatch, question, matched
):
    """A log that ends in September was read for December, and "none" was told of all of it."""
    rows = [
        reg.Record(f"b#D-{n}", "Entry", f"Entry {n}", {"happenedOn": f"2026-09-0{n}T23:10:00"})
        for n in (1, 2, 3)
    ]
    book = reg.Registers()
    book.rows["Entry"], book.titles["Entry"] = rows, "Entry"

    async def held():
        return book, []

    monkeypatch.setattr(tb, "MAX_ROWS", 2)  # more rows than are ever given whole
    tools = tb.Toolbox(sparql=None, reader=None, question=question)
    tools._book, tools.alone = held, True
    found = asyncio.run(tools.query_records("Entry", date_from="2026-12-01", date_to="2026-12-31"))
    assert found["matched"] == matched
    assert ("they run 2026-09-01" in found["note"]) is bool(matched)


def test_a_named_field_that_holds_no_date_does_not_date_the_rows():
    """A session's "startsAt" is 09:00 and its day is in another field; none ever matched."""
    rows = [
        reg.Record("T-1", "Session", "One", {"startsAt": "09:00", "heldOn": "2026-10-05"}),
        reg.Record("T-2", "Session", "Two", {"startsAt": "11:00", "heldOn": "2026-10-06"}),
    ]
    assert reg.Registers.date_field(rows, "startsAt") == "heldOn"
    assert reg.Registers.date_field(rows, "heldOn") == "heldOn"


def test_a_record_is_named_only_by_its_whole_name(book):
    def named(text):
        return [r.id for r in book.named_in_full(text)]

    assert named("Who signed the hot works permit for the plant room?") == []
    assert named("Is the hot works, plant room permit still valid?") == ["P-1"]
    assert named("When does Roof access end, and when do we renew the roof ladder?") == [
        "J-7",
        "P-2",
    ]
    assert named("How do I get to the roof?") == []


@pytest.mark.parametrize(
    "fields, ends",
    [
        ({"inspectionIntervalDays": "180", "lastVisited": "2026-06-16"}, "2026-12-13"),
        ({"reviewEveryMonths": "1", "lastReviewed": "2026-01-31"}, "2026-02-28"),
        ({"testIntervalYears": "5", "lastTested": "2024-02-29T09:00:00"}, "2029-02-28"),
        # Its own date is used where a record holds several.
        (
            {
                "inspectionIntervalWeeks": "2",
                "lastInspected": "2026-06-01",
                "lastVisited": "2026-06-20",
            },
            "2026-06-15",
        ),
        ({"serviceIntervalDays": "90", "lastSeen": "2026-06-01", "lastMoved": "2026-05-01"}, ""),
        ({"inspectionIntervalDays": "180"}, ""),
        ({"attendanceDays": "180", "lastVisited": "2026-06-16"}, ""),
    ],
)
def test_an_interval_says_when_it_runs_out(fields, ends):
    """BUG-1874: asked whether a lift was overdue, two runs added 180 days up wrongly twice."""
    shown = reg.Record("A-1", "Asset", "Lift", fields).shown()
    said = [v for k, v in shown.items() if k.endswith("_runs_out_on")]
    assert [v[:10] for v in said] == ([ends] if ends else [])


def test_a_name_written_as_one_word_is_found_by_its_words():
    """ "Water point" was looked for in 50 states, and "WaterPoint_Floor2_b" was not found."""
    rows = [
        reg.Record(f"b#s_{of}", "Status", "", {"statusOf": of, "statusValue": state})
        for of, state in (("WaterPoint_Floor2_b", "out_of_service"), ("Lift_1", "operational"))
    ]
    book = reg.Registers()
    for name in ("statusOf", "name"):
        for said in ("water point", "Water points", "WaterPoint"):
            kept = book.rows_where(rows, name, said).rows
            assert [r.fields["statusOf"] for r in kept] == ["WaterPoint_Floor2_b"], (name, said)
    assert not book.rows_where(rows, "statusOf", "water").rows == rows


def test_a_state_recorded_before_an_empty_period_still_holds():
    """BUG-1941: "what is unavailable now?" was looked up as the states dated today: none."""
    from datetime import datetime

    states = ["operational"] * 8 + ["out_of_service", "degraded"]
    rows = [
        reg.Record(
            f"b#S-{n}", "Status", "",
            {"statusOf": f"Lift_{n}", "statusSource": f"desk {n % 3}", "statusValue": s,
             "statusObservedAt": "2026-08-09T08:00:00"},
        )
        for n, s in enumerate(states)
    ]  # fmt: skip
    book = reg.Registers()
    book.rows["Status"], book.titles["Status"] = rows, "Status"

    async def held():
        return book, []

    tools = tb.Toolbox(sparql=None, reader=None, now=lambda: datetime(2026, 8, 12, 9, 0))
    tools._book = held
    got = asyncio.run(tools.query_records("Status", date_from="2026-08-12", date_to="2026-08-12"))
    before = got["recorded_before_this_period"]
    assert got["matched"] == 0 and list(before["states"]) == ["statusValue"]
    apart = [(r["name"], r["statusValue"]) for r in before["rows_in_another_state_than_most"]]
    assert apart == [("Lift_8", "out_of_service"), ("Lift_9", "degraded")]
    # A period that is over says nothing about now.
    got = asyncio.run(tools.query_records("Status", date_from="2026-08-10", date_to="2026-08-11"))
    assert "recorded_before_this_period" not in got


def test_a_due_date_that_has_passed_is_said_to_have_passed():
    """BUG-1944: dates weeks past were listed under "no record is overdue"."""
    rows = [
        reg.Record("b#C-1", "Check", "Lamp test", {"dueDate": "2026-10-01T09:00:00", "recordStatus": "open"}),
        reg.Record("b#C-2", "Check", "Lamp test, last month", {"dueDate": "2026-09-01", "recordStatus": "done"}),
        reg.Record("b#C-3", "Check", "Leak check", {"dueDate": "2027-02-17", "recordStatus": "open"}),
        reg.Record("b#C-4", "Check", "Hose test", {"nextTestDue": "2026-09-20", "lastTested": "2026-09-21"}),
        reg.Record("b#C-5", "Check", "Door test", {"nextTestDue": "2026-09-20", "lastTested": "2026-03-21"}),
    ]  # fmt: skip
    late = reg.Registers.past_due(rows, "2026-12-25T21:00:00")["past_their_due_date"]
    assert [(r["name"], *list(r.values())[2:]) for r in late["rows"]] == [
        ("Door test", "2026-09-20"),
        ("Lamp test", "2026-10-01"),
    ]
    assert late["matched"] == 2 and "2026-12-25" in late["read_this"]
    assert reg.Registers.past_due(rows, "2026-09-19") == {}

    book = reg.Registers()
    book.rows["Check"], book.titles["Check"] = rows, "Check"

    async def held():
        return book, []

    tools = tb.Toolbox(sparql=None, reader=None, question="Which tests are overdue?")
    tools._book = held
    tools._now = lambda: datetime(2026, 12, 25, 21, tzinfo=timezone.utc)
    found = asyncio.run(tools.query_records("Check"))
    assert list(found).index("past_their_due_date") < list(found).index("rows")
    # The same when the model looks for the word: no row's status says it.
    none = asyncio.run(tools.query_records("Check", where={"recordStatus": "overdue"}))
    assert none["status"] == tb.NOTHING_MATCHED and none["past_their_due_date"]["matched"] == 2
    steps = [{"tool": "query_records", "arguments": {}, "result": found}]
    for denies in ("None of the checks is flagged as due, overdue or late.", "No test is overdue."):
        assert "Lamp test (due 2026-10-01)" in sa.objection_to(denies, steps, tools.question)
    for says in ("The lamp test and the door test are overdue.", "Two tests are overdue."):
        assert "past their due date" not in sa.objection_to(says, steps, tools.question)
    # Not said to somebody who asked who owns them.
    tools.question = "Who owns the lamps?"
    assert "past_their_due_date" not in asyncio.run(tools.query_records("Check"))


def test_the_name_of_a_register_asked_for_as_a_record_gives_its_rows(book):
    """BUG-1948: "no record named CoordinationFunction exists", of a register of fourteen."""

    async def held():
        return book, []

    tools = tb.Toolbox(sparql=None, reader=None)
    tools._book = held
    for name in ("Permit", "permits", "the permit register", "Permit records"):
        found = asyncio.run(tools.find_record(name))
        assert found["matched"] == 3 and "is a register" in found["note"], name
    assert "is a register" not in str(asyncio.run(tools.find_record("Roof access")))


def test_one_row_shown_of_several_comes_with_the_names_of_all():
    """BUG-1955: the one of two rows shown was given as the only one."""
    rows = [
        reg.Record(f"b#E-{n}", "Provision", name, {"kind": kind})
        for n, (name, kind) in enumerate(
            [("Point A", "assisted route"), ("Lift core", "assisted route"), ("Chair", "chair"),
             ("Refuge 1", "refuge"), ("Refuge 2", "refuge")]
        )
    ]  # fmt: skip
    book = reg.Registers()
    book.rows["Provision"], book.titles["Provision"] = rows, "Provision"
    (said,) = book.saying("assisted route")
    assert said["records_like_it"] == 2 and said["names_of_all"] == ["Point A", "Lift core"]
    assert list(said).index("names_of_all") < list(said).index("one_of_them")
    (alone,) = book.saying("chair")
    assert alone["name"] == "Chair" and "names_of_all" not in alone


def test_a_row_called_due_whose_day_has_passed_is_said_to_be_late_whatever_is_asked():
    """ "The biggest risks" had two that were "due", months after their day."""
    book = reg.Registers()
    book.rows["Risk"] = [
        reg.Record("b#R-1", "Risk", "Lone working", {"dueDate": "2026-09-20", "recordStatus": "due"}),
        reg.Record("b#R-2", "Risk", "Legionella", {"dueDate": "2027-02-02", "recordStatus": "current"}),
    ]  # fmt: skip
    book.titles["Risk"] = "Risk"

    async def held():
        return book, []

    tools = tb.Toolbox(sparql=None, reader=None, question="What are the biggest risks?")
    tools._book = held
    tools._now = lambda: datetime(2026, 12, 25, 21, tzinfo=timezone.utc)
    late = asyncio.run(tools.query_records("Risk"))["past_their_due_date"]
    assert [r["name"] for r in late["rows"]] == ["Lone working"]


def test_an_amount_is_shown_with_the_unit_and_the_currency_its_row_names():
    """ "moneySavedPerYear: 7687.0" beside "measureUnit: kWh" was told as 7,687 kWh."""
    row = reg.Record(
        "http://example.org/r#1",
        "Saving measure",
        "Fan drives",
        {
            "recordId": "SM-1",
            "measureUnit": "kWh",
            "measureCurrency": "EUR",
            "measureCost": "16800.0",
            "moneySavedPerYear": "7687.0",
            "expectedSavingPerYear": "27000.0",
            "paybackYears": "2.2",
            "recordVersion": "2026.1",
        },
    )
    shown = row.shown()
    assert shown["moneySavedPerYear"] == "7687 EUR" and shown["measureCost"] == "16800 EUR"
    assert shown["expectedSavingPerYear"] == "27000 kWh"
    assert shown["paybackYears"] == "2.2" and "measureUnit" not in shown
    assert row.shown(as_stored=True)["measureCost"] == "16800.0"


def test_the_unit_of_a_target_is_not_given_to_what_it_is_measured_from():
    row = reg.Record("http://example.org/r#2", "Target", "Gas", {
        "recordId": "T-1", "targetUnit": "% reduction", "targetValue": "40.0",
        "baselineValue": "742000.0"})  # fmt: skip
    assert row.shown()["targetValue"] == "40 % reduction"
    assert row.shown()["baselineValue"] == "742000.0"


def test_a_date_that_every_row_carries_is_that_of_the_document():
    """ "It started on 1 September", of a measure that was only approved."""

    def row(n, since):
        return types.SimpleNamespace(fields={"effectiveFrom": since})

    same = [row(n, "2026-09-01") for n in range(5)]
    assert reg.date_of_the_document(same) == "2026-09-01"
    assert reg.date_of_the_document(same[:4]) == ""  # so few may well have begun together
    assert reg.date_of_the_document([*same, row(5, "2026-10-01")]) == ""
    assert reg.date_of_the_document([row(n, "") for n in range(6)]) == ""


@pytest.mark.parametrize(
    "held, name",
    [
        ("no", "NOT in this building: Birds counted"),
        ("partly", "In a part of this building only: Birds counted"),
        ("yes", "Birds counted"),
        ("", "Birds counted"),
    ],
)
def test_the_name_of_a_function_says_that_the_building_does_not_have_it(held, name):
    """ "Birds, insects and other animals watched" was told as a fact of a building without it."""
    fields = {"recordId": "BF-1", **({"functionInPlace": held} if held else {})}
    row = reg.Record("http://x/1", "BuildingFunction", "Birds counted", fields)
    assert row.shown()["name"] == name
    assert row.shown(as_stored=True)["name"] == "Birds counted"
    # Copied back into a lookup it finds the same row.
    assert reg.without_that(name) == "Birds counted"
    book = reg.Registers()
    assert book.rows_where([row], "name", name).rows == [row]
    assert book.rows_where([row], "name", [name]).rows == [row]
