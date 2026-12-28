"""The unit a reading is measured in, resolved from the modality config (BUG-257).

``_unit_for_kind`` in the orchestrator hardcoded eight units behind nine
``if "temperature" in text`` branches, while ``config/saturation_modalities.yaml``
declares thirty-five modalities each carrying its own ``sat.unit``. So a sound
level, an illuminance reading and a PM2.5 concentration — all of which bldg1
instruments and saturates — reached the narration with no unit at all, and the
answer said the unit was unspecified about a quantity the config names in one
line. That is the code-constant-restating-config drift the project's own design
contract forbids (rule 2: if a fact can live in the config or the ontology, it
does not belong in a code constant).

Resolution order, strongest evidence first:

1. A unit asserted on the point itself (``brick:hasUnit`` / ``qudt:hasUnit``).
   The building said it; nothing here second-guesses that.
2. The modality config, matched on Brick class AND label. Class alone is not
   enough — PM1, PM2.5, PM10 and TVOC are all ``Particulate_Matter_Sensor`` and
   are told apart only by the label, so ``ModalitySpec.matches`` does both.
3. Nothing. An unknown quantity gets no unit rather than a plausible one; a
   number printed in the wrong unit is a wrong answer, and "unspecified" is
   merely an incomplete one.

Loaded through ``coverage_audit.load_modalities``, the one loader that merges the
shared config with ``input/<id>/saturation_modalities.yaml``. Reading the shared
file directly is how a building-agnostic feature stops being one.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from shared.utils import get_logger

logger = get_logger(__name__)

#: The config stores machine tokens; an answer needs the printed form. A token
#: with no entry is passed through unchanged, so a new modality is never blocked
#: on editing this table.
_DISPLAY: Dict[str, str] = {
    "degc": "°C",
    "degf": "°F",
    "percent": "%",
    "pct": "%",
    "ppm": "ppm",
    "ppb": "ppb",
    "ug/m3": "µg/m³",
    "mg/m3": "mg/m³",
    "pa": "Pa",
    "kpa": "kPa",
    "m3h": "m³/h",
    "m3/h": "m³/h",
    "m3/s": "m³/s",
    "l": "L",
    "l/s": "L/s",
    "kwh": "kWh",
    "kw": "kW",
    "w": "W",
    "w/m2": "W/m²",
    "db": "dB",
    "dba": "dB(A)",
    "lux": "lux",
    "k": "K",
    "kg": "kg",
    "mm": "mm",
    "hours": "hours",
    "persons": "people",
    "bays": "bays",
    "count": "count",
    "index": "index",
}

#: Quantities where a unit would be nonsense next to a number. A contact sensor
#: reading 1 is open, not "1 binary".
#: The same units as people, point lists and BACnet write them ("degrees-fahrenheit",
#: "US gallons per minute"), with "-", "_" and "." read as a space. A unit written in one of these
#: ways was printed as it stood and judged by no range (BUG-2177). "ton" is not here: it is a
#: weight and a cooling power, and only the building knows which.
_WORDS: Dict[str, str] = {
    written: unit
    for unit, ways in {
        "°C": "c|°c|celsius|degree celsius|degrees celsius|deg c|degrees c",
        "°F": "f|°f|fahrenheit|degree fahrenheit|degrees fahrenheit|deg f|degrees f",
        "K": "kelvin|kelvins|degrees kelvin",
        "%": "%rh|% rh|rh|%rh relative|percent rh|percent relative humidity|relative humidity",
        "ppm": "parts per million",
        "ppb": "parts per billion",
        "µg/m³": "µg/m³|μg/m³|μg/m3|ug/m³|micrograms per cubic meter|micrograms per cubic metre",
        "Pa": "pascal|pascals",
        "kPa": "kilopascal|kilopascals",
        "hPa": "hpa|hectopascal|hectopascals",
        "mbar": "mbar|millibar|millibars",
        "psi": "psig|pounds per square inch|pounds force per square inch",
        "inH₂O": "inh2o|in h2o|inwc|in wc|in w c|inches of water|inch of water|inches water column",
        "inHg": "inhg|in hg|inches of mercury",
        "cfm": "scfm|ft3/min|ft³/min|cubic feet per minute",
        "gal/min": "gpm|usgpm|gallons per minute|us gallons per minute",
        "L/s": "lps|litres per second|liters per second",
        "L/min": "l/min|lpm|litres per minute|liters per minute",
        "L/h": "l/h|lph|litres per hour|liters per hour",
        "m³/h": "m³/h|cmh|cubic meters per hour|cubic metres per hour",
        "m³/s": "m³/s|cubic meters per second|cubic metres per second",
        "L": "litre|litres|liter|liters",
        "m³": "m3|cubic meter|cubic metre|cubic meters|cubic metres",
        "gal": "gal|gals|gallon|gallons|us gallon|us gallons",
        "ft³": "ft3|cf|cubic foot|cubic feet",
        "W": "watt|watts",
        "kW": "kilowatt|kilowatts",
        "MW": "megawatt|megawatts",
        "Wh": "wh|watt hour|watt hours",
        "kWh": "kilowatt hour|kilowatt hours",
        "MWh": "mwh|megawatt hour|megawatt hours",
        "BTU": "btu|btus",
        "kBTU": "kbtu|kilo btu|kilo btus",
        "BTU/h": "btu/h|btuh|btu/hr|btus per hour",
        "kBTU/h": "kbtu/h|kbtuh|kbtu/hr|kilo btus per hour",
        "TR": "tr|tons refrigeration|tons of refrigeration|refrigeration tons|cooling tons",
        "ton-hours": "ton hours|tonhr|ton hr",
        "therms": "therm|therms",
        "MJ": "mj|megajoule|megajoules",
        "GJ": "gj|gigajoule|gigajoules",
        "lux": "luxes",
        "fc": "fc|footcandle|footcandles|foot candle|foot candles",
        "m/s": "metres per second|meters per second",
        "ft/min": "fpm|ft/min|feet per minute",
        "mph": "mph|miles per hour",
        "km/h": "km/h|kph|kmh|kilometers per hour|kilometres per hour",
        "ft²": "ft2|sq ft|sqft|square feet|square foot",
        "m²": "m2|sq m|sqm|square meters|square metres",
        "dB(A)": "db(a)|db a|decibels a",
        "dB": "decibel|decibels",
        "Hz": "hertz",
        "V": "volt|volts",
        "A": "amp|amps|ampere|amperes",
        "rpm": "rpm|revolutions per minute",
        "people": "people|person|occupants",
    }.items()
    for written in ways.split("|")
}

#: "1" is how SI writes the unit of a ratio, and "0.95 1" is not how anybody says one.
_UNITLESS = {"binary", "bool", "boolean", "state", "status", "none", "unitless", "num", "1", ""}


def display_unit(token: Optional[str]) -> str:
    """The printable form of a config unit token ('degC' -> '°C')."""
    t = (token or "").strip()
    if t.lower() in _UNITLESS:
        return ""
    low = t.lower()
    return _DISPLAY.get(low) or _WORDS.get(" ".join(re.sub(r"[-_.]", " ", low).split())) or t


def printed_units() -> frozenset:
    """Every unit there is a printed form for."""
    return (
        frozenset(_DISPLAY.values()) | frozenset(_WORDS.values()) | frozenset(_QUDT_LOCAL.values())
    )


#: QUDT publishes units as IRIs (``http://qudt.org/vocab/unit/PA``). bldg1 carries
#: both conventions on the same point — ``qudt:hasUnit <unit:PA>`` beside
#: ``brick:hasUnit "Pa"`` — and a query that binds only one loses the unit
#: whenever the building used the other (BUG-257). Only the local names this
#: estate actually uses are mapped; anything else passes through, so an unmapped
#: unit is printed as QUDT spells it rather than dropped.
_QUDT_LOCAL: Dict[str, str] = {
    "deg_c": "°C",
    "degreecelsius": "°C",
    "deg_f": "°F",
    "percent": "%",
    "ppm": "ppm",
    "ppb": "ppb",
    "pa": "Pa",
    "kilopa": "kPa",
    "lux": "lux",
    "lx": "lux",
    "decibel": "dB",
    "db": "dB",
    "kilow-hr": "kWh",
    "kilow": "kW",
    "w": "W",
    "microgm-per-m3": "µg/m³",
    "m3-per-hr": "m³/h",
    "m3-per-sec": "m³/s",
    # litres per time (BUG-1560): "L-PER-MIN" was printed as the unit of every water-flow answer
    "l-per-min": "L/min",
    "l-per-sec": "L/s",
    "l-per-hr": "L/h",
    "l-per-day": "L/day",
    "m3": "m³",
    "l": "L",
    "kilogm": "kg",
    "millim": "mm",
    "k": "K",
    # The rest of what a building's points are commonly given in, US ones included.
    "percent_rh": "%",
    "hz": "Hz",
    "v": "V",
    "a": "A",
    "va": "VA",
    "kilov-a": "kVA",
    "megaw": "MW",
    "megaw-hr": "MWh",
    "w-hr": "Wh",
    "w-per-m2": "W/m²",
    "btu_it": "BTU",
    "btu_it-per-hr": "BTU/h",
    "ft3-per-min": "cfm",
    "gal_us": "gal",
    "gal_us-per-min": "gal/min",
    "psi": "psi",
    "in_h2o": "inH₂O",
    "in_hg": "inHg",
    "hectopa": "hPa",
    "millibar": "mbar",
    "megaj": "MJ",
    "gigaj": "GJ",
    "kiloj": "kJ",
    "j": "J",
    "therm_us": "therms",
    "therm_ec": "therms",
    "ton_fg": "TR",
    "ton_fg-hr": "ton-hours",
    "ft3": "ft³",
    "fc": "fc",
    "ft-per-min": "ft/min",
    "mi-per-hr": "mph",
    "kilom-per-hr": "km/h",
    "lb": "lb",
    "ft": "ft",
    "bar": "bar",
    "m2": "m²",
    "ft2": "ft²",
    "m-per-sec": "m/s",
    "rev-per-min": "rpm",
    "hr": "hours",
    "min": "minutes",
    "lm": "lm",
}


def _unit_local(token: Optional[str]) -> str:
    """The local name of a unit IRI, WITHOUT dismembering a bare literal (BUG-512).

    This used ``_class_local``, which splits on ``/`` unconditionally because that is the
    right thing for a class IRI. For a unit it is catastrophic, and this function's own
    docstring says a bare literal is expected input -- buildings write
    ``brick:hasUnit "Pa"`` as often as they write the IRI. Every COMPOUND unit was reduced
    to its denominator:

        "L/s"   -> "s"      a flow rate became a time
        "m3/h"  -> "h"
        "mg/m3" -> "m3"     a concentration became a volume
        "L/min" -> "min"

    Thirteen live Flow_Sensor points on bldg1 declare ``"L/s"``, so this was not
    hypothetical: the estate's supply-air flow sensors reported their unit as seconds.

    A separator only delimits a local name when the token is actually an IRI or a CURIE.
    """
    s = (token or "").strip()
    if not s:
        return ""
    if "#" in s:
        return s.rsplit("#", 1)[-1]
    if "://" in s:
        return s.rsplit("/", 1)[-1]
    # A CURIE like `unit:PA` — but never something like `L/s`, where the colon is absent
    # and the slash is division rather than a path.
    if ":" in s and "/" not in s:
        return s.rsplit(":", 1)[-1]
    return s


def qudt_unit_display(iri: Optional[str]) -> str:
    """The printable form of a QUDT unit IRI ('.../unit/PA' -> 'Pa').

    Also accepts a bare literal, which is why `_unit_local` and not `_class_local`.
    """
    local = _unit_local(iri)
    if not local:
        return ""
    return _QUDT_LOCAL.get(local.lower()) or _put_together(local) or local


#: The parts QUDT puts a compound unit together from, for one no entry above has whole.
_QUDT_PARTS: Dict[str, str] = {
    "m": "m",
    "millim": "mm",
    "centim": "cm",
    "microm": "µm",
    "kilom": "km",
    "m2": "m²",
    "m3": "m³",
    "gm": "g",
    "milligm": "mg",
    "microgm": "µg",
    "sec": "s",
    "sec2": "s²",
    "hr": "h",
    "day": "day",
    "min": "min",
    "in": "in",
    "varh": "varh",
}


def _put_together(local: str) -> str:
    """ "MilliM-PER-SEC" as "mm/s", when every part of it is known; else "".

    A vibration was given as "0.51 MilliM-PER-SEC": each compound unit needed a line of its own.
    """
    over, _, under = local.lower().partition("-per-")
    parts = [_QUDT_PARTS.get(p) or _QUDT_LOCAL.get(p) for p in (over, under)]
    return "/".join(str(p) for p in parts) if under and all(parts) else ""


def _class_local(class_iri: Optional[str]) -> str:
    """Local name of a class IRI or CURIE ('brick:CO2_Level_Sensor' -> 'CO2_Level_Sensor')."""
    s = (class_iri or "").strip()
    for sep in ("#", "/", ":"):
        s = s.rsplit(sep, 1)[-1]
    return s


#: (file, when it was last written) -> what its ``units:`` block says; and what was last answered.
_STATED: Dict[tuple, Any] = {}


def units_of_the_building(building_id: Optional[str] = None) -> Dict[str, str]:
    """The ``units:`` block of the building's building.yaml: quantity, in words -> printed unit.

    Most point lists state no unit, and the shared config then says °C. A building that reads in
    °F had no way to say so but on every one of its sensors. One line does it::

        units:
          temperature: "°F"
          air flow: cfm
    """
    from orchestrator.services.deliberation.coverage_audit import LOOKS_AGAIN_AFTER_S
    from shared.building_paths import resolve_building_file
    from shared.config import settings

    building_id = building_id or settings.BUILDING_ID
    # Asked once per sensor, like the modality config and for the same reason (BUG-2181).
    recent = ("recent", building_id, resolve_building_file, os.getcwd())
    seen = _STATED.get(recent)
    if seen is not None and time.monotonic() - seen[0] < LOOKS_AGAIN_AFTER_S:
        return seen[1]
    held = _units_on_file(resolve_building_file(building_id, "building.yaml"))
    _STATED[recent] = (time.monotonic(), held)
    return held


def _units_on_file(path: Optional[Path]) -> Dict[str, str]:
    from orchestrator.services.units import normalise

    if path is None:
        return {}
    try:
        key = (str(path), path.stat().st_mtime)
        if key not in _STATED:
            import yaml

            said = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("units") or {}
            held = {
                " ".join(str(k).lower().replace("_", " ").split()): (normalise(str(v)))
                for k, v in (said.items() if isinstance(said, dict) else ())
                if v is not None
            }
            _STATED.clear()
            _STATED[key] = held
        return _STATED[key]
    except Exception as exc:  # an unreadable file is the validator's to report
        logger.warning(f"[modality_units] units of the building unreadable: {exc}")
        return {}


def stated_unit(classes: Iterable[str], building_id: Optional[str] = None) -> str:
    """What the building says its sensors of these classes read in, or "".

    The most specific line wins: "outside air temperature" before "temperature".
    """
    stated = units_of_the_building(building_id)
    if not stated:
        return ""
    of = {w for c in classes for w in re.findall(r"[a-z0-9.]+", _in_words(_class_local(c)))}
    fits = [q for q in stated if q and set(q.split()) <= of]
    return stated[max(fits, key=lambda q: len(q.split()))] if fits else ""


def _in_words(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).replace("_", " ").lower()


def unit_for_sensor(
    class_iri: Optional[str] = None,
    label: Optional[str] = None,
    *,
    building_id: Optional[str] = None,
) -> str:
    """The declared unit for a sensor: the building's modality config, then the ontology.

    Returns "" when neither declares one — deliberately, rather than guessing. The one
    remaining guess downstream typed every flow point "m³/s" and a water answer
    recommended plant off "292 m³/s" (run-3 row 132); it has been removed, so "" here
    means the narration says the unit is not recorded.
    """
    local = _class_local(class_iri)
    if not local:
        return ""
    own = stated_unit([local], building_id)
    if own:
        return own
    text = f"{label or ''} {class_iri or ''}"
    try:
        from orchestrator.services.deliberation.coverage_audit import load_modalities

        specs = load_modalities(building_id)
    except Exception as exc:  # pragma: no cover — the config is optional
        logger.debug(f"[modality_units] modality config unavailable: {exc}")
        specs = []

    # The MOST SPECIFIC matching modality names the unit (CAVEAT-1412). `parking_free`
    # declares "bays" and shares Occupancy_Count_Sensor with `occupancy`, which declares
    # "persons" and is listed first; taking the first match narrated a bay count as
    # "2.78 people". A spec that discriminates by label is the specific one, so a match
    # with a label discriminator outranks a match without -- the same rule the binder
    # applies when it homes a concept (BUG-1411).
    matched = []
    for spec in specs:
        # Same class+label discrimination the auditor uses. Matching on class
        # alone would give every Particulate_Matter_Sensor whichever of PM1,
        # PM2.5, PM10 or TVOC happens to be declared first.
        try:
            if spec.matches(local, text):
                unit = display_unit((spec.sat or {}).get("unit"))
                if unit:
                    matched.append((1 if getattr(spec, "label_contains", None) else 0, unit))
        except Exception:  # pragma: no cover — a malformed spec must not break an answer
            continue
    if matched:
        return max(matched, key=lambda m: m[0])[1]
    return _ontology_unit(local)


def _ontology_unit(class_local: str) -> str:
    """The unit the shared TBox declares for what this class measures, or "".

    TTL-first: `ontology/measurand_kinds.ttl` says a water flow sensor reports L/min and
    an air flow sensor L/s. Consulted only where the modality config named nothing, so it
    replaces a guess or a blank and never overrides a building's own declaration.
    """
    try:
        from orchestrator.services.measurand_kinds import measurand_of
        from orchestrator.services.physical_bands import band_for_measurand

        band = band_for_measurand(measurand_of(class_local))
    except Exception as exc:  # pragma: no cover — the ontology file is optional
        logger.debug(f"[modality_units] declared units unavailable: {exc}")
        return ""
    return display_unit(band.unit) if band and band.unit else ""
