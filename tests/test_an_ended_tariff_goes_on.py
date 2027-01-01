"""The newest tariff of a supply is used until the next one is entered, and the answer says so.

On 1 January 2027 the three tariffs of building 1 had ended the day before, and every cost
question that reached into the new year was refused. The owner decided that the last rate goes on.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from orchestrator.services import utility_cost as uc
from orchestrator.services.agent import first_attempt as fa
from orchestrator.services.agent import metered
from orchestrator.services.agent import registers as reg
from orchestrator.services.agent import second_attempt as sa
from orchestrator.services.agent import tariffs

pytestmark = pytest.mark.unit

NEW_YEAR = datetime(2027, 1, 1, 9, 0)


def _tariff(ref, kind, rate, begins, ends, standing=0.0):
    row = {"t": f"x/{ref}", "id": ref, "kind": kind, "rate": rate, "unit": "kWh",
           "standing": standing, "currency": "GBP", "from": begins, "to": ends}  # fmt: skip
    return {k: {"value": str(v)} for k, v in row.items() if v is not None}


ELEC_25 = _tariff("E-25", "Electricity", 0.30, "2024-12-31", "2025-12-30")
ELEC_26 = _tariff("E-26", "Electricity", 0.25, "2025-12-31", "2026-12-31", 1.0)
ELEC_27 = _tariff("E-27", "Electricity", 0.20, "2027-01-01", "2027-12-31")
OPEN = _tariff("E-26", "Electricity", 0.25, "2025-12-31", None)


def _pick(rows, start, end):
    return uc.pick_tariff(rows, "electricity", datetime(*start), datetime(*end))


@pytest.mark.parametrize(
    "rows, start, end, want, ended",
    [
        # In force, as before: nothing is said of an end.
        ([ELEC_25, ELEC_26], (2026, 6, 1), (2026, 6, 30), "E-26", ""),
        # Past its end, and over it: the newest goes on.
        ([ELEC_25, ELEC_26], (2027, 1, 1), (2027, 1, 1), "E-26", "2026-12-31"),
        ([ELEC_25, ELEC_26], (2026, 12, 28), (2027, 1, 1), "E-26", "2026-12-31"),
        # Its successor is entered: that one, and the one before no longer goes on.
        ([ELEC_26, ELEC_27], (2027, 1, 5), (2027, 1, 6), "E-27", ""),
        ([ELEC_26, ELEC_27], (2026, 12, 28), (2027, 1, 3), None, ""),
        # From one year's rate into the next, and before the first: no figure, as before.
        ([ELEC_25, ELEC_26], (2025, 12, 20), (2026, 1, 5), None, ""),
        ([ELEC_26], (2025, 6, 1), (2025, 6, 2), None, ""),
        # Entered without an end: it goes on and there is no end to speak of.
        ([ELEC_25, OPEN], (2027, 3, 1), (2027, 3, 2), "E-26", ""),
        # Two that begin on one day: which of them it is, nobody has said.
        ([ELEC_26, dict(ELEC_26, id={"value": "E-26b"})], (2027, 1, 1), (2027, 1, 1), None, ""),
        ([], (2027, 1, 1), (2027, 1, 1), None, ""),
    ],
)
def test_which_tariff_a_period_is_priced_at(rows, start, end, want, ended):
    got = _pick(rows, start, end)
    assert (got["id"] if got else None) == want
    assert (got["ended"] if got else "") == ended


def test_the_sentence_says_that_the_rate_has_ended():
    now = uc.cost_sentence(100.0, "kWh", 1, _pick([ELEC_26], (2027, 1, 1), (2027, 1, 1)))
    assert "At the last tariff on record (E-26" in now and "about £26.00" in now
    assert "ended on 31 December 2026 and no newer one is recorded" in now
    then = uc.cost_sentence(100.0, "kWh", 1, _pick([ELEC_26], (2026, 6, 1), (2026, 6, 1)))
    assert "At the tariff in force" in then and "ended" not in then


@pytest.mark.parametrize("day, ended", [((2026, 6, 1), False), ((2027, 1, 1), True)])
def test_the_tool_loop_prices_it_and_is_told_to_say_so(day, ended):
    async def sparql(_query):
        return {"results": {"bindings": [ELEC_25, ELEC_26]}}

    window = (datetime(*day), datetime(day[0], day[1], day[2] + 1))
    used = metered.Used(100.0, "kWh", "", 1.0)
    got = asyncio.run(metered.priced(used, "What did it cost?", window, "UTC", sparql, True))
    assert got["cost"]["amount"] == 26.0
    assert got["cost"].get("tariff_ended", "") == ("31 December 2026" if ended else "")
    assert ("say_of_the_tariff" in got["cost"]) is ended
    saved = asyncio.run(
        metered.with_less_use(
            10.0, "kWh", "What would ten percent less save?", window[0], "UTC", sparql
        )
    )["with_less_use"]["saved_in_money"]
    assert saved["rate"] == 0.25 and ("tariff_ended" in saved) is ended


def _row(ref, kind, begins, ends):
    fields = {"recordId": ref, "utilityKind": kind, "effectiveFrom": begins, "effectiveTo": ends}
    return reg.Record(iri=f"x/{ref}", register="Tariff", label=ref, fields=fields)


def test_beside_the_register_the_newest_of_each_supply_is_named():
    rows = [
        _row("E-25", "Electricity", "2024-12-31", "2025-12-30"),
        _row("E-26", "Electricity", "2025-12-31", "2026-12-31"),
        _row("W-26", "Water", "2025-12-31", "2026-12-31"),
        _row("W-27", "Water", "2027-01-01", "2027-12-31"),
    ]
    got = tariffs.still_in_use("Tariff", rows, "2027-01-01")
    assert got["still_in_use"] == {"Electricity": "E-26, ended 2026-12-31"}
    assert tariffs.still_in_use("Tariff", rows[:2], "2026-06-01") == {}
    assert tariffs.still_in_use("Contract", rows, "2027-01-01") == {}


@pytest.mark.parametrize(
    "question, where",
    [
        ("What is the current electricity tariff?", {"utilityKind": "Electricity"}),
        ("What do we pay per kWh for electricity?", {"utilityKind": "Electricity"}),
        ("How much does a cubic metre of water cost?", {"utilityKind": "Water"}),
        ("What's the standing charge for gas?", {"utilityKind": "Gas"}),
        ("How much do we pay for each unit of water?", {"utilityKind": "Water"}),
        ("Show me our energy tariffs", {}),
    ],
)
def test_the_rate_is_read_from_the_register(question, where):
    got = tariffs.lookups(question, NEW_YEAR)
    assert got == [("query_records", {"register": "Tariff", **({"where": where} if where else {})})]


@pytest.mark.parametrize(
    "question, quantity, start, end",
    [
        ("How much has our electricity cost so far today?", "electricity", "2027-01-01 00:00", "2027-01-01 09:00"),
        ("What did the water cost yesterday?", "water", "2026-12-31 00:00", "2026-12-31 23:59"),
        ("What has the water cost so far this week?", "water", "2026-12-28 00:00", "2027-01-01 09:00"),
    ],
)  # fmt: skip
def test_what_a_period_cost_is_read_from_the_meter(question, quantity, start, end):
    got = tariffs.lookups(question, NEW_YEAR)
    assert got == [
        ("read_period", {"place": "the building", "quantity": quantity, "start": start, "end": end})
    ]


def test_a_months_cost_is_also_looked_up_among_the_cost_lines():
    tools = [t for t, _ in tariffs.lookups("What was the electricity bill last month?", NEW_YEAR)]
    assert tools == ["read_period", "query_records"]


@pytest.mark.parametrize(
    "question",
    [
        "What did floor 3's electricity cost yesterday?",
        "How much would we save on electricity last month if we had closed at five?",
        "When is electricity cheapest today?",
        "What does parking cost per hour?",
        "Is there a tariff for charging electric cars?",
        "What did the water leak cost last month?",
        "Why did electricity cost more last month?",
        "How much water did we use yesterday?",
        "What will the gas repair cost next month?",
        "What will electricity cost tomorrow?",
        "How much did the lift maintenance contract cost last year?",
        "What does our electricity cost?",
    ],
)
def test_other_questions_are_left_alone(question):
    assert tariffs.lookups(question, NEW_YEAR) == []


def test_the_shapes_are_used_by_the_first_attempt(monkeypatch):
    monkeypatch.setattr(fa, "_on_the_clock_here", lambda: NEW_YEAR)
    assert fa.lookups_known("What is the current electricity tariff?", []) == [
        ("query_records", {"register": "Tariff", "where": {"utilityKind": "Electricity"}})
    ]


RATE_ROW = {"id": "E-26", "utilityKind": "Electricity", "unitRate": "0.2847", "currencyCode": "GBP"}


@pytest.mark.parametrize(
    "answer, loose",
    [
        ("A 2 kW heater for 5 hours uses 10 kWh, at 0.2847 GBP per kWh about \u00a32.85.", []),
        ("It uses 10 kWh, which costs **2.85 GBP** at 0.2847 GBP per kWh.", []),
        ("The rate is 28.47 p per kWh, so 10 kWh cost 285 pence.", []),
        ("Floor 2 used 50.41 kWh today, which is about \u00a314.35.", []),
        # Another sum, or another thing than money, is still no lookup's.
        ("A 2 kW heater for 5 hours uses 10 kWh and costs about \u00a33.10.", ["3.10"]),
        ("Floor 2 used 50.41 kWh today, and 14.35 people were in.", ["14.35"]),
    ],
)
def test_an_amount_at_a_recorded_rate_may_be_worked_out(answer, loose):
    asked = "What would it cost to run a 2 kW heater for five hours, and floor 2 today?"
    steps = [
        {"tool": "query_records", "arguments": {}, "result": {"status": "ok", "rows": [RATE_ROW]}},
        {"tool": "rank_places", "arguments": {}, "result": {"rows": [{"floor": "2", "kWh": 50.41}]}},
    ]  # fmt: skip
    got = sa.bind(answer, steps, asked, today="2027-01-01")
    assert got["checked"] and [x.strip("\u00a3 ") for x in got["unbound"]] == loose


@pytest.mark.parametrize(
    "question, answer, loose",
    [
        ("What does a 500 W lamp use in 30 minutes?", "It uses 0.25 kWh.", []),
        ("What does a 2 kW heater use in 5 hours?", "It uses 12 kWh.", ["12 kWh"]),
        ("How much did the lift use?", "It used 10 kWh.", ["10 kWh"]),
    ],
)
def test_an_energy_follows_from_the_power_and_the_time_that_were_asked(question, answer, loose):
    steps = [{"tool": "query_records", "arguments": {}, "result": {"status": "ok", "rows": []}}]
    assert sa.bind(answer, steps, question, today="2027-01-01")["unbound"] == loose


@pytest.mark.parametrize(
    "said, now, want",
    [
        ("next week", NEW_YEAR, ("2027-01-04", "2027-01-10")),
        ("next month", NEW_YEAR, ("2027-02-01", "2027-02-28")),
        ("next month", datetime(2026, 12, 5), ("2027-01-01", "2027-01-31")),
        ("next quarter", datetime(2026, 11, 5), ("2027-01-01", "2027-03-31")),
        ("next year", NEW_YEAR, ("2028-01-01", "2028-12-31")),
    ],
)
def test_the_days_of_a_coming_period(said, now, want):
    _name, first, last = tariffs.coming(f"What will our electricity cost {said}?", now)
    assert (str(first), str(last)) == want


@pytest.mark.parametrize(
    "question",
    ["What will our electricity cost next month?", "How much will we spend on power next month?"],
)
def test_a_coming_month_is_estimated_from_the_last_four_weeks(question):
    async def sparql(_query):
        return {"results": {"bindings": [ELEC_25, ELEC_26]}}

    assert tariffs.lookups(question, NEW_YEAR) == [
        ("read_period", {"place": "the building", "quantity": "electricity",
                         "start": "2026-12-04", "end": "2026-12-31"})
    ]  # fmt: skip
    got = asyncio.run(
        metered.for_a_coming_period(100.0, "kWh", question, NEW_YEAR, "UTC", sparql, True)
    )["estimate_ahead"]
    assert (got["days"], got["amount"]) == (28, 2800)
    assert got["cost"] == 28 * 25 + 28  # the energy at 0.25, and a day's charge for each day
    assert got["tariff_ended"] == "31 December 2026" and "estimate" in got["read_first"]
    past = "What did our electricity cost last month?"
    ask = metered.for_a_coming_period(100.0, "kWh", past, NEW_YEAR, "UTC", sparql, True)
    assert asyncio.run(ask) == {}


@pytest.mark.parametrize(
    "question, costs", [("Which floor costs the most?", True), ("Which floor uses most?", False)]
)
def test_each_floor_has_its_cost_when_that_is_asked(question, costs):
    async def sparql(_query):
        return {"results": {"bindings": [ELEC_26]}}

    rows = [{"floor": "Floor 2", "value": 50.0}, {"floor": "Floor 1", "value": 40.0}]
    window = (NEW_YEAR, NEW_YEAR)
    got = asyncio.run(metered.priced_each(rows, "kWh", question, window, "UTC", sparql))
    assert [r.get("cost") for r in rows] == ([12.5, 10.0] if costs else [None, None])
    assert bool(got) is costs
