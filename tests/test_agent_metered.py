"""What a meter counted is added up, over a period and over the floors of a building.

Plan of 24 December 2026, v3, step S5. BUG-1845 and BUG-1846: a building with an electricity
meter on every floor answered that it had none, because its meters are placed by the floor they
serve, and a period's figure was only ever an average. The building here is a small one in
memory whose units, labels and relations are written the ways real files write them, with the
superclasses a graph that infers adds.
"""

import asyncio
from datetime import datetime, timedelta

import pytest

from orchestrator.services.agent import catalogue as cat
from orchestrator.services.agent import complete, metered
from orchestrator.services.agent import toolbox as tb
from orchestrator.services.agent.readings import Bucket, Newest, Stat
from tests.building_files import runner
from tests.test_agent_toolbox import Policy, Reader

pytestmark = pytest.mark.unit

NS = "http://example.org/m#"
TTL = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix unit: <http://qudt.org/vocab/unit/> .
@prefix o: <http://ontosage.org/capabilities#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:Mill a brick:Building ; rdfs:label "The Mill" .
b:F1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf b:Mill .
b:F2 a brick:Floor ; rdfs:label "Floor 2" ; brick:isPartOf b:Mill .
b:R1.1 a brick:Office ; rdfs:label "Room 1.1" ; brick:isPartOf b:F1 .
b:R2.1 a brick:Office ; rdfs:label "Room 2.1" ; brick:isPartOf b:F2 .
b:Lift a brick:Elevator ; rdfs:label "Goods Lift" ; brick:isPartOf b:Mill .
b:e1 a brick:Electrical_Energy_Usage_Sensor, brick:Energy_Sensor, brick:Sensor ; rdfs:label "Electrical Energy Meter 1" ;
  o:meterServes b:F1 ; brick:hasUnit unit:KiloW-HR ; ref:hasExternalReference b:r1 .
b:e2 a brick:Electrical_Energy_Usage_Sensor, brick:Energy_Sensor, brick:Sensor ; rdfs:label "Electrical Energy Meter 2" ;
  brick:isPartOf b:F2 ; brick:hasUnit unit:KiloW-HR ; ref:hasExternalReference b:r2 .
b:p1 a brick:Electrical_Power_Sensor, brick:Active_Power_Sensor ; rdfs:label "Goods Lift power" ;
  brick:isPointOf b:Lift ; brick:hasUnit unit:KiloW ; ref:hasExternalReference b:r3 .
b:t1 a brick:Air_Temperature_Sensor ; rdfs:label "T1" ; brick:hasLocation b:R1.1 ;
  brick:hasUnit unit:DEG_C ; ref:hasExternalReference b:r4 .
b:sa a brick:Supply_Air_Temperature_Sensor, brick:Temperature_Sensor, brick:Sensor ; rdfs:label "Supply air" ;
  brick:isPartOf b:F1 ; brick:hasUnit unit:DEG_C ; ref:hasExternalReference b:r5 .
b:r1 ref:hasTimeseriesId "00000001" ; ref:storedAt b:meters .
b:r2 ref:hasTimeseriesId "00000002" ; ref:storedAt b:meters .
b:r3 ref:hasTimeseriesId "00000003" ; ref:storedAt b:meters .
b:r4 ref:hasTimeseriesId "00000004" ; ref:storedAt b:rooms .
b:r5 ref:hasTimeseriesId "00000005" ; ref:storedAt b:rooms .
"""
GAS_IN_THE_AIR = """
b:g1 a brick:Gas_Sensor, brick:Sensor ; rdfs:label "Gas Sensor 1.1" ; brick:hasLocation b:R1.1 ;
  brick:hasUnit unit:PPM ; ref:hasExternalReference b:r6 .
