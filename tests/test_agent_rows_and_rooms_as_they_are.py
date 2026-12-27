# -*- coding: utf-8 -*-
"""A record is told by its own words, a month by its own figures, and several rooms are measured.

Ten conversations nobody had tuned on were asked of the running building (27 December 2026). Three
contracts that had ended were named with the subjects of three others; "what did the building cost
last month?" was told that the 24 cost lines are "all for other periods"; and the labs of a floor,
with nine kinds of sensor in each, were said to have no stored readings.
"""

import asyncio
from datetime import datetime

import pytest

from orchestrator.services import record_registry as rr
from orchestrator.services.agent import another_period, closures, complete
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import of_which_row
from orchestrator.services.agent import question_notes as qn
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import toolbox as tb
from tests.building_files import runner
from tests.test_agent_toolbox import Reader

pytestmark = pytest.mark.unit

NS = "http://example.org/w#"
NOW = datetime(2026, 12, 27, 13, 0)
TTL = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix o: <http://ontosage.org/capabilities#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:Works a brick:Building ; rdfs:label "The Works" .
b:F2 a brick:Floor ; rdfs:label "Floor 2" ; brick:isPartOf b:Works .
b:R21 a brick:Laboratory ; rdfs:label "Room 2.01" ; brick:isPartOf b:F2 .
b:R22 a brick:Laboratory ; rdfs:label "Room 2.02" ; brick:isPartOf b:F2 .
b:R23 a brick:Office ; rdfs:label "Room 2.03" ; brick:isPartOf b:F2 .
b:t1 a brick:Air_Temperature_Sensor ; brick:hasLocation b:R21 ; ref:hasExternalReference b:x1 .
b:t2 a brick:Air_Temperature_Sensor ; brick:hasLocation b:R22 ; ref:hasExternalReference b:x2 .
b:t3 a brick:Air_Temperature_Sensor ; brick:hasLocation b:R23 ; ref:hasExternalReference b:x3 .
b:x1 ref:hasTimeseriesId "00000001" ; ref:storedAt b:s .
b:x2 ref:hasTimeseriesId "00000002" ; ref:storedAt b:s .
b:x3 ref:hasTimeseriesId "00000003" ; ref:storedAt b:s .
b:k1 a o:Contract ; o:recordId "K-1" ; o:coveredScope "Lift maintenance and callout" ;
  o:effectiveFrom "2024-01-01" ; o:effectiveTo "2026-12-24" ; o:recordStatus "active" .
b:k2 a o:Contract ; o:recordId "K-2" ; o:coveredScope "Water hygiene monitoring and sampling" ;
  o:effectiveFrom "2025-01-01" ; o:effectiveTo "2027-03-29" ; o:recordStatus "active" .
