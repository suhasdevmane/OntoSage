# -*- coding: utf-8 -*-
"""Rooms that meet several needs at once, and what is said when a need is not recorded."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from orchestrator.services import record_registry as rr
from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import complete, loop, second_attempt, suitable
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Newest
from tests.building_files import runner
from tests.test_agent_toolbox import Policy, Reader, stat

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
NOW = datetime(2026, 8, 12, 9, 0)  # UTC, a Wednesday; 10:00 in the building
HEAD = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix o: <http://ontosage.org/capabilities#> . @prefix h: <http://ontosage.org/hbco#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
brick:Office rdfs:subClassOf brick:Location . brick:Conference_Room rdfs:subClassOf brick:Location .
brick:Restroom rdfs:subClassOf brick:Location .
b:L7 a brick:Floor ; rdfs:label "Level 7" . b:L8 a brick:Floor ; rdfs:label "Level 8" .
"""
#: room -> (class, floor, noise series)
ROOMS = {
    "7.01": ("Conference_Room", 7, "0000000a"),
    "7.02": ("Conference_Room", 7, "0000000b"),
    "7.03": ("Conference_Room", 7, "0000000c"),
    "7.04": ("Office", 7, "0000000d"),
    "7.05": ("Restroom", 7, "0000000e"),
    "8.01": ("Conference_Room", 8, None),
}
WAY_OUT = 'b:Exit7 a brick:Space ; rdfs:label "Fire Exit - North" ; brick:isPartOf b:L7 .'
NOISE = {"0000000a": 38.0, "0000000b": 52.0, "0000000c": 35.0, "0000000d": 30.0, "0000000e": 20.0}


def _turtle() -> str:
    out = [HEAD, WAY_OUT]
    for name, (kind, floor, series) in ROOMS.items():
        out.append(
            f'b:Room{name} a brick:{kind} ; rdfs:label "Room {name}" ; brick:isPartOf b:L{floor} .'
        )
        if series:
            out.append(
                f'b:n{series} a brick:Sound_Level_Sensor ; rdfs:label "Room {name} noise" ; '
                f"brick:hasLocation b:Room{name} ; ref:hasExternalReference b:r{series} . "
                f'b:r{series} ref:hasTimeseriesId "{series}" ; ref:storedAt b:main_store .'
            )
    out.append(
        """
b:Room7.01 h:roomCapacity 12 . b:Room7.02 h:roomCapacity 20 . b:Room7.03 h:roomCapacity 4 .
b:W1 a o:WorkspaceProfile ; rdfs:label "Small meeting room" ; o:recordId "W1" ; o:locatedInSpace b:Room7.01 ;
  o:isBookable "true" ; o:seatCount "8" ; o:noiseProfile "quiet" ; o:powerAccess "at every seat" .
b:W2 a o:WorkspaceProfile ; rdfs:label "Large meeting room" ; o:recordId "W2" ; o:locatedInSpace b:Room7.02 ;
  o:isBookable "false" ; o:noiseProfile "conversational" ; o:powerAccess "none" .
b:A1 a o:AVReadiness ; rdfs:label "Ceiling projector" ; o:recordId "A1" ; o:locatedInSpace b:Room7.01 ; o:recordStatus "ready" .
b:A2 a o:AVReadiness ; rdfs:label "Amplifier" ; o:recordId "A2" ; o:locatedInSpace b:Room7.02 ; o:recordStatus "ready" .
b:P1 a o:PublicEvent ; rdfs:label "Projector evening" ; o:recordId "P1" ; o:locatedInSpace b:Room7.03 ; o:startsAt "18:00" ; o:endsAt "20:00" .
b:S1 a o:TimetabledSession ; rdfs:label "Lecture" ; o:recordId "S1" ; o:locatedInSpace b:Room7.03 ; o:locationText "Room 7.03" ;
  o:timeProfile "Wednesday" ; o:startsAt "14:00" ; o:endsAt "15:00" .
"""
    )
    return "\n".join(out)