b:r6 ref:hasTimeseriesId "00000006" ; ref:storedAt b:rooms .
"""
NOW = datetime(2026, 8, 12, 9, 0)
START = datetime(2026, 8, 10, 23, 0)  # midnight in the building, in August
DAY = {"start": "2026-08-11T00:00", "end": "2026-08-12T00:00"}


def quarter_hours(each, n=96, low=None, high=None):
    """A day of quarter-hour readings."""
    last = START + timedelta(minutes=15 * (n - 1))
    return Stat(n, low or each, high or each, each, each * n, START, last)


@pytest.fixture(autouse=True)
def fresh_copies():
    tb.forget_graph()
    yield
    tb.forget_graph()


@pytest.fixture(scope="module")
def graph():
    from rdflib import Graph

    g = Graph()
    g.parse(data=TTL, format="turtle")
    return g


@pytest.fixture
def ask(graph):
    def make(tool, reader, question="", policy=None, **arguments):
        box = tb.Toolbox(
            sparql=runner(graph),
            reader=reader,
            namespace=NS,
            building_id="bx",
            tz="Europe/London",
            now=lambda: NOW,
            question=question,
            **({"policy": policy} if policy else {}),
        )
        return asyncio.run(box.call(tool, arguments))

    return make


# ------------------------------------------------------------------ where a meter is


def test_a_meter_is_placed_by_the_floor_it_serves_and_by_the_part_it_is_of(graph):
    book = asyncio.run(cat.Catalogue.load(runner(graph), NS))
    placed = {book.places[i].local: [p.local for p in ps] for i, ps in book.attached.items()}
    assert sorted(placed["F1"]) == ["e1", "sa"]
    assert placed["F2"] == ["e2"]


def test_the_newest_reading_of_a_meter_says_it_is_one_intervals_amount(ask):
    """One quarter-hour's 34 kWh was set beside the week before (BUG-1867)."""
    got = ask("read_now", Reader(newest={"00000001": Newest(4.0, NOW)}), place="floor 1",
              quantity="electricity")  # fmt: skip
    assert got["status"] == tb.OK and "one metering interval" in got["what_it_is"]


def test_a_gas_meter_is_not_a_sensor_of_gas_in_the_air(graph, ask):
    """Asked about its gas meter, a building without one gave the gas in its rooms, in ppm."""
    from rdflib import Graph

    more = Graph()
    more.parse(data=TTL + GAS_IN_THE_AIR, format="turtle")
    reader = Reader(newest={"00000006": Newest(20.0, NOW), "00000004": Newest(21.0, NOW)})

    def read(quantity, question=""):
        tb.forget_graph()
        box = tb.Toolbox(
            sparql=runner(more),
            reader=reader,
            namespace=NS,
            building_id="bx",
            tz="Europe/London",
            now=lambda: NOW,
            question=question,
        )
        return asyncio.run(box.call("read_now", {"place": "Room 1.1", "quantity": quantity}))

    # A look-up that broke is not OK either, and passed for one that found no meter.
    absent = (tb.NOT_FOUND, tb.NOTHING_MATCHED)
    assert read("gas")["status"] == tb.OK
    assert read("gas meter")["status"] in absent
    assert read("gas consumption")["status"] in absent
    # The lookup is asked for "gas" alone; the question says which is meant.
    for question in (
        "How does the Gas Meter track heating?",
        "how much gas did we use?",
        "Do the boilers burn gas?",
    ):
        assert read("gas", question)["status"] in absent
    for question in (
        "Is there gas in the air of Room 1.1?",
        "How much gas is in the air?",
        "Can I use the gas sensor?",
    ):
        assert read("gas", question)["status"] == tb.OK
    # A meter that is only another word for a sensor stays one.
    assert read("temperature meter")["status"] == tb.OK


def test_a_meter_asked_for_by_name_is_read_where_it_is(ask):
    """'Nothing in the building model is named "Water Meter"' was told of a building with one."""
    reader = Reader(newest={"00000001": Newest(4.0, NOW), "00000002": Newest(5.0, NOW)})
    one = ask("read_now", reader, place="energy meter 2", quantity="electricity")
    assert (one["status"], one["place"], one["value"]) == (tb.OK, "Floor 2", 5.0)
    # Every floor has one: the supply's meter is that of the whole building. "I don't have any
    # electricity consumption data" was told where the model gave "energy submeter" as the place.
    whole = ask("read_now", reader, place="the building", quantity="electricity")
    for name in ("the electricity meter", "energy submeter", "main meter", "the building's meter"):
        assert ask("read_now", reader, place=name, quantity="electricity") == whole, name
    assert whole["status"] == tb.OK
    assert ask("read_now", reader, place="gas meter", quantity="gas")["status"] != tb.OK
    for none in ("energy meter 7", "energy 2"):
        assert ask("read_now", reader, place=none, quantity="gas")["status"] == tb.NOT_FOUND


# ------------------------------------------------------------------ adding up