b:c1 a o:CostLine ; rdfs:label "Electricity" ; o:recordId "C1" ; o:actualAmount "38150.4" ; o:financialPeriod "2026-08" .
b:c2 a o:CostLine ; rdfs:label "Cleaning" ; o:recordId "C2" ; o:actualAmount "31000.0" ; o:financialPeriod "2026-08" .
"""


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


def call(tool, question="", **arguments):
    from rdflib import Graph

    graph = Graph().parse(data=TTL, format="turtle")

    async def classes():
        named = (("Contract", "Contract"), ("CostLine", "Building cost line"))
        return [rr.RecordClass(n, label, 2, rr._terms_for(n, label, "")) for n, label in named]

    box = tb.Toolbox(
        sparql=runner(graph), reader=Reader(), record_classes=classes, namespace=NS,
        building_id="works", tz="Europe/London", now=lambda: NOW, question=question,
    )  # fmt: skip
    return asyncio.run(box.call(tool, arguments))


# --- a record and its own words --------------------------------------------------------------------


def test_a_contract_that_ended_is_handed_over_with_what_it_is_for():
    got = call("query_records", register="Contract")
    (ended,) = got["which_hold_now"]["over_and_still_marked_as_on"]
    assert (ended["id"], ended["what"]) == ("K-1", "Lift maintenance and callout")


@pytest.mark.parametrize(
    "answer, sent_back",
    [
        ("- **K\u20111** (Water hygiene monitoring and sampling) ended 2026\u201112\u201124", True),
        ("- **K-1** (Lift maintenance and callout) ended 2026-12-24", False),
        ("- **K-1** ended on 24 December 2026", False),
        ("K-1 ended, while K-2, water hygiene monitoring and sampling, runs to 2027", False),
        ("Water hygiene monitoring and sampling is under contract until 2027.", False),
    ],
)
def test_a_record_told_in_the_words_of_another_is_sent_back(answer, sent_back):
    """BUG-2360: the lift contract was called "water hygiene monitoring and sampling"."""
    step = {"tool": "query_records", "result": call("query_records", register="Contract")}
    told = of_which_row.told_of_another(answer, [step])
    assert bool(told) is sent_back
    if sent_back:
        assert "K-1" in told and "K-2" in told and "lift maintenance" in told


@pytest.mark.parametrize(
    "answer, sent_back",
    [
        (
            "The active contracts are:\n\n* Lift maintenance (2024-01-01 to 2026\u201112\u201124)",
            True,
        ),
        ("* Lift maintenance, to 2026-12-24, status active", True),
        ("* Lift maintenance ended on 2026-12-24 and is still marked active", False),
        ("The active contracts are:\n* Water hygiene (to 2027-03-29)", False),
        ("Lift maintenance ran from 2024-01-01 to 2026-12-24.", False),
        ("Still marked active although they are over:\n* Lift maintenance (to 2026-12-24)", False),
    ],
)
def test_a_contract_that_is_over_is_not_listed_as_active(answer, sent_back):
    step = {"tool": "query_records", "result": call("query_records", register="Contract")}
    told = of_which_row.over_and_called_current(answer, [step], "2026-12-27")
    assert bool(told) is sent_back


def test_a_question_mark_is_no_value_to_look_for():
    """{"coveredScope": "?"} found nothing among nine contracts, and the answer was made of the rest."""
    got = call("query_records", register="Contract", where={"coveredScope": "?"})
    assert (got["status"], got["matched"]) == (tb.OK, 2)
    assert "no value" in str(got.get("note", "")) + str(got.get("notes", ""))
    none = call("query_records", register="Contract", where={"recordStatus": "unknown"})
    assert none["status"] == tb.NOTHING_MATCHED


def _week(status, start, end, **figures):
    return {
        "tool": "read_period",
        "arguments": {"quantity": "electricity", "start": start, "end": end},
        "result": {"status": status, "from": start, "to": end, **figures},
    }


def test_the_week_that_was_read_is_given_beside_the_one_that_was_not():
    """BUG-2368: a week of readings and a week without; the answer was only the second."""
    steps = [
        _week("ok", "2026-12-07 00:00", "2026-12-13 23:59", total=8523.56),
        _week("no_rows_in_window", "2026-11-30 00:00", "2026-12-06 23:59"),
    ]
    only_none = "I couldn't find any electricity data for 30 November to 6 December."
    said = another_period.read_and_left_out(only_none, steps)
    assert "2026-12-07 to 2026-12-13 was read" in said
    both = f"From 7 to 13 December 8,524 kWh were used. {only_none}"
    assert another_period.read_and_left_out(both, steps) == ""
    assert another_period.read_and_left_out(only_none, steps[1:]) == ""
    assert another_period.read_and_left_out("It used 8,523.56 kWh.", steps[:1]) == ""


@pytest.mark.parametrize(
    "said, left",
    [
        (
            "The building is currently closed (24 Dec 2026 17:00 to 4 Jan 2027 07:00), so no new "
            "electricity readings are being taken. Floor 3 used most.",
            "The building is currently closed (24 Dec 2026 17:00 to 4 Jan 2027 07:00). "
            "Floor 3 used most.",
        ),
        (
            "The building is closed today, so no doors are in use.",
            "The building is closed today.",
        ),
        (
            "The building is closed until 4 January, so you cannot use the room before then.",
            "The building is closed until 4 January, so you cannot use the room before then.",
        ),
        (
            "Floor 3 uses 85 kWh at night. Because the building is closed from 24 December to 4 "
            "January, no current usage is recorded for that time.",
            "Floor 3 uses 85 kWh at night.",
        ),
        (
            "Because the building is closed, no meeting rooms can be used today.",
            "Because the building is closed, no meeting rooms can be used today.",
        ),
        (
            "Room 2.05 is closed. No readings were made.",
            "Room 2.05 is closed. No readings were made.",
        ),
    ],
)
def test_a_closure_is_no_reason_for_readings_to_stop(said, left):
    """BUG-2369: sensors go on in a closed building."""
    assert closures.not_the_reason(said) == left
    assert sa.in_plain_words(said, []) == left


@pytest.mark.parametrize(
    "question, named",
    [
        ("Anything I should worry about in the contracts?", ["Contract"]),
        ("Which incidents are still open?", ["IncidentRecord"]),
        ("What did the building cost to run?", []),
        ("Is there a cost line for the building?", ["BuildingCostLine"]),
        ("Where is the lift?", []),
    ],
)
def test_the_register_a_question_names_is_known(question, named):
    """BUG-2372: the contracts were judged from the three rows nearest to the question."""
    book = reg.Registers()
    book.rows = {"Contract": [], "IncidentRecord": [], "BuildingCostLine": []}
    book.titles = {
        "Contract": "Contract",
        "IncidentRecord": "Incident record",
        "BuildingCostLine": "Building cost line",
    }
    assert book.named_by(question) == named


@pytest.mark.parametrize(
    "question, of",
    [
        ("Which floor had the highest energy consumption at night?", "floors"),
        ("Which rooms use the most electricity overnight?", "rooms"),
        ("Which floor used the most electricity last night?", None),
        ("Which floor used the most power overnight on 20 December?", None),
        ("Which floor is quietest at night?", None),
    ],
)
def test_what_is_used_at_night_is_looked_up_at_once(question, of):
    """BUG-2373: 47 to 60 seconds while the model found its way to it."""
    looks = fa.lookups_known(question, [])
    if of is None:
        assert not any(a.get("from_time") == "22:00" for _t, a in looks)
        return
    assert looks[0][0] == "what_is_usual"
    assert looks[0][1]["of"] == of and looks[0][1]["quantity"] == "electricity"


def test_the_week_asked_about_before_makes_no_night_of_it():
    typed = "Which floor is worst at night?"
    full = "Which floor had the highest energy consumption at night last week?"
    assert fa.lookups_known(typed, [], full)[0][0] == "what_is_usual"


def test_what_was_used_at_night_in_half_a_week_is_said_to_be_of_half():
    """BUG-2374: 2,746 and 5,777 kWh given for a week whose readings cover 51 % of it."""
    week = {
        "status": "ok",
        "total": 8523.56,
        "total_covers": "51% of the period; the rest has no reading",
        "used_while_closed": {"amount": 2746},
        "used_while_open": {"amount": 5777},
    }
    steps = [{"tool": "read_period", "result": week}]
    said = "It used 2,746 kWh overnight and 5,777 kWh by day; the night is 32% of the total."
    assert "51% of the period" in complete.part_given_as_whole(said, steps)
    told = said + " The readings cover 51% of the week."
    assert complete.part_given_as_whole(told, steps) == ""
    of_the_week = "It used 2,746 kWh overnight. That is of 51% of the period."
    assert complete.part_given_as_whole(of_the_week, steps) == ""


def test_the_rooms_that_were_found_are_named():
    """BUG-2375: eleven rooms free on the first Monday after the closure, and none was named."""
    rooms = {"status": "ok", "rooms": [{"room": "Room 3.26"}, {"room": "Room 3.14"}]}
    steps = [
        {"tool": "find_rooms", "arguments": {"free_from": "2027-01-04T00:00"}, "result": rooms}
    ]
    shut = "The building is closed on Monday, so no rooms are available for five."
    said = complete.rooms_found_and_left_out(shut, steps)
    assert "Room 3.26, Room 3.14 free on 2027-01-04" in said
    named = f"{shut} On 4 January Room 3.26 is free."
    assert complete.rooms_found_and_left_out(named, steps) == ""
    assert complete.rooms_found_and_left_out("Two rooms suit you.", steps) == ""
    none = [{"tool": "find_rooms", "arguments": {}, "result": {"status": "nothing_matched"}}]
    assert complete.rooms_found_and_left_out(shut, none) == ""


def test_a_record_told_without_its_number_is_still_of_its_own_place():
    """BUG-2376: a spill in Room 2.05 was told as what was left running on Floor 3."""
    spill = {
        "id": "INC-2026-004",
        "name": "Chemical spill contained in a fume cupboard",
        "locationText": "Room 2.05 - Research Laboratory",
    }
    steps = [{"tool": "search_everything", "result": {"found": [{"nearest": [spill]}]}}]
    asked = "What could be left running on Floor 3?"
    wrong = "On Floor 3 only the LEV was left running, after a chemical spill was contained."
    assert "Room 2.05" in complete.a_record_of_another(asked, wrong, steps)
    right = f"None is recorded for Floor 3. In {spill['locationText']} the LEV was, after a spill."
    assert complete.a_record_of_another(asked, right, steps) == ""
    other = "Nothing on Floor 3 is recorded as left running."
    assert complete.a_record_of_another(asked, other, steps) == ""


def test_a_floor_given_as_the_kind_of_room_is_the_place(monkeypatch):
    """BUG-2377: "floor 3" as a kind found one telecoms room, and 0.94 people for 344."""
    from orchestrator.services.agent import usual

    seen = {}

    async def look(_tools, quantity, days, start, end, place, of, kind, lowest, top):
        seen.update(place=place, kind=kind)
        return {"status": "ok"}

    monkeypatch.setattr(usual, "look", look)
    call("what_is_usual", quantity="people", kind="floor 2")
    assert seen == {"place": "floor 2", "kind": ""}
    call("what_is_usual", quantity="people", kind="laboratory")
    assert seen == {"place": "", "kind": "laboratory"}
    ranked = call("rank_places", quantity="temperature", kind="Floor 2")
    assert ranked["within"] == "floor 2"


@pytest.mark.parametrize(
    "said, only",
    [
        ("floor 3", True), ("the ground floor", True), ("Level 12", True), ("2nd floor", True),
        ("floor", False), ("labs on floor 2", False), ("floor 3 offices", False), ("office", False),
    ],
)  # fmt: skip
def test_what_names_a_floor_and_nothing_else(said, only):
    assert bool(tb._ONLY_A_FLOOR_RE.match(said)) is only


@pytest.mark.parametrize(
    "question, told",
    [
        ("What could be left running on Floor 3?", True),
        ("What's still on in there at midnight?", True),
        ("What is using all that power?", True),
        ("What time does the lift stop running?", False),
        ("Is the ventilation running?", False),
    ],
)
def test_a_meter_tells_no_machine_apart(question, told):
    """BUG-2378: "what could be left running there?" was answered with the kWh of the floor."""
    assert ("tells no machine apart" in qn.cautions(question)) is told


def test_days_without_a_reading_are_told_when_reliability_is_asked():
    """BUG-2379: "none unreliable in December", with nothing stored in the first ten days of it."""
    from types import SimpleNamespace

    from orchestrator.services.agent import measured
    from orchestrator.services.agent.readings import Bucket

    start, end = datetime(2026, 12, 1), datetime(2026, 12, 27, 13, 0)

    def told(days):
        held = {"s1": [Bucket(n, 9, 20.0) for n in days]}
        tools = SimpleNamespace(
            _reader=Reader(buckets=held), _to_local=lambda at: f"{at:%Y-%m-%d %H:%M}"
        )
        point = SimpleNamespace(uuid="s1")
        return asyncio.run(measured._without(tools, [point], start, end))

    assert told(range(9, 27)) == "9 of 27 days: 2026-12-01 to 2026-12-09"
    assert told(n for n in range(27) if n not in (3, 5, 6)) == (
        "3 of 27 days: 2026-12-04, 2026-12-06 to 2026-12-07"
    )
    assert told(range(27)) == ""
    assert told([]) == "all 27 days looked at"


def test_the_period_a_question_on_reliability_names_is_the_one_looked_at():
    from types import SimpleNamespace

    from orchestrator.services.agent import measured

    now = datetime(2026, 12, 27, 13, 0)
    tools = SimpleNamespace(
        _now=lambda: now, _to_local=lambda at: f"{at:%Y-%m-%d %H:%M:%S}", tz="Europe/London"
    )
    asked = "Have any of them been unreliable in December?"
    assert measured._period_looked_at(tools, asked) == (datetime(2026, 12, 1), now)
    whenever = measured._period_looked_at(tools, "How reliable are the sensors?")
    assert whenever == (datetime(2026, 11, 27, 13, 0), now)


def test_a_closure_does_not_answer_how_it_usually_is():
    """BUG-2370: "How busy does that floor get in the afternoon?" -> "The building is closed now"."""
    closed = "The building is closed now, so Floor 3 is not open in the afternoon."
    asked = "How busy does Floor 3 get in the afternoon?"
    held = {"people": 40}
    said = sa.only_that_it_is_closed(asked, closed, [], held)
    assert "call what_is_usual (people)" in said
    read = [{"tool": "what_is_usual", "result": {"status": "ok"}}]
    assert sa.only_that_it_is_closed(asked, closed, read, held) == ""
    assert sa.only_that_it_is_closed("Is Floor 3 open now?", closed, [], held) == ""
    assert sa.only_that_it_is_closed(asked, closed, [], {}) == ""


@pytest.mark.parametrize("kind", ["extinguishers", "extinguisher", "Extinguishers"])
def test_a_kind_is_found_in_the_singular_and_the_plural(kind):
    """BUG-2367: 33 fire assets, none of the kind "extinguishers"; four are "extinguisher"."""
    book = reg.Registers()
    book.rows["Asset"] = [
        reg.Record(f"{NS}{n}", "Asset", n, {"assetKind": k})
        for n, k in (("E1", "extinguisher"), ("D1", "fire door"), ("G1", "glass"))
    ]
    kept = book.rows_where(book.rows["Asset"], "assetKind", kind)
    assert [r.label for r in kept.rows] == ["E1"]
    assert not book.rows_where(book.rows["Asset"], "assetKind", "sprinklers").rows


# --- a month nothing is recorded of ----------------------------------------------------------------


@pytest.mark.parametrize("period", ["2026-11", "November 2026"])
def test_what_is_held_of_another_month_is_given_as_that_months(period):
    """BUG-2361: "all for other periods", with August's costs held and not named."""
    asked = "What did the building cost to run last month?"
    got = call(
        "query_records", asked, register="Building cost line", where={"financialPeriod": period}
    )
    assert got["status"] == tb.NOTHING_MATCHED
    assert "the ones held are of 2026-08" in got["note"]
    assert len(got[another_period.SET_ASIDE]) == 2
    step = {"tool": "query_records", "result": got}
    assert another_period.given_as_asked("Electricity cost 38,150.40 last month.", [step])
    assert not another_period.given_as_asked("In August electricity cost 38,150.40.", [step])