class Log:
    def __init__(self, rows=(), ok=True):
        self.rows, self.ok = list(rows), ok

    def build_overlap_window(self, kind, start, end, subject_uuids=None, limit=1000):
        self.asked = (kind, start, end)
        return "SELECT 1"

    async def execute_query(self, sql):
        return SimpleNamespace(success=self.ok, data=self.rows)


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


@pytest.fixture(scope="module")
def graph():
    from rdflib import Graph

    g = Graph()
    g.parse(data=_turtle(), format="turtle")
    return g


@pytest.fixture
def find(graph):
    def run(reader=None, events=None, policy=None, question="", **asked):
        async def classes():
            return [
                rr.RecordClass(n, n, 2, rr._terms_for(n, n, ""))
                for n in ("WorkspaceProfile", "AVReadiness", "PublicEvent", "TimetabledSession")
            ]

        box = tb.Toolbox(
            sparql=runner(graph),
            reader=reader or Reader(newest={u: Newest(v, NOW) for u, v in NOISE.items()}),
            record_classes=classes,
            namespace=NS,
            building_id="bx",
            tz="Europe/London",
            now=lambda: NOW,
            events=events,
            policy=policy,
            question=question,
        )
        return asyncio.run(box.call("find_rooms", asked))

    return run


def rooms(result):
    return [r["room"] for r in result.get("rooms", [])]


AT_TWO = {"free_from": "2026-08-12T14:00", "free_to": "2026-08-12T15:00"}


def _booked(room, status="confirmed"):
    from orchestrator.services.datasource_registry import derive_point_uuid

    return {
        "subject_uuid": derive_point_uuid("bx", "evt_subject", f"Room{room}"),
        "start_dt": datetime(2026, 8, 12, 13, 0),
        "end_dt": datetime(2026, 8, 12, 14, 0),
        "status": status,
    }


# ------------------------------------------------------------------ several needs together
def test_a_room_for_one_is_any_room(find):
    """A party of one left out each room whose size nobody recorded, and ordered the rest by it."""
    quiet = [{"quantity": "noise", "best": "lowest"}]
    alone = find(readings=quiet, seats=1)
    assert rooms(alone) == rooms(find(readings=quiet))
    assert "seats" not in str(alone["needs"]) and "or more" not in str(alone["needs"])


def test_an_office_nobody_asked_for_does_not_narrow_the_search(find):
    quiet = [{"quantity": "noise", "best": "lowest"}]
    sit = "Where would you suggest I sit for a long reading session?"
    got = find(question=sit, readings=quiet, kind="office")
    assert rooms(got) == rooms(find(readings=quiet)) and "every kind" in got["note_on_kind"]
    for asked in ("Which office is the quietest to work in now?", "and free after two?"):
        assert "note_on_kind" not in find(question=asked, readings=quiet, kind="office")


def test_a_room_to_book_is_one_that_can_be_booked(find):
    """BUG-1895: the model gave the seats and the hour, and left out that it is to be booked."""
    asked = "We are six and need a room we can book on Wednesday"
    got = find(question=asked, kind="meeting room", floor="7", seats=2)
    assert rooms(got) == ["Room 7.01"]  # 7.02 says it cannot be
    step = {"tool": "find_rooms", "status": tb.OK, "arguments": {"seats": 2}, "result": got}
    assert loop.focus([step])[0]["arguments"] == {"seats": 2, "features": ["bookable"]}
    assert "_also_asked" not in loop.for_the_model(got)
    # Said already, or not said at all: as the model gave it.
    assert "_also_asked" not in find(question=asked, features=["bookable"], floor="7")
    assert len(rooms(find(question="Is any free?", kind="meeting room", floor="7", seats=2))) > 1


def test_a_room_must_meet_every_need(find):
    result = find(
        readings=[{"quantity": "noise", "below": 45}],
        seats=6,
        features=["projector"],
        events=Log(),
        **AT_TWO,
    )
    assert result["status"] == tb.OK and rooms(result) == ["Room 7.01"]
    row = result["rooms"][0]
    assert row["noise"] == "38 dB" and row["holds"] == {"capacity": 12, "seats": 8}
    assert row["features"] == {"projector": "Ceiling projector (status: ready)"}
    assert row["free"] == "nothing booked or timetabled"
    assert [n["need"] for n in result["needs"]] == [
        "noise below 45 dB", "room for 6 or more", "free from 2026-08-12 14:00 to 2026-08-12 15:00",
        "projector",
    ]  # fmt: skip