def test_a_floors_electricity_is_the_sum_of_its_meters_readings(ask):
    reader = Reader(stats={"00000001": quarter_hours(4.0, low=2.0, high=6.0)})
    got = ask("read_period", reader, place="floor 1", quantity="electricity", **DAY)
    assert (got["status"], got["total"], got["total_unit"]) == (tb.OK, 384.0, "kWh")
    assert "amount of its own interval" in got["total_is"]
    # An average of 4 kWh is what the meter counts in a quarter of an hour: never the headline.
    assert "average" not in got and got["each_reading"]["average"] == 4.0


def test_the_buildings_electricity_is_its_floors_added_up(ask):
    reader = Reader(stats={"00000001": quarter_hours(4.0), "00000002": quarter_hours(5.0)})
    got = ask("read_period", reader, place="the building", quantity="electricity", **DAY)
    assert (got["total"], got["read_as"]) == (864.0, "2 floors, added up")
    assert got["floors"] == [
        {"floor": "Floor 1", "total": 384.0},
        {"floor": "Floor 2", "total": 480.0},
    ]


def test_a_floor_whose_meter_was_silent_is_said_and_not_counted_as_nothing(ask):
    reader = Reader(stats={"00000002": quarter_hours(5.0)})
    got = ask("read_period", reader, place="the building", quantity="electricity", **DAY)
    assert got["total"] == 480.0 and got["floors_without_a_reading"] == 1


@pytest.mark.parametrize("n, pace", [(4, 20.0), (3, 20.0), (1, None)])
def test_the_power_by_a_meter_does_not_hang_on_the_minute_it_is_asked_in(n, pace):
    """An hour holds three quarter-hour readings or four: 99.93 kW was told, and then 133."""
    hour = metered.used(quarter_hours(5.0, n=n), "kWh", 3600.0)
    assert hour.amount == 5.0 * n and hour.per_hour == pace
    if pace:
        both = metered.together([hour, metered.used(quarter_hours(1.0, n=4), "kWh", 3600.0)])
        assert both.per_hour == pytest.approx(24.0)
    else:
        # One reading does not say how long it was counted over, and no part may be left out.
        other = metered.used(quarter_hours(1.0, n=4), "kWh", 3600.0)
        assert metered.together([hour, other]).per_hour is None


def test_power_is_multiplied_by_the_time_between_readings(ask):
    reader = Reader(stats={"00000003": quarter_hours(2.0)})
    got = ask("read_period", reader, place="Goods Lift", quantity="power", **DAY)
    assert (got["total"], got["total_unit"]) == (48.0, "kWh")
    assert got["average"] == 2.0  # the rate itself is still an average


def test_a_day_that_is_half_read_says_so(ask):
    reader = Reader(stats={"00000001": quarter_hours(4.0, n=48)})
    got = ask("read_period", reader, place="floor 1", quantity="electricity", **DAY)
    assert got["total"] == 192.0 and got["total_covers"].startswith("50% of the period")


class ByPeriod(Reader):
    """A reader whose readings depend on the period asked: ``held`` is start -> Stat."""

    def __init__(self, held):
        super().__init__()
        self.held = held

    async def stats(self, points, start, end, above=None):
        self._stats = {"00000001": self.held[start]} if start in self.held else {}
        return await super().stats(points, start, end, above)


def _days(count, each, start, first_day=0):
    """Quarter-hour readings of ``count`` days, the first of them ``first_day`` days in."""
    first, n = start + timedelta(days=first_day), 96 * count
    return Stat(n, each, each, each, each * n, first, first + timedelta(minutes=15 * (n - 1)))


WEEKS = [
    {"place": "floor 1", "start": "2026-08-03T00:00", "end": "2026-08-10T00:00"},
    {"place": "floor 1", "start": "2026-07-27T00:00", "end": "2026-08-03T00:00"},
]
LATER, EARLIER = datetime(2026, 8, 2, 23, 0), datetime(2026, 7, 26, 23, 0)


def test_a_week_with_half_its_readings_is_not_half_as_much(ask):
    """The same use every day, and the total 90 % higher: half the week was missing (BUG-1880)."""
    held = {LATER: _days(7, 4.0, LATER), EARLIER: _days(4, 4.0, EARLIER, first_day=3)}
    got = ask("compare", ByPeriod(held), quantity="electricity", sides=WEEKS)
    assert [s["total"] for s in got["sides"]] == [2688.0, 1536.0]
    assert [s["total_per_day_with_readings"] for s in got["sides"]] == [384.0, 384.0]
    assert "7.0 and 4.0 days" in got["do_not_compare_the_totals"]
    assert "difference" not in got and got["difference_per_day"] == 0.0
    assert got["the_highest_is_more_by"] == "0.0%"


