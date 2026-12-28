# -*- coding: utf-8 -*-
"""A sudden rise is told from a place that is always loud, and from a day that gets busy.

"Are there any sudden spikes in noise?" was answered with the newest readings. The building is
made up.
"""

import asyncio
from datetime import datetime, timedelta

import pytest

from orchestrator.services.agent import by_hour
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import spikes
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Bucket
from tests.test_agent_toolbox import Reader, runner

pytestmark = pytest.mark.unit

NS = "http://example.org/b#"
NOW = datetime(2026, 1, 14, 10, 30)  # winter: the building's clock is UTC
FIRST = 24 * 7  # the first hour of the last day


def day(hour):
    """A place that is quiet at night and loud by day."""
    return 40.0 + (15.0 if 8 <= hour % 24 < 18 else 0.0)


def course(extra=None, hours=FIRST + 24):
    """Eight days of one place; ``extra`` adds to single hours."""
    wobble = (0.0, 0.6, -0.5, 0.3, -0.2)
    return {i: day(i) + wobble[i % 5] + (extra or {}).get(i, 0.0) for i in range(hours)}


@pytest.mark.parametrize(
    "extra, many",
    [
        ({}, 0),  # the morning is louder than the night, as on every day
        ({FIRST + 3: 25.0}, 1),
        ({FIRST + 3: 25.0, FIRST + 4: 22.0}, 1),  # one that lasts is one
        ({FIRST + 3: 25.0, FIRST + 12: 25.0}, 2),
        ({FIRST + 3: -25.0}, 0),  # quieter than usual
        ({20: 25.0, 40: 25.0}, 0),  # it was the days before
        ({FIRST + i: 1.8 * i for i in range(12)}, 0),  # it crept up over half a day
    ],
)
def test_a_spike_is_sudden_and_far_above_the_same_hour_of_other_days(extra, many):
    found, _largest = spikes.rises(course(extra), FIRST, FIRST + 23)
    assert len(found) == many


def test_a_spike_that_lasts_gives_its_highest_hour():
    found, _ = spikes.rises(course({FIRST + 3: 22.0, FIRST + 4: 30.0}), FIRST, FIRST + 23)
    assert (found[0]["from"], found[0]["to"], found[0]["at"]) == (FIRST + 3, FIRST + 4, FIRST + 4)


def test_without_a_spike_the_largest_rise_is_known():
    found, largest = spikes.rises(course({FIRST + 5: 4.0}), FIRST, FIRST + 23)
    assert found == [] and largest["from"] == FIRST + 5


def test_the_place_that_rose_by_itself_is_looked_at_again():
    """Every room is louder at eight. The one that jumped at three must be among the few."""
    rooms = {f"r{i}": {h: day(h) + i * 0.1 for h in range(24)} for i in range(60)}
    rooms["r40"][3] += 12.0
    again = spikes.jumped(rooms)
    assert again[0] == "r40" and len(again) <= 12


def test_a_running_total_is_read_as_what_was_added():
    total = [Bucket(i, 12, 1000.0 + 5 * i + (30 if i >= 30 else 0)) for i in range(48)]
    hours = spikes._figures(total, True, 47)
    assert hours[30] == 35 and hours[29] == 5 and 47 not in hours  # that hour is not over