def test_a_booking_or_a_lecture_takes_a_room_and_a_cancelled_booking_does_not(find):
    taken = find(kind="meeting room", floor="7", events=Log([_booked("7.01")]), **AT_TWO)
    assert rooms(taken) == ["Room 7.02"]  # 7.01 is booked and 7.03 has its lecture
    given_up = find(kind="meeting room", floor="7", events=Log([_booked("7.01", "cancelled")]),
                    **AT_TWO)  # fmt: skip
    assert rooms(given_up) == ["Room 7.01", "Room 7.02"]
    later = {"free_from": "2026-08-12T15:00", "free_to": "2026-08-12T16:00"}
    assert "Room 7.03" in rooms(find(kind="meeting room", floor="7", events=Log(), **later))


def test_the_best_room_comes_first_and_an_office_is_marked_as_one(find):
    result = find(readings=[{"quantity": "noise", "best": "lowest"}])
    assert rooms(result) == ["Room 7.04", "Room 7.03", "Room 7.01", "Room 7.02"]
    assert result["rooms"][0]["belongs_to_the_people_of_this"] == "office"
    assert result["not_an_office_or_laboratory"] == ["Room 7.03", "Room 7.01", "Room 7.02"]
    assert result["left_out"].startswith("2 rooms")  # the toilet, quietest of all, and the exit


def test_for_a_later_day_a_reading_orders_the_rooms_and_rules_none_out(find):
    """A quiet place for a day next week was refused for how loud it is now (30 December 2026)."""
    then = {"free_from": "2026-08-13T14:00", "free_to": "2026-08-13T15:00"}
    got = find(readings=[{"quantity": "noise", "below": 30}], events=Log(), floor="7", **then)
    assert got["status"] == tb.OK and rooms(got)[0] == "Room 7.04"  # the quietest of them now
    assert "says nothing of that day" in got["readings_are_of_now"]
    same_day = find(readings=[{"quantity": "noise", "below": 30}], events=Log(), floor="7", **AT_TWO)
    assert not rooms(same_day) and "readings_are_of_now" not in same_day


def test_a_period_gone_by_is_judged_by_its_own_readings(find):
    """BUG-1963: "empty but heated yesterday" was answered from the readings of now."""
    then = {"free_from": "2026-08-11T08:00", "free_to": "2026-08-11T18:00"}
    read = Reader(newest={u: Newest(99.0, NOW) for u in NOISE},
                  stats={u: stat(v) for u, v in NOISE.items()})  # fmt: skip
    got = find(reader=read, events=Log(), floor="7", readings=[{"quantity": "noise", "below": 45}],
               **then)  # fmt: skip
    assert {"Room 7.01", "Room 7.03", "Room 7.04"} == set(rooms(got))
    assert "the average of each room from 2026-08-11 08:00" in got["needs"][0]["note"]
    # A period that is still to come is judged by how the rooms are now.
    now = find(events=Log(), floor="7", readings=[{"quantity": "noise", "below": 45}], **AT_TWO)
    assert now["needs"][0]["note"] == "the newest reading of each room"


def test_a_reading_comes_with_the_range_recommended_for_it(find, monkeypatch):
    """BUG-1976: "heated" sets no limit, so the building's recommended range has to."""
    monkeypatch.setattr(
        tb.judgement, "recommended", lambda q, unit, _f: {"to": 50.0, "unit": unit, "source": "S"}
    )
    got = find(floor="7", readings=[{"quantity": "noise", "below": 50}])
    assert got["recommended_ranges"] == [
        {"quantity": "noise", "to": 50.0, "unit": "dB", "source": "S"}
    ]
    steps = [{"tool": "find_rooms", "arguments": {"readings": [{"below": 50}]}, "result": got}]
    assert second_attempt.limit_nobody_gave("Quiet, below 50 dB.", steps, "Which are quiet?") == ""