def test_two_whole_weeks_are_compared_by_their_totals(ask):
    held = {LATER: _days(7, 5.0, LATER), EARLIER: _days(7, 4.0, EARLIER)}
    got = ask("compare", ByPeriod(held), quantity="electricity", sides=WEEKS)
    assert got["difference"] == 672.0 and got["the_highest_is_more_by"] == "25.0%"
    assert "do_not_compare_the_totals" not in got


def test_a_day_that_is_not_over_is_not_missing_its_evening(ask):
    # NOW is ten in the morning in the building: ten hours of the 12th have passed.
    today = datetime(2026, 8, 11, 23, 0)
    reader = ByPeriod({today: Stat(40, 4, 4, 4.0, 160.0, today, today + timedelta(hours=9.75))})
    whole = {"start": "2026-08-12T00:00", "end": "2026-08-13T00:00"}
    got = ask("read_period", reader, place="floor 1", quantity="electricity", **whole)
    assert got["total"] == 160.0 and "not over" in got["so_far"] and "total_covers" not in got


def test_a_day_read_in_part_is_not_the_lowest_day(ask):
    """Today's total at ten in the morning is no drop, and it takes no part in the change."""
    days = [Bucket(0, 96, 4.0), Bucket(1, 96, 5.0), Bucket(2, 96, 4.5), Bucket(3, 40, 4.0)]
    asked = {"start": "2026-08-09T00:00", "end": "2026-08-13T00:00", "every": "day"}
    got = ask("read_over_time", Reader(buckets={"00000001": days}), place="floor 1",
              quantity="electricity", **asked)  # fmt: skip
    assert [s["total"] for s in got["slices"]] == [384.0, 480.0, 432.0, 160.0]
    assert got["lowest"]["total"] == 384.0
    assert got["slices"][3]["in_part"] == "only up to 10:00: the day is not over"
    assert len(got["left_out_of_highest_lowest_and_change"]) == 1
    assert got["change_from_first_to_last_third"] == 48.0


@pytest.mark.parametrize(
    "end, short, why",
    [
        ("2026-08-12T00:00", 2, "not all of its readings are there"),
        ("2026-08-11T10:00", 2, "only up to 10:00: the period asked for ends there"),
        ("2026-08-12T00:00", 1, "not all of its readings are there"),
    ],
)
def test_a_day_in_part_says_whether_readings_are_missing(ask, end, short, why):
    days = [Bucket(i, 40 if i == short else 96, 4.0) for i in range(3)]
    asked = {"start": "2026-08-09T00:00", "end": end, "every": "day"}
    got = ask("read_over_time", Reader(buckets={"00000001": days}), place="floor 1",
              quantity="electricity", **asked)  # fmt: skip
    assert [s.get("in_part") for s in got["slices"]][short] == why


def test_the_days_nobody_read_are_named(ask):
    """ "Are there any gaps?" was answered with the newest CO2, after a search for the words."""
    days = [Bucket(i, 96, 4.0) for i in (0, 1, 5)]
    asked = {"start": "2026-08-03T00:00", "end": "2026-08-10T00:00", "every": "day"}
    got = ask("read_over_time", Reader(buckets={"00000001": days}), place="floor 1",
              quantity="electricity", **asked)  # fmt: skip
    gaps = got["days_without_a_reading"]
    assert (gaps["count"], gaps["of"]) == (4, 7)
    assert gaps["when"] == ["Wed 2026-08-05 to Fri 2026-08-07", "Sun 2026-08-09"]


def test_floors_in_order_say_which_was_read_in_part(ask):
    reader = Reader(stats={"00000001": quarter_hours(4.0), "00000002": quarter_hours(5.0, n=48)})
    got = ask("rank_places", reader, quantity="electricity", of="floors", **DAY)
    first, second = got["floors"]
    assert first["floor"] == "Floor 1" and "total_covers" not in first
    assert second["total_covers"].startswith("50% of the period")


def test_a_counter_is_the_last_reading_less_the_first(ask):
    climbing = [Bucket(i, 4, 10_000.0 + 4 * i) for i in range(48)]
    stat = Stat(96, 10_000.0, 10_380.0, 10_190.0, 978_240.0, START, START + timedelta(hours=23.75))
    reader = Reader(stats={"00000001": stat}, buckets={"00000001": climbing})
    got = ask("read_period", reader, place="floor 1", quantity="electricity", **DAY)
    assert got["total"] == 380.0 and "running total" in got["total_is"]


