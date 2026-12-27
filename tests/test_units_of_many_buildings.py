"""A building's units are understood however the building writes them (BUG-2177).

The unit table held the units one European building uses. A meter in gallons, a duct in cfm and a
boiler in therms were printed as they stood and then left out of every total and every comparison.
"""

from datetime import datetime, timedelta

import pytest

from orchestrator.services import units
from orchestrator.services.agent import metered
from orchestrator.services.agent.readings import Stat
from orchestrator.services.input_validators import validate_units
from orchestrator.services.utility_cost import cost_of, utility_for

pytestmark = pytest.mark.unit

START = datetime(2026, 3, 2)


@pytest.mark.parametrize(
    "written,unit,kind",
    [
        ("degrees-fahrenheit", "°F", "temperature"),
        ("F", "°F", "temperature"),
        ("%RH", "%", "ratio"),
        ("cubic-feet-per-minute", "cfm", "volumetric_flow"),
        ("gpm", "gal/min", "volumetric_flow"),
        ("inches-of-water", "inH₂O", "pressure"),
        ("PSI", "psi", "pressure"),
        ("btus-per-hour", "BTU/h", "power"),
        ("therm", "therms", "energy"),
        ("http://qudt.org/vocab/unit/GAL_US-PER-MIN", "gal/min", "volumetric_flow"),
        ("MW", "MW", "power"),
    ],
)
def test_a_unit_is_understood_however_it_is_written(written, unit, kind):
    assert units.normalise(written) == unit
    assert units.quantity_kind(written) == kind


@pytest.mark.parametrize("nonsense", ["furlongs", "widgets", "ton", "", None, "mW"])
def test_what_is_no_unit_or_could_be_two_is_not_known(nonsense):
    assert not units.is_known(nonsense)


@pytest.mark.parametrize(
    "value,frm,to,expected",
    [
        (100.0, "cfm", "L/s", 47.194745),
        (1.0, "gal", "L", 3.785412),
        (1.0, "psi", "kPa", 6.894757),
        (1.0, "inH2O", "Pa", 249.08891),
        (1.0, "therm", "kWh", 29.307107),
        (12000.0, "BTU/h", "TR", 1.0),
        (1.0, "MWh", "kWh", 1000.0),
        (50.0, "fc", "lux", 538.195521),
    ],
)
def test_a_conversion_uses_the_units_own_sizes(value, frm, to, expected):
    done = units.convert(value, frm, to)
    assert done.ok and done.value == pytest.approx(expected, rel=1e-6)


def test_the_exact_conversions_written_by_hand_are_kept():
    assert units._FACTOR[("°C", "°F")] == (1.8, 32.0)
    assert units._FACTOR[("m³/h", "L/s")] == (1 / 3.6, 0.0)


def test_every_unit_with_a_size_is_spelt_as_the_normaliser_spells_it():
    held = [u for sizes in units._SIZES.values() for u in sizes]
    assert {u: units.normalise(u) for u in held if units.normalise(u) != u} == {}


def _day_of(value: float) -> Stat:
    """Ninety-six quarter-hour readings of one value."""
    last = START + timedelta(minutes=15 * 95)
    return Stat(96, value, value, value, value * 96, START, last)


def test_a_flow_in_gallons_a_minute_is_totalled_in_gallons():
    used = metered.used(_day_of(2.0), "GAL_US-PER-MIN", 86400)
    assert (used.unit, used.amount) == ("gal", pytest.approx(2.0 * 60 * 24))


def test_a_flow_in_litres_is_still_totalled_in_litres():
    used = metered.used(_day_of(0.5), "L/s", 86400)
    assert (used.unit, used.amount) == ("L", pytest.approx(0.5 * 86400))


def test_a_heat_meter_in_btu_an_hour_is_totalled_in_btu():
    used = metered.used(_day_of(1000.0), "BTU_IT-PER-HR", 86400)
    assert (used.unit, used.amount) == ("BTU", pytest.approx(24000.0))


def test_gas_in_therms_is_costed_by_the_kilowatt_hour():
    tariff = {"rate": 0.10, "rate_unit": "kWh", "standing": 0.0}
    assert utility_for(None, "therms") == "gas"
    assert cost_of(10, "therms", 1, tariff)["energy_cost"] == pytest.approx(29.307107)
    assert cost_of(10, "gal", 1, tariff) is None


def _building(tmp_path, units_block: str):
    path = tmp_path / "building.yaml"
    path.write_text(f"building_id: x\n{units_block}", encoding="utf-8")
    return path


def test_the_units_a_building_states_are_accepted(tmp_path):
    block = 'units:\n  temperature: "°F"\n  air flow: cfm\n  water flow: gpm\n  pressure: psi\n'
    assert validate_units(_building(tmp_path, block)) == (True, [])
    assert validate_units(_building(tmp_path, "")) == (True, [])


def test_a_unit_that_is_none_is_named(tmp_path):
    fine, said = validate_units(_building(tmp_path, "units:\n  temperature: furlongs\n"))
    assert not fine and "furlongs" in said[0] and "temperature" in said[0]


def test_units_written_as_a_list_are_explained(tmp_path):
    fine, said = validate_units(_building(tmp_path, "units: [cfm]\n"))
    assert not fine and "one line for each" in said[0]