def test_more_rooms_than_are_listed_are_counted_by_floor(find, monkeypatch):
    monkeypatch.setattr(suitable, "SHOWN", 1)
    got = find(kind="meeting room", events=Log(), **AT_TWO)
    assert got["matched_per_floor"] == {"floor 7": 2, "floor 8": 1}
    assert "matched_per_floor" not in find(kind="meeting room", floor="7", events=Log(), **AT_TWO)


def test_a_kind_named_is_the_kind_returned(find):
    assert rooms(find(kind="restrooms", readings=[{"quantity": "noise", "below": 30}])) == [
        "Room 7.05"
    ]


# ------------------------------------------------------------------ what is not recorded
def test_a_room_with_nothing_recorded_is_neither_in_nor_out(find):
    result = find(kind="meeting room", seats=6)
    assert rooms(result) == ["Room 7.01", "Room 7.02"]
    assert result["may_meet_them"]["first"] == ["Room 8.01"]
    assert result["needs"][0]["rooms_with_nothing_recorded"] == 1


def test_a_need_nothing_records_is_named_and_filters_nothing(find):
    result = find(kind="meeting room", floor="7", seats=6, features=["whiteboard"])
    assert rooms(result) == ["Room 7.01", "Room 7.02"]
    assert result["could_not_check"][0].startswith("whiteboard: nothing is recorded")
    alone = find(features=["sauna"])
    assert alone["status"] == tb.NOTHING_MATCHED and "rooms" not in alone
    assert "no room can be chosen" in alone["note"]


def test_no_booking_log_and_no_timetable_is_not_a_free_room(graph):
    async def nothing(_query):
        return {"results": {"bindings": []}}

    box = tb.Toolbox(sparql=nothing, building_id="bx", now=lambda: NOW)
    here = [cat.Place(NS + "Room7.01", "room", "Room 7.01")]
    need = asyncio.run(box._need_of_being_free(here, *AT_TWO.values()))
    assert not need.met and "no booking log" in need.note
    assert suitable.combine(here, [need]).not_checked == [need]


def test_when_no_room_meets_them_all_the_near_ones_say_what_they_miss(find):
    result = find(floor="7", kind="meeting room", seats=10,
                  readings=[{"quantity": "noise", "below": 36}])  # fmt: skip
    assert result["status"] == tb.NOTHING_MATCHED and result["matched"] == 0
    missed = {r["room"]: r["does_not_meet"] for r in result["miss_one_need"]}
    assert (
        missed["Room 7.02"] == "noise below 36 dB" and missed["Room 7.03"] == "room for 10 or more"
    )


def test_when_every_room_misses_two_the_closest_are_still_named(find):
    """BUG-1922: "none meet all of those conditions", and nothing on how near any came."""
    result = find(floor="7", kind="meeting room", seats=500,
                  readings=[{"quantity": "noise", "below": 1}], **AT_TWO, events=Log([]))  # fmt: skip
    assert result["status"] == tb.NOTHING_MATCHED and result["miss_one_need"] == []
    assert result["closest_rooms"] and "closest" in result["note"]
    for row in result["closest_rooms"]:
        assert row["does_not_meet"] == ["noise below 1 dB", "room for 500 or more"]


def test_the_quietest_that_is_free_is_not_the_only_quiet_one(find):
    """Four quieter rooms were booked, and the answer was "the only quiet room" (BUG-1881)."""
    quiet = {"kind": "meeting room", "readings": [{"quantity": "noise", "best": "lowest"}]}
    first = rooms(find(**quiet))[0]
    result = find(**quiet, events=Log([_booked(first.split()[1])]), **AT_TWO)
    (noise, _free) = result["needs"]
    assert "rooms_that_meet_it" not in noise and "rules none out" in noise["no_limit_given"]
    if result["matched"] < suitable.FEW:
        assert first in [r["room"] for r in result["miss_one_need"]]
    limited = find(kind="meeting room", readings=[{"quantity": "noise", "below": 40}])
    assert "rooms_that_meet_it" in limited["needs"][0]