@pytest.mark.parametrize(
    "means, counter",
    [
        (list(range(48)), True),
        ([1.0] * 10 + list(range(1, 30)), True),  # it stands still at night
        ([4.0, 6.0] * 24, False),
        (list(range(10)), False),  # too few to say
        ([5.0] * 48, False),  # a constant amount an hour never goes down either
    ],
)
def test_only_a_series_that_never_goes_down_and_ends_higher_is_a_counter(means, counter):
    assert metered.climbs(means) is counter


def test_what_is_not_counted_is_not_added_up(ask):
    reader = Reader(stats={"00000004": quarter_hours(21.0)})
    got = ask("read_period", reader, place="Room 1.1", quantity="temperature", **DAY)
    assert "total" not in got and got["average"] == 21.0


def test_floors_are_ranked_by_what_they_used(ask):
    reader = Reader(stats={"00000001": quarter_hours(4.0), "00000002": quarter_hours(5.0)})
    got = ask(
        "rank_places", reader, quantity="electricity", of="floors", order="highest first", **DAY
    )
    assert [(r["floor"], r["value"]) for r in got["floors"]] == [
        ("Floor 2", 480.0),
        ("Floor 1", 384.0),
    ]
    assert got["statistic"] == "total"


def test_a_policy_that_refuses_one_floor_refuses_the_sum(ask):
    reader = Reader(stats={"00000001": quarter_hours(4.0), "00000002": quarter_hours(5.0)})
    got = ask(
        "read_period",
        reader,
        policy=Policy(refuse="meters are for the estates team"),
        place="the building",
        quantity="electricity",
        **DAY,
    )
    assert got["status"] == tb.NOT_PERMITTED and "total" not in got


# ------------------------------------------------------------------ what a floor's figure is


def test_supply_air_is_not_the_temperature_of_the_floor_it_goes_to(ask):
    """BUG-1851: floors read 15 to 21 °C, which is what the air handler blows, not the rooms."""
    at = NOW - timedelta(minutes=5)
    reader = Reader(newest={"00000004": Newest(23.4, at), "00000005": Newest(15.0, at)})
    got = ask("read_now", reader, place="floor 1", quantity="temperature")
    assert got["average_of_rooms"] == 23.4 and got["read_as"].startswith("1 room,")
    asked = ask("read_now", reader, place="floor 1", quantity="supply air temperature")
    assert asked["value"] == 15.0


@pytest.mark.parametrize(
    "said, kept",
    [
        ("supply air temperature", ["supply air temperature"]),
        ("water usage", ["water usage"]),
        ("temperature and humidity", ["temperature", "humidity"]),
        ("light level", ["illuminance"]),
    ],
)
def test_a_quantity_said_in_full_is_not_also_the_general_one(said, kept):
    """BUG-1859: "supply air temperature" was read as any temperature as well."""
    from orchestrator.services.sensor_binder import detect_quantities

    assert [s.label for s in tb._closest(said, detect_quantities(said))] == kept


@pytest.mark.parametrize("covered, partly", [(1.0, False), (0.25, True)])
def test_the_bill_of_a_part_of_a_period_says_what_the_whole_would_be(covered, partly):
    """BUG-2142: the bill of 29 % of a month was refused for the model's own cost of a day."""
    row = {"id": "TAR-1", "kind": "electricity", "rate": "0.5", "unit": "kWh", "standing": "1.0",
           "currency": "GBP", "from": "2026-01-01", "to": "2026-12-31"}  # fmt: skip

    async def sparql(query):
        return {"results": {"bindings": [{k: {"value": v} for k, v in row.items()}]}}

    window = (datetime(2026, 6, 1), datetime(2026, 6, 21))
    used = metered.Used(100.0, "kWh", "", covered)
    asked = "What did we spend on electricity in June?"
    got = asyncio.run(metered.priced(used, asked, window, "UTC", sparql, True))["cost"]
    assert got["amount"] == 70.0  # 100 kWh at 0.5, and a day's standing charge for 20 days
    assert ("estimate_for_the_whole_period" in got) is partly
    if partly:
        # 50 in the five days that were read is 10 a day, 200 for the twenty, and the charge.
        assert got["a_day_with_readings"] == 10.0 and got["estimate_for_the_whole_period"] == 220
        assert got["covers"] == "25% of the period"


