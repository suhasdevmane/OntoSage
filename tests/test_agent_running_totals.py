"""What a meter with a running total counted, between the edges of the period asked about.

30 December 2026. A building set up from nothing exports its main meter's own counter every half
hour. The last reading of a period less the first left out what was used after the last: 10,453.9
kWh of a November in which 10,457.9 were used, and half of any single hour. "Which day did we use
the most?" was given where the counter stood, and a meter that somebody reads once a month had
its readings added up.
"""

import asyncio
from datetime import datetime, timedelta

import pytest

from orchestrator.services.agent import metered, running_total
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Bucket, Stat
from tests.building_files import runner
from tests.test_agent_metered import DAY, NOW, NS, START, TTL

pytestmark = pytest.mark.unit

HALF_HOUR = timedelta(minutes=30)
DAY_LESS = timedelta(days=1) - timedelta(seconds=1)


class Counter:
    """A store that holds one counter: its readings are (when, where it stood)."""

    def __init__(self, readings, uuid="00000001"):
        self.readings, self.uuid = readings, uuid

    def _in(self, start, end):
        return [(t, v) for t, v in self.readings if start <= t <= end]

    async def stats(self, points, start, end, above=None):
        held = [v for _t, v in self._in(start, end)]
        if not held or self.uuid not in [p.uuid for p in points]:
            return {}, {}
        times = [t for t, _v in self._in(start, end)]
        mean = sum(held) / len(held)
        stat = Stat(len(held), min(held), max(held), mean, sum(held), times[0], times[-1])
        return {self.uuid: stat}, {}

    async def buckets(self, points, start, end, seconds, extremes=False):
        slices = {}
        for t, v in self._in(start, end):
            slices.setdefault(int((t - start).total_seconds() // seconds), []).append(v)
        ends = (lambda vs: (min(vs), max(vs))) if extremes else (lambda vs: (None, None))
        found = [Bucket(i, len(vs), sum(vs) / len(vs), *ends(vs)) for i, vs in slices.items()]
        return ({self.uuid: found} if found else {}), {}

    async def beside(self, point, start, end):
        before = [t for t, _v in self.readings if t < start]
        after = [t for t, _v in self.readings if t > end]
        return (max(before) if before else None), (min(after) if after else None)

    async def reached_at(self, point, value, start, end):
        return next((t for t, v in self._in(start, end) if v == value), None)

    async def left_out(self, points, start, end):
        return 0


def climbing(start, end, step, a_step):
    """Readings from ``start`` to ``end``, each ``a_step`` more than the one before."""
    n = int((end - start) / step) + 1
    return [(start + i * step, 1000.0 + a_step * i) for i in range(n)]


@pytest.fixture
def ask():
    from rdflib import Graph

    graph = Graph().parse(data=TTL, format="turtle")

    def make(tool, readings, now=NOW, **arguments):
        tb.forget_graph()
        running_total.forget()
        box = tb.Toolbox(
            sparql=runner(graph),
            reader=Counter(readings),
            namespace=NS,
            building_id="bx",
            tz="Europe/London",
            now=lambda: now,
        )
        return asyncio.run(
            box.call(tool, {"place": "floor 1", "quantity": "electricity", **arguments})
        )

    yield make
    tb.forget_graph()
    running_total.forget()


#: Ten days of half hours, 2 kWh in each.
STEADY = climbing(START - timedelta(days=9), START + timedelta(days=1, hours=8), HALF_HOUR, 2.0)


def test_a_day_counts_its_last_half_hour(ask):
    got = ask("read_period", STEADY, **DAY)
    assert got["total"] == 96.0 and "total_covers" not in got


def test_a_single_hour_is_not_half_of_itself(ask):
    got = ask("read_period", STEADY, start="2026-08-11T10:00", end="2026-08-11T11:00")
    assert (got["total"], got["readings"]) == (4.0, 2)


def test_edges_that_fall_between_two_readings_take_their_share_of_the_step(ask):
    late = [(t + timedelta(minutes=10), v) for t, v in STEADY]
    got = ask("read_period", late, start="2026-08-11T10:00", end="2026-08-11T11:00")
    assert got["total"] == pytest.approx(4.0, abs=0.01)


def test_a_period_that_is_not_over_ends_at_the_last_reading(ask):
    now = START + timedelta(hours=10, minutes=5)
    got = ask("read_period", [r for r in STEADY if r[0] <= now], now=now, **DAY)
    assert got["total"] == 40.0 and got["so_far"]


def test_a_long_silence_beside_the_period_is_not_put_to_it(ask):
    # The meter sent nothing for two days after: when that was used is not known.
    silent = [r for r in STEADY if r[0] < START + timedelta(days=1)]
    silent += [(START + timedelta(days=3), silent[-1][1] + 500.0)]
    got = ask("read_period", silent, now=START + timedelta(days=4), **DAY)
    assert got["total"] == 94.0


def test_the_use_of_each_day_is_what_was_counted_that_day(ask):
    days = {"start": "2026-08-09T00:00", "end": "2026-08-11T23:59", "every": "day"}
    got = ask("read_over_time", STEADY, **days)
    assert [s["total"] for s in got["slices"]] == [96.0, 96.0, 96.0]
    assert "running total" not in str(got.get("note"))


def test_of_days_that_are_all_the_same_none_is_named(ask):
    # Eight days of the same figure, and two of them were given as the quietest.
    days = {"start": "2026-08-09T00:00", "end": "2026-08-11T23:59", "every": "day"}
    got = ask("read_over_time", STEADY, **days)
    assert "2026-08" not in got["highest"]["when"] + got["lowest"]["when"]
    assert got["highest"]["total"] == 96.0 and "name none" in got["all_are_the_same"]


def test_days_that_used_the_same_are_all_told(ask):
    # Five days used the same, and one of them was given as the day that used the most.
    readings, stood = [], 1000.0
    for i in range(5 * 48):
        readings.append((START - timedelta(days=1) + i * HALF_HOUR, stood))
        stood += 2.0 if i // 48 in (0, 2) else 1.0
    days = {"start": "2026-08-10T00:00", "end": "2026-08-12T23:59", "every": "day"}
    got = ask("read_over_time", readings, now=START + timedelta(days=4), **days)
    totals = {s["when"]: s["total"] for s in got["slices"]}
    most = [when for when, used in totals.items() if used == max(totals.values())]
    assert len(most) == 2
    assert sorted([got["highest"]["when"], *got["highest_also_on"]]) == sorted(most)
    assert "lowest_also_on" not in got


def test_the_use_of_each_hour_adds_up_to_the_day(ask):
    got = ask("read_over_time", STEADY, **DAY, every="hour")
    assert sum(s["total"] for s in got["slices"]) == pytest.approx(96.0)


def test_a_meter_read_once_a_month_is_a_counter_too(ask):
    firsts = [datetime(2025 + (m // 12), m % 12 + 1, 1) for m in range(6, 21)]
    monthly = [(t, 48_000.0 + 900.0 * i) for i, t in enumerate(firsts)]
    month = {"start": "2026-07-01T00:00", "end": "2026-07-31T23:59"}
    got = ask("read_period", monthly, now=datetime(2026, 9, 10), **month)
    assert got["total"] == pytest.approx(900.0, rel=0.01)


def test_two_readings_that_went_up_are_not_added_together(ask):
    # 1,000 and 1,100 may be a counter's: 2,100 kWh would be a figure nobody used.
    got = ask("read_period", [(START, 1000.0), (START + timedelta(hours=12), 1100.0)], **DAY)
    assert "total" not in got and got["average"] == 1050.0


def test_the_kind_of_a_meter_is_not_settled_before_it_has_readings(ask):
    ask("read_period", [(START, 1000.0), (START + timedelta(hours=12), 1100.0)], **DAY)
    assert "00000001" not in running_total._KNOWN


def test_before_a_gap_only_what_its_own_readings_show_is_counted():
    slices = [Bucket(0, 2, 0, 10.0, 12.0), Bucket(1, 2, 0, 14.0, 16.0), Bucket(4, 2, 0, 40.0, 41.0)]
    rose = metered.in_each_slice(slices, after=1.0)
    assert [(b.index, b.mean * b.n) for b in rose] == [(0, 4.0), (1, 2.0), (4, 2.0)]
    assert metered.in_each_slice([Bucket(0, 2, 5.0)]) == []  # no ends were read


def test_one_reading_and_none_beside_it_is_no_amount():
    alone = Stat(1, 5.0, 5.0, 5.0, 5.0, START, START)
    assert metered.used(alone, "kWh", 86400.0, counter=True) is None


def test_the_older_lane_counts_a_running_total_the_same_way(monkeypatch):
    from orchestrator.services import aggregate_lane as lane
    from orchestrator.services.agent import readings
    from orchestrator.services.agent import running_total as rt

    store = Counter(STEADY)
    monkeypatch.setattr(readings, "StoreReader", lambda _get: store)
    rt.forget()
    held = asyncio.run(store.stats([lane._Series("00000001", "m")], START, START + DAY_LESS))[0]
    stat = held["00000001"]
    agg = lane.SensorAgg("00000001", stat.n, stat.low, stat.high, stat.total)
    agg.first, agg.last = stat.first, stat.last
    window = lane.Window("2026-08-10 23:00:00", "2026-08-11 22:59:59", "on 11 August")
    assert asyncio.run(lane._counters_as_amounts(object(), "m", [agg], window)) == 1
    assert agg.total == pytest.approx(96.0, abs=0.01)
    rt.forget()