# ------------------------------------------------------------------ what a record says
def test_a_feature_is_read_from_a_field_a_value_or_a_name(find):
    seven = {"kind": "meeting room", "floor": "7"}
    assert rooms(find(features=["bookable"], **seven)) == ["Room 7.01"]  # 7.02 says false
    assert rooms(find(features=["quiet"], **seven)) == ["Room 7.01"]
    power = find(features=["power"], **seven)
    assert rooms(power) == ["Room 7.01"]  # 7.02 records "none"
    assert power["rooms"][0]["features"] == {"power": "powerAccess: at every seat"}


def test_an_event_about_projectors_is_not_a_projector(find):
    result = find(features=["projector"], kind="meeting room", floor="7")
    assert rooms(result) == ["Room 7.01"]
    assert "Room 7.03" in result["may_meet_them"]["first"]  # nothing says what it has


def test_the_capacities_are_read_once(graph, find, monkeypatch):
    from orchestrator.services import design_occupancy

    read, real = [], design_occupancy.declared_design_occupancy

    async def counted(run):
        read.append(1)
        return await real(run)

    monkeypatch.setattr(design_occupancy, "declared_design_occupancy", counted)
    assert rooms(find(seats=15)) == rooms(find(seats=15)) == ["Room 7.02"]
    assert len(read) == 1
    tb.forget_graph()  # an edit of the graph is seen at the next question
    find(seats=15)
    assert len(read) == 2


# ------------------------------------------------------------------ the call
def test_a_call_with_no_need_or_an_unreadable_one_does_not_run(find):
    for asked in (
        {},
        {"kind": "meeting room"},
        {"readings": ["quiet"]},
        {"readings": [{"below": 45}]},
        {"seats": "several"},
        {"free_to": "2026-08-12T14:00"},
    ):
        assert find(events=Log(), **asked)["status"] == tb.BAD_ARGUMENTS, asked
    assert find(floor="99", seats=2)["status"] == tb.NOT_FOUND
    assert find(events=Log(ok=False), **AT_TWO)["status"] == tb.FAILED


def test_a_policy_that_refuses_a_reading_stops_the_call(find):
    refused = find(
        readings=[{"quantity": "noise", "below": 45}], policy=Policy(refuse="staff only")
    )
    assert refused["status"] == tb.NOT_PERMITTED and "staff only" in refused["note"]


def test_a_feature_recorded_in_other_words_is_shown_in_them(find):
    """Asked for power sockets where the file says "powerAccess: at every seat"."""
    said = find(features=["projector", "power sockets"], kind="meeting room")
    assert rooms(said) == ["Room 7.01"]  # the need that could be checked still filters
    (note,) = said["could_not_check"]
    assert "power access (at every seat, none)" in note
    (other,) = find(features=["hearing loop"])["could_not_check"]
    assert "noise profile" in other and "power access" in other and "record" not in other[60:]


def test_a_feature_recorded_only_for_rooms_of_another_kind_names_them(find):
    (note,) = find(features=["projector"], kind="office")["could_not_check"]
    assert "Room 7.01" in note and "Leave out kind" in note


def test_a_room_free_at_two_is_free_from_two_for_an_hour(find):
    for given in ({}, {"free_to": "2026-08-12T14:00"}):
        said = find(free_from="2026-08-12T14:00", kind="meeting room", **given)
        assert said["needs"][0]["need"] == "free from 2026-08-12 14:00 to 2026-08-12 15:00"
        assert "Room 7.03" not in rooms(said)  # its lecture begins then