@pytest.mark.parametrize(
    "question, statistic",
    [
        ("Which floor uses the most?", "total"),
        ("Which floor had the highest peak demand?", "highest"),
    ],
)
def test_what_a_floor_used_is_not_its_highest_reading(ask, question, statistic):
    """ "Highest" was the model's word for the most: 6.48 kWh, for a floor that used 2,811."""
    reader = Reader(
        stats={
            "00000001": quarter_hours(4.0, low=1.0, high=20.0),
            "00000002": quarter_hours(5.0, low=4.0, high=6.0),
        }
    )
    got = ask(
        "rank_places", reader, question, quantity="electricity", of="floors", statistic="highest", **DAY
    )  # fmt: skip
    assert got["statistic"] == statistic
    if statistic == "total":
        assert [r["value"] for r in got["floors"]] == [480.0, 384.0]


@pytest.mark.parametrize(
    "question, priced", [("Which floor costs the most?", True), ("Which floor uses most?", False)]
)
def test_the_floors_are_priced_when_the_question_is_what_they_cost(ask, question, priced):
    """Each floor's kWh was given and "I can convert these into a cost" offered beside it."""
    reader = Reader(stats={"00000001": quarter_hours(4.0), "00000002": quarter_hours(5.0)})
    got = ask("rank_places", reader, question, quantity="electricity", of="floors", **DAY)
    # No tariff is held by this small building, and that is said where the cost would be.
    assert ("no single electricity tariff" in str(got.get("cost_of_each"))) is priced


def test_a_silent_main_meter_gives_way_to_the_meters_of_the_floors():
    """ "No electricity data for last week" was said, and then what each floor had used in it."""
    from rdflib import Graph

    g = Graph()
    g.parse(
        data=TTL
        + """b:main a brick:Building_Electrical_Meter, brick:Energy_Sensor, brick:Sensor ;
  rdfs:label "Main meter" ; brick:isPointOf b:Mill ; brick:hasUnit unit:KiloW-HR ;
  ref:hasExternalReference b:r9 . b:r9 ref:hasTimeseriesId "00000009" ; ref:storedAt b:meters .
""",
        format="turtle",
    )

    def read(stats):
        box = tb.Toolbox(
            sparql=runner(g), reader=Reader(stats=stats), namespace=NS, building_id="bx",
            tz="Europe/London", now=lambda: NOW, question="How much electricity did we use?",
        )  # fmt: skip
        asked = {"place": "the building", "quantity": "electricity", **DAY}
        return asyncio.run(box.call("read_period", asked))

    floors = {"00000001": quarter_hours(4.0), "00000002": quarter_hours(5.0)}
    got = read(floors)
    assert got["total"] == 864.0 and "own meter holds no reading" in got["read_first"]
    steps = [{"status": tb.OK, "result": got}]
    line = complete.still_to_be_said("The building used 864 kWh yesterday.", steps)
    assert line.startswith("This is the sum of the floors' meters")
    for said in ("864 kWh by the floors' meters", "Floor 1 used the most, 480 kWh."):
        assert complete.still_to_be_said(said, steps) == ""
    own = read({**floors, "00000009": quarter_hours(20.0)})
    assert own["total"] == 1920.0 and "read_first" not in own
    assert read({})["status"] == tb.NO_ROWS


class Begun(Reader):
    """A main meter that sends from the last day on, beside floor meters that always have."""

    since = datetime(2026, 8, 10, 23, 0)

    async def stats(self, points, start, end, above=None):
        found, failed = await super().stats(points, start, end, above)
        return {u: s for u, s in found.items() if u != "00000009" or end > self.since}, failed