def test_a_span_of_days_is_no_way_round_it():
    asked = "What did the building cost to run last month?"
    span = {"date_from": "2026-11-01 00:00", "date_to": "2026-11-30 23:59"}
    got = call(
        "query_records", asked, register="Building cost line", count_by="actualAmount", **span
    )
    assert "no row is of 2026-11: the ones held are of 2026-08" in got["note"]
    assert len(got[another_period.SET_ASIDE]) == 2
    held = {"date_from": "2026-08-01", "date_to": "2026-08-31"}
    assert call("query_records", register="Building cost line", **held)["status"] == tb.OK


def test_the_ends_of_a_month_that_is_named_may_be_said(monkeypatch):
    """ "No cost is recorded from 1 to 31 October" was sent back for its two dates."""
    from orchestrator.services import requested_interval as ri

    monkeypatch.setattr(ri, "building_local_now", lambda: NOW)
    for asked in ("Is that more than October?", "What did it cost in October?"):
        assert {"2026-10-01", "2026-10-31"} <= sa._ends_of_the_period(asked)
    assert "2026-05-31" not in sa._ends_of_the_period("May I open it?")


def test_a_month_that_is_held_is_filtered_as_before():
    got = call("query_records", register="Building cost line", where={"financialPeriod": "2026-08"})
    assert (got["status"], got["matched"]) == (tb.OK, 2)


