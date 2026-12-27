"""The quantities the benchmark asks about, identified by schema class and never by building.

Every pattern here matches a Brick or OCBV class name or a unit as people write it. None names
a room, a floor, a sensor or a store.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass(frozen=True)
class Quantity:
    """One family of sensor classes and how an answer about it is recognised."""

    key: str
    class_re: str
    nouns: Tuple[str, ...]
    unit: str
    unit_re: str
    abs_tol: float
    #: Statistics a person would ask of it. A people count is asked as a peak or a low.
    stats: Tuple[str, ...] = ("mean", "max", "min")
    #: Step and margin for a threshold a question may name.
    thr_step: float = 1.0
    thr_margin: float = 1.0
    #: What the quantity can physically be. A window holding a value outside it is not asked
    #: about: a mean over a 99999 sentinel is arithmetic and not an answer.
    possible: Tuple[float, float] = (0.0, 1e6)


QUANTITIES: Tuple[Quantity, ...] = (
    Quantity(
        key="temperature",
        class_re=r"^(Zone_)?Air_Temperature_Sensor$|^Temperature_Sensor$",
        nouns=("temperature", "air temperature", "room temperature"),
        unit="°C",
        unit_re=r"°\s?C\b|℃|deg(?:rees?)?\.?\s?(?:C\b|celsius)|degrees\b|celsius",
        abs_tol=0.11,
        thr_step=0.5,
        thr_margin=0.6,
        possible=(-30.0, 70.0),
    ),
    Quantity(
        key="co2",
        class_re=r"^CO2(_Level)?_Sensor$",
        nouns=("CO2 level", "carbon dioxide level", "CO2 concentration"),
        unit="ppm",
        unit_re=r"ppm\b|parts per million",
        abs_tol=1.5,
        thr_step=10.0,
        thr_margin=25.0,
        possible=(350.0, 40000.0),
    ),
    Quantity(
        key="humidity",
        class_re=r"^(Relative_|Zone_Air_)?Humidity_Sensor$",
        nouns=("humidity", "relative humidity", "humidity level"),
        unit="%",
        unit_re=r"%|percent\b|per cent\b",
        abs_tol=0.15,
        thr_step=1.0,
        thr_margin=2.0,
        possible=(0.0, 100.0),
    ),
    Quantity(
        key="people",
        class_re=r"^Occupancy_Count_Sensor$",
        nouns=("number of people", "people count", "occupancy count"),
        unit="people",
        unit_re=r"people\b|persons?\b|occupants?\b",
        abs_tol=0.06,
        stats=("max", "min"),
        thr_step=1.0,
        thr_margin=2.0,
        possible=(0.0, 10000.0),
    ),
    Quantity(
        key="illuminance",
        class_re=r"^Illuminance_Sensor$",
        nouns=("light level", "illuminance", "lighting level"),
        unit="lux",
        unit_re=r"lux\b|lx\b",
        abs_tol=1.0,
        thr_step=10.0,
        thr_margin=25.0,
        possible=(0.0, 150000.0),
    ),
    Quantity(
        key="noise",
        class_re=r"^Sound_Level_Sensor$|^Noise_Sensor$",
        nouns=("noise level", "sound level", "noise"),
        unit="dB",
        unit_re=r"dB\s?\(?A?\)?|decibels?\b",
        abs_tol=0.15,
        thr_step=1.0,
        thr_margin=2.0,
        possible=(0.0, 140.0),
    ),
)

BY_KEY = {q.key: q for q in QUANTITIES}

#: Quantities a building rarely measures. One is usable for a "not measured here" question only
#: when the generator has checked that no class or label in the graph carries its fragment.
ABSENT_CANDIDATES: Tuple[Tuple[str, str, str], ...] = (
    ("radon", "radon", r"Bq|pCi"),
    ("ozone", "ozone", r"ppb\b|ppm\b|µg"),
    ("ammonia", "ammonia", r"ppm\b|ppb\b"),
    ("methane", "methane", r"ppm\b|%\s?LEL"),
    ("wind speed", "wind", r"m/s|mph\b|km/h|knots?\b"),
    ("soil moisture", "soil", r"%"),
    ("vibration", "vibration", r"mm/s|\bg\b|m/s"),
)

#: Units any invented sensor reading would carry; used to spot a figure in a should-refuse answer.
ANY_READING_UNIT_RE = (
    r"ppm\b|ppb\b|°\s?C\b|℃|%|lux\b|dB\b|Bq|m/s|µg|people\b|persons?\b|kWh?\b|litres?\b"
)

STAT_WORDS = {
    "mean": ("average", "mean", "average"),
    "max": ("highest", "peak", "maximum"),
    "min": ("lowest", "minimum", "lowest"),
}


def family_of(class_names: List[str]) -> Optional[Quantity]:
    """The quantity a point measures, from the local names of its classes."""
    for quantity in QUANTITIES:
        pattern = re.compile(quantity.class_re)
        if any(pattern.search(name) for name in class_names):
            return quantity
    return None