def test_a_main_meter_that_has_only_begun_is_not_set_beside_earlier_days():
    """BUG-2428: 4,702 kWh of a Sunday beside 876 of the Saturday, from two different meters."""
    from rdflib import Graph

    g = Graph()
    g.parse(
        data=TTL
        + """b:main a brick:Building_Electrical_Meter, brick:Energy_Sensor, brick:Sensor ;
  rdfs:label "Main meter" ; brick:isPointOf b:Mill ; brick:hasUnit unit:KiloW-HR ;
  ref:hasExternalReference b:r9 . b:r9 ref:hasTimeseriesId "00000009" ; ref:storedAt b:meters .
""",
        format="turtle",
    )
    stats = {
        "00000001": quarter_hours(4.0),
        "00000002": quarter_hours(5.0),
        "00000009": quarter_hours(20.0),
    }
    days = {u: [Bucket(i, 96, s.mean) for i in range(3)] for u, s in stats.items()}
    days["00000009"] = days["00000009"][2:]

    def ask_it(tool, reader, **given):
        box = tb.Toolbox(
            sparql=runner(g), reader=reader, namespace=NS, building_id="bx",
            tz="Europe/London", now=lambda: NOW, question="Is it lower at the weekend?",
        )  # fmt: skip
        asked = {"place": "the building", "quantity": "electricity", **given}
        return asyncio.run(box.call(tool, asked))

    got = ask_it("read_period", Begun(stats=stats), **DAY)
    assert got["total"] == 864.0 and "sent nothing in the week before" in got["read_first"]
    # Where the floors' meters had begun no earlier, the building's own is the better one.
    new = Begun(stats=stats)
    new.since = datetime(2026, 8, 1)
    assert ask_it("read_period", new, **DAY)["total"] == 1920.0

    three = {"start": "2026-08-09", "end": "2026-08-12T00:00", "every": "day"}
    course = ask_it("read_over_time", Reader(buckets=days), **three)
    assert course["slices_total"] == 3 and "days_without_a_reading" not in course
    assert "2 floors" in course["basis"]
    days["00000009"] = [Bucket(i, 96, 20.0) for i in range(3)]
    assert ask_it("read_over_time", Reader(buckets=days), **three)["basis"] == "Main meter"


POWER_ONLY = f"""@prefix b: <{NS}> . @prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref: <https://brickschema.org/schema/Brick/ref#> .
@prefix unit: <http://qudt.org/vocab/unit/> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
b:Mill a brick:Building ; rdfs:label "The Mill" .
b:F1 a brick:Floor ; rdfs:label "Floor 1" ; brick:isPartOf b:Mill .
b:R1.1 a brick:Office ; rdfs:label "Room 1.1" ; brick:isPartOf b:F1 .
b:p1 a brick:Electrical_Power_Sensor, brick:Active_Power_Sensor ; rdfs:label "Server room electricity demand" ;
  brick:isPartOf b:F1 ; brick:hasUnit unit:KiloW ; ref:hasExternalReference b:r1 .
b:r1 ref:hasTimeseriesId "00000001" ; ref:storedAt b:meters .
"""


def test_a_course_is_read_from_the_same_sensor_as_a_figure():
    """ "No reading that day", and to the next question "the building has no electricity sensor"."""
    from rdflib import Graph

    held = Graph()
    held.parse(data=POWER_ONLY, format="turtle")

    def ask_it(tool, reader, **more):
        tb.forget_graph()
        box = tb.Toolbox(sparql=runner(held), reader=reader, namespace=NS, building_id="bx",
                         tz="Europe/London", now=lambda: NOW)  # fmt: skip
        given = {"place": "the building", "quantity": "electricity", **DAY, **more}
        return asyncio.run(box.call(tool, given))

    for tool, more in (("read_period", {}), ("read_over_time", {"every": "hour"})):
        got = ask_it(tool, Reader(), **more)
        assert got["status"] == tb.NO_ROWS, (tool, got)
    slices = Reader(buckets={"00000001": [Bucket(i, 4, 10.0 + i) for i in range(24)]})
    got = ask_it("read_over_time", slices, every="hour")
    assert got["status"] == tb.OK and got["highest"]["average"] == 33.0