def test_two_orders_are_counted_the_same():
    """Quiet and bright: neither the quietest, which is dark, nor the brightest, which is loud."""
    here = [SimpleNamespace(iri=i, said=i, types=frozenset()) for i in ("dark", "both", "loud")]
    quiet = suitable.Need("noise", "noise", {i.iri: True for i in here})
    quiet.order = {"dark": 30.0, "both": 32.0, "loud": 60.0}
    bright = suitable.Need("light", "light", {i.iri: True for i in here})
    bright.order = {"dark": -40.0, "both": -480.0, "loud": -500.0}
    assert [r.iri for r in suitable.combine(here, [quiet]).meets] == ["dark", "both", "loud"]
    assert [r.iri for r in suitable.combine(here, [quiet, bright]).meets][0] == "both"


def test_the_order_the_rooms_are_in_is_said(find):
    asked = [{"quantity": "noise", "best": "lowest"}]
    result = find(readings=asked, kind="meeting room")
    assert result["best_first_by"] == "noise" and rooms(result)[0] == "Room 7.03"
    assert "best_first_by" not in find(features="projector", kind="meeting room")


def test_one_need_given_without_a_list_is_read(find):
    result = find(readings={"quantity": "noise", "below": 36}, kind="meeting room")
    assert rooms(result) == ["Room 7.03"]
    assert rooms(find(features="projector", kind="meeting room")) == ["Room 7.01"]


def test_the_loop_is_told_of_it_and_the_reader_what_was_looked_at(find):
    assert "find_rooms" in loop.SYSTEM_PROMPT and "find_rooms" in tb.TOOL_NAMES
    result = find(seats=6, features=["projector"])
    step = {"tool": "find_rooms", "arguments": {}, "status": result["status"], "result": result}
    assert second_attempt.looked_at([step]) == ["rooms by room for 6 or more, projector"]
    assert second_attempt.sources_from([step])[0]["kind"] == "building_model"


def test_a_booking_that_ends_as_the_period_starts_does_not_take_the_room(find):
    log = Log()
    find(events=log, **AT_TWO)
    kind, start, end = log.asked
    assert (kind, start, end) == ("booking", "2026-08-12 13:00:00", "2026-08-12 13:59:59")
    assert datetime.fromisoformat(end) - datetime.fromisoformat(start) < timedelta(hours=1)


def test_a_door_that_opens_on_power_loss_is_not_a_room_with_power(graph, find):
    """Only the field a building keeps for a feature answers for it, once it has one."""
    named = {r["room"]: r["features"]["power"] for r in find(features=["power"])["rooms"]}
    assert list(named) == ["Room 7.01"] and "at every seat" in named["Room 7.01"]


def test_a_kind_none_of_whose_rooms_will_do_offers_the_others(find):
    """ "Somewhere I can work with a projector" was looked up as an office, and none was found."""
    got = find(kind="office", features=["projector"])
    assert got["status"] == tb.NOTHING_MATCHED
    offered = got["rooms_of_other_kinds_that_meet_them_all"]
    assert [r["room"] for r in offered["first"]] == ["Room 7.01"]
    assert "rooms_of_other_kinds_that_meet_them_all" not in find(kind="office", seats=400)


@pytest.mark.parametrize(
    "given, best, read",
    [
        (45, "lowest", (45.0, "")),
        ("60 dB", "lowest", (60.0, "")),
        ("best", "lowest", (None, "lowest")),
        ("best", "highest", (None, "highest")),
        (None, "lowest", (None, "")),
        ("?", "lowest", (None, "")),
        ("", "lowest", (None, "")),
        (-2.5, "highest", (-2.5, "")),
    ],
)
def test_a_limit_given_as_a_word_asks_for_the_best(given, best, read):
    assert tb._limit_or_best(given, best) == read