# --- several rooms ---------------------------------------------------------------------------------


def test_what_is_measured_in_the_labs_of_a_floor():
    """BUG-2363: "no sensor here has stored readings", of four labs with nine kinds each."""
    got = call("what_is_measured", place="labs on floor 2")
    (line,) = got["quantities"]
    assert (line["quantity"], line["sensors"], line["rooms"]) == ("temperature", 2, 2)
    assert (line["unit"], got["sensors_in_all"]) == ("°C", 2)
    assert call("what_is_measured", place="floor 2")["sensors_in_all"] == 3


def test_that_room_is_the_one_read_before_and_no_quantity():
    asked = "What readings do we have for that room right now?"
    assert fa.lookups_known(asked, []) == []
    before = [{"tool": "read_period", "arguments": {"place": "Room 2.01", "quantity": "people"}}]
    assert fa.lookups_known(asked, before) == [("what_is_measured", {"place": "Room 2.01"})]


def test_the_unit_of_what_was_read_is_one_lookup():
    before = [{"tool": "read_period", "arguments": {"place": "floor 2", "quantity": "temperature"}}]
    got = fa.lookups_known("What's the unit?", before)
    assert got == [("what_is_measured", {"about": "temperature"})]
    assert fa.lookups_known("What unit serves the labs?", before) != got