def _graph(rooms):
    from rdflib import Graph

    out = [
        f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:L7 a brick:Floor ; rdfs:label "Level 7" . brick:Office rdfs:subClassOf brick:Location ."""
    ]
    for name in rooms:
        out.append(
            f'b:Room{name} a brick:Office ; rdfs:label "Room {name}" ; brick:isPartOf b:L7 . '
            f"b:n{name} a brick:Temperature_Sensor ; "
            f'rdfs:label "Room {name} air temperature" ; brick:hasLocation b:Room{name} ; '
            f"brick:hasUnit unit:DEG_C ; ref:hasExternalReference b:r{name} . "
            f'b:r{name} ref:hasTimeseriesId "u-{name}" ; ref:storedAt b:main_store .'
        )
    g = Graph()
    g.parse(data="\n".join(out), format="turtle")
    return g


class ByHour(Reader):
    """Buckets cut from eight days of hours, for whatever window is asked."""

    begin = NOW.replace(minute=0) - timedelta(days=8)

    async def buckets(self, points, start, end, seconds, extremes=False):
        self.asked.append(([p.uuid for p in points], start))
        off, many = int((start - self.begin) / timedelta(hours=1)), int(
            (end - start).days * 24 + 24
        )
        cut = {
            p.uuid: [
                Bucket(i - off, 12, v, v, v)
                for i, v in self._buckets[p.uuid].items()
                if off <= i <= off + many and self.begin + timedelta(hours=i) < end
            ]
            for p in points
        }
        return cut, {}


def look(rooms, **asked):
    tb.forget_graph()
    reader = ByHour(buckets={f"u-{name}": hours for name, hours in rooms.items()})
    box = tb.Toolbox(
        sparql=runner(_graph(rooms)),
        reader=reader,
        namespace=NS,
        building_id="bx",
        tz="Europe/London",
        now=lambda: NOW,
    )
    got = asyncio.run(box.call("find_spikes", {"quantity": "temperature", **asked}))
    tb.forget_graph()
    return got, reader


def test_where_and_when_and_how_high():
    got, _ = look({"7.01": course(hours=193), "7.02": course({180: 25.0}, hours=193)})
    assert got["status"] == "ok" and got["number_of_spikes"] == 1
    one = got["spikes"][0]
    # Hour 180 from 10:00 on the 6th is 22:00 on the 13th.
    assert one["place"] == "Room 7.02" and one["in_the_hour_from"] == "2026-01-13 22:00"
    assert one["above_the_usual_by"] > 20 and one["goes_on"] is False


def test_none_is_an_answer_and_comes_with_the_largest_rise():
    got, _ = look({"7.01": course(hours=193), "7.02": course({180: 3.0}, hours=193)})
    assert got["number_of_spikes"] == 0 and "spikes" not in got
    assert got["largest_rise"]["place"] == "Room 7.02" and got["places_read"] == 2


def test_one_that_goes_on_now_says_so():
    got, _ = look({"7.01": course({191: 25.0, 192: 25.0}, hours=193)})
    assert got["spikes_going_on_now"] == 1 and got["spikes"][0]["goes_on"] is True


def test_the_days_before_are_read_for_a_few_rooms_only():
    """233 rooms over eight days took minutes."""
    rooms = {f"7.{i:02d}": course(hours=193) for i in range(1, 31)}
    rooms["7.09"] = course({185: 25.0}, hours=193)
    got, reader = look(rooms)
    assert got["places_read"] == 30 and got["spikes"][0]["place"] == "Room 7.09"
    assert [len(uuids) for uuids, _ in reader.asked] == [30, 12]


def test_a_step_too_small_to_notice_is_no_spike():
    even = {i: 20.0 for i in range(193)}
    got, _ = look({"7.01": {**even, 180: 21.0}})
    assert got["number_of_spikes"] == 0 and got["largest_rise"]["above_the_usual_by"] == 1
    got, _ = look({"7.01": {**even, 180: 26.0}})
    assert got["number_of_spikes"] == 1


def test_a_quantity_nobody_measures_is_said():
    got, _ = look({"7.01": course(hours=193)}, quantity="noise")
    assert got["status"] == "nothing_matched"


@pytest.mark.parametrize(
    "question, quantities",
    [
        ("Are there any sudden spikes in noise?", ["noise"]),
        ("Has water use jumped up?", ["water"]),
        ("Have there been any energy spikes on floor 2?", ["electricity"]),
        ("Has the air quality dropped suddenly?", ["CO2", "volatile organic compounds", "PM2.5"]),
        # What one would do, cause or mean; protection; a warning asked for; a fall.
        ("What happens if noise spikes?", []),
        ("Why did the CO2 spike yesterday?", []),
        ("Is there any surge protection for the electricity?", []),
        ("Can you alert me when noise spikes?", []),
        ("Are there any sudden drops in temperature?", []),
        ("How loud is it in the atrium?", []),
    ],
)
def test_what_asks_for_sudden_rises(question, quantities):
    assert spikes.of_what(question) == quantities
    assert bool(spikes.context(question)) is bool(quantities)


def test_the_place_and_the_day_of_the_question_are_kept():
    (name, args), *more = fa.lookups_known("Was there a spike in CO2 on floor 3 yesterday?", [])
    assert name == "find_spikes" and args["place"] == "floor 3" and not more
    assert args["start"].endswith("00:00") and args["end"].endswith("23:59")


def test_this_room_is_asked_for_first():
    assert spikes.lookups("Are there noise spikes in this room?", "the building", NOW) == []


@pytest.mark.parametrize(
    "question, read",
    [
        ("What is the current base load?", ("what_is_usual", "electricity")),
        ("How much standby power does the building draw?", ("what_is_usual", "electricity")),
        ("At what time of day are you busiest?", ("what_is_usual", "people")),
        ("Are there peak hours for water use?", ("what_is_usual", "water")),
        ("What was the peak time for electricity yesterday?", ("read_over_time", "electricity")),
        ("Which devices draw standby power?", None),
        ("How can we reduce use in peak hours?", None),
        ("What time does the building open?", None),
        ("What is the peak time for electricity in this room?", None),
    ],
)
def test_the_hours_of_a_day_are_read_for_what_asks_for_them(question, read):
    got = by_hour.lookups(question, "the building", NOW)
    assert [(name, args["quantity"]) for name, args in got] == ([read] if read else [])
    assert bool(by_hour.context(question, NOW)) is bool(read)


@pytest.mark.parametrize(
    "said, place",
    [
        ("Was there a spike in CO2 on floor 3?", "floor 3"),
        ("How much was used in the last 14 days?", "the building"),
        ("Is anybody in Room 7.31 at 2pm?", "Room 7.31"),
        ("Will it be warm at 2pm?", "the building"),
    ],
)
def test_a_quantity_a_length_and_an_hour_are_no_place(said, place):
    assert fa._the_place_in(said).lower() == place.lower()