def test_a_kind_is_also_what_the_building_lists_as_a_facility(graph):
    """A "study space" is a facility placed in rooms whose types say nothing of studying."""
    from rdflib import Graph

    g = Graph()
    g.parse(data=_turtle() + """
b:F1 a o:Amenity ; rdfs:label "Study area" ; o:locatedIn b:Room7.02 .
""", format="turtle")  # fmt: skip

    async def none():
        return []

    async def facilities(text):
        return [{"label": "Study area", "answer": ""}] if "study" in text.lower() else []

    held = tb.Toolbox(sparql=runner(g), record_classes=none, namespace=NS, building_id="bx",
                      reader=Reader(newest={u: Newest(v, NOW) for u, v in NOISE.items()}),
                      tz="Europe/London", now=lambda: NOW, capability_resolve=facilities)  # fmt: skip
    ask = {"kind": "study space", "readings": [{"quantity": "noise", "best": "lowest"}]}
    got = asyncio.run(held.call("find_rooms", ask))
    assert rooms(got) == ["Room 7.02"]
    # "All of these are laboratories, there are no study spaces" (BUG-1869).
    assert got["rooms"][0]["listed_as"] == "Study area" and "study space" in got["listed_as"]


@pytest.mark.parametrize(
    "reading, named",
    [
        ({"quantity": "noise", "limit": "best"}, ["limit"]),
        ({"quantity": "noise", "best": "quiet"}, None),
    ],
)
def test_a_limit_under_another_name_is_refused_and_not_passed_over(find, reading, named):
    """The first room of an unordered list was called the quietest (BUG-1889)."""
    result = find(readings=[reading])
    assert result["status"] == tb.BAD_ARGUMENTS and "lowest" in result["error"]
    assert result.get("not_known") == named


FREE_ON_7 = "Which rooms on the seventh floor are free from 2 to 3 this afternoon?"


@pytest.mark.parametrize(
    "question, given",
    [
        (FREE_ON_7, ["Room 7.02", "Room 7.04"]),
        ("How many bookings are there on floor 7 at 2?", None),
    ],
)
def test_the_bookings_of_a_floor_come_with_the_rooms_that_have_none(graph, question, given):
    """The model worked out the free rooms from the bookings and named nine of thirteen."""
    box = tb.Toolbox(
        sparql=runner(graph), reader=Reader(), namespace=NS, building_id="bx",
        tz="Europe/London", now=lambda: NOW, events=Log([_booked("7.01")]), question=question,
    )  # fmt: skip
    day = {"start": "2026-08-12T14:00", "end": "2026-08-12T15:00"}
    got = asyncio.run(box.call("query_events", {"kind": "booking", "place": "floor 7", **day}))
    free = got.get("rooms_with_nothing_booked")
    if given is None:
        assert free is None
        return
    # 7.01 is booked, 7.03 has a lecture, and nobody works in the toilet or the fire exit.
    assert free == {"how_many": 2, "of": 4, "rooms": given}
    steps = [{"tool": "query_events", "status": got["status"], "result": got}]
    left = complete.rooms_left_out(question, "Room 7.02 is free.", steps)
    assert left == "All 2: Room 7.02; Room 7.04."
    assert complete.rooms_left_out(question, "Rooms 7.02 and 7.04 are free.", steps) == ""


@pytest.mark.parametrize(
    "question, said",
    [
        ("Which rooms on the first floor are free this afternoon?", True),
        ("What rooms are available next Tuesday?", True),
        ("Which rooms are free and quiet this afternoon?", False),
        ("Which rooms are free for ten people?", False),
        ("Is Room 7.02 free?", False),
    ],
)
def test_only_a_question_about_being_free_gets_the_rooms_without_a_booking(question, said):
    assert complete.asks_only_what_is_free(question) is said


def test_the_rooms_beyond_the_ones_described_are_named():
    many = [cat.Place(iri=f"{NS}R{n}", label=f"Room {n}", kind="room") for n in range(101, 116)]
    need = suitable.Need("free", "free", met={r.iri: True for r in many})
    found = suitable.combine(many, [need])
    got = suitable.result_of(found, [need], 15, 0, "the building", (tb.OK, tb.NOTHING_MATCHED))
    assert len(got["rooms"]) == suitable.SHOWN and len(got["all_that_meet_it"]) == 15
    steps = [{"tool": "find_rooms", "status": tb.OK, "result": got}]
    twelve = ", ".join(r["room"] for r in got["rooms"])
    left = complete.rooms_left_out("Which rooms are free now?", f"Free: {twelve}.", steps)
    assert left.startswith("All 15: Room 101; ") and "Room 115" in left