# --- what is slow to find is looked for once -------------------------------------------------------


class _Counting(Reader):
    """Counts how often a series is asked for its first reading."""

    def __init__(self):
        super().__init__(beside=(None, datetime(2025, 1, 30, 16, 5)))
        self.asked = 0

    async def beside(self, point, start, end):
        self.asked += start.year < 2000
        return await super().beside(point, start, end)


def test_the_first_reading_of_a_sensor_is_looked_for_once(monkeypatch):
    """BUG-2365: 96 s for "how often do they report?", 67 of them on dates nobody had asked for."""
    from rdflib import Graph

    from orchestrator.services.agent import measured

    measured.forget()
    reader = _Counting()
    graph = Graph().parse(data=TTL, format="turtle")
    box = tb.Toolbox(
        sparql=runner(graph), reader=reader, namespace=NS, building_id="works",
        tz="Europe/London", now=lambda: NOW, question="How often do they report?",
    )  # fmt: skip
    asyncio.run(box.call("what_is_measured", {}))
    assert reader.asked == 0
    box.question = "What data do you have, and how far back does it go?"
    for _ in range(2):
        got = asyncio.run(box.call("what_is_measured", {}))
        assert got["quantities"][0]["readings_since"] == "2025-01-30"
    assert reader.asked == measured._ASKED
    measured.forget()