def test_a_meter_that_is_no_sensor_is_among_what_is_measured():
    """A building with a water meter on every floor "cannot tell the water by floor"."""
    from rdflib import Graph

    from orchestrator.services.agent import other_lookups

    g = Graph()
    g.parse(
        data=TTL
        + """b:w1 a brick:Water_Meter ; rdfs:label "Water of floor 1" ; brick:hasLocation b:F1 ;
  ref:hasExternalReference b:rw1 . b:rw1 ref:hasTimeseriesId "00000031" ; ref:storedAt b:meters .
b:w2 a brick:Water_Meter ; rdfs:label "Water of floor 2" ; brick:hasLocation b:F2 ;
  ref:hasExternalReference b:rw2 . b:rw2 ref:hasTimeseriesId "00000032" ; ref:storedAt b:meters .
b:w3 a brick:Water_Meter ; rdfs:label "A meter that is read by hand" ; brick:hasLocation b:F2 .
""",
        format="turtle",
    )
    box = tb.Toolbox(
        sparql=runner(g), reader=Reader(), namespace=NS, building_id="bx",
        tz="Europe/London", now=lambda: NOW, question="Can I see the water by floor?",
    )  # fmt: skip
    got = asyncio.run(box.call("what_is_measured", {"about": "water"}))
    line = next(q for q in got["quantities"] if q["quantity"].startswith("water"))
    assert (line["meters"], line["floors"]) == (2, "1, 2") and "sensors" not in line
    assert got["sensors_in_all"] == 0
    book = asyncio.run(cat.Catalogue.load(runner(g), NS))
    assert not {"w1", "w2", "w3"} & {p.iri.split("#")[-1] for p, _at in book.sensors()}
    known = asyncio.run(box._map())
    entry = next(e for e in other_lookups.of_readings(box, known, {}) if e.name.startswith("water"))
    assert entry.shown["meters"] == 2 and entry.shown["measured_in"].count("loor") == 2


def test_the_water_that_goes_round_a_chiller_is_not_the_water_used():
    """6,012 litres a day of a closed loop were given as what the building uses."""
    from rdflib import Graph

    loop = """b:cw a brick:Chilled_Water_Flow_Sensor, brick:Flow_Sensor, brick:Sensor ;
  rdfs:label "Chilled water flow" ; brick:isPointOf b:Mill ; brick:hasUnit unit:L-PER-MIN ;
  ref:hasExternalReference b:rcw . b:rcw ref:hasTimeseriesId "00000041" ; ref:storedAt b:meters .
"""
    meter = """b:wm a brick:Water_Meter ; rdfs:label "Water of the mill" ; brick:isPointOf b:Mill ;
  brick:hasUnit unit:L ;
  ref:hasExternalReference b:rwm . b:rwm ref:hasTimeseriesId "00000042" ; ref:storedAt b:meters .
"""
    stats = {"00000041": quarter_hours(10.0), "00000042": quarter_hours(3.0)}

    def read(more, quantity):
        tb.forget_graph()
        g = Graph()
        g.parse(data=TTL + more, format="turtle")
        box = tb.Toolbox(
            sparql=runner(g), reader=Reader(stats=stats), namespace=NS, building_id="bx",
            tz="Europe/London", now=lambda: NOW, question="How much water did we use yesterday?",
        )  # fmt: skip
        asked = {"place": "the building", "quantity": quantity, **DAY}
        return asyncio.run(box.call("read_period", asked))

    for words in ("water", "water usage", "water flow", "water_flow"):
        got = read(loop, words)
        assert got["status"] == tb.NOTHING_MATCHED and "not measured here" in got["note"], words
    chilled = read(loop, "chilled water flow")
    # The same water comes by again and again: its flow is told, and no litres "in all".
    assert chilled["status"] == tb.OK and chilled["average"] == 10.0 and "total" not in chilled
    assert read(loop + meter, "water")["total"] == 288.0


def test_the_zone_of_a_floors_plant_says_that_the_floor_measures_it():
    """The people on a floor were said not to be counted, for the zone of its air handling unit."""
    from rdflib import Graph

    g = Graph()
    zone = """
b:Z1 a brick:HVAC_Zone ; rdfs:label "HVAC Zone Floor 1" ; brick:isPartOf b:F1 .
b:sf a brick:Supply_Air_Flow_Sensor, brick:Sensor ; rdfs:label "Supply flow" ; brick:isPointOf b:Z1 ;
  ref:hasExternalReference b:r9 .
b:r9 ref:hasTimeseriesId "00000009" ; ref:storedAt b:rooms .
"""
    g.parse(data=TTL + zone, format="turtle")
    box = tb.Toolbox(
        sparql=runner(g),
        reader=Reader({}, {}),
        namespace=NS,
        building_id="bx",
        tz="Europe/London",
        now=lambda: NOW,
    )
    got = asyncio.run(
        box.call("read_now", {"place": "HVAC Zone Floor 1", "quantity": "temperature"})
    )
    assert got["status"] == tb.NOTHING_MATCHED and "ask for 'floor 1'" in got["note"]
    other = asyncio.run(box.call("read_now", {"place": "HVAC Zone Floor 1", "quantity": "noise"}))
    assert "ask for" not in other["note"]