@pytest.mark.parametrize(
    "refusal, offered",
    [
        ("'2.05' does not exist in this building, so there is nothing to report about it.", True),
        ("'swimming pool' does not exist in this building, so there is nothing here.", False),
        ("That referent does not exist in this building.", False),
    ],
)
def test_a_room_that_is_not_there_comes_with_the_nearest_ones(monkeypatch, refusal, offered):
    from rdflib import Graph

    box = tb.Toolbox(
        sparql=runner(Graph().parse(data=TTL, format="turtle")), reader=Reader(), namespace=NS,
        building_id="works", tz="Europe/London", now=lambda: NOW,
    )  # fmt: skip

    async def live(*_a, **_k):
        return box

    monkeypatch.setattr(tb.Toolbox, "live", live)
    monkeypatch.setattr(fa, "enabled", lambda: True)
    got = asyncio.run(fa.with_the_nearest_rooms(refusal))
    assert (got != refusal) is offered and got.startswith(refusal)
    if offered:
        assert "Room 2.03 and Room 2.02" in got
    monkeypatch.setattr(fa, "enabled", lambda: False)
    assert asyncio.run(fa.with_the_nearest_rooms(refusal)) == refusal


@pytest.mark.parametrize(
    "said",
    [
        "The \u201cwhat_is_wrong_now\u201d report lists 34 sensors.",
        'The "what_is_wrong_now" report lists 34 sensors.',
        "The `what_is_wrong_now` tool lists 34 sensors.",
    ],
)
def test_a_tool_named_in_quotation_marks_is_put_in_plain_words(said):
    """ "The \u201cthe building's records\u201d report lists 34 sensors" was told to a person."""
    assert sa.in_plain_words(said, []) == "The building's records lists 34 sensors."
