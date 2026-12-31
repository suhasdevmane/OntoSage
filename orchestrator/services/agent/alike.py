# -*- coding: utf-8 -*-
"""Which things a person's word for building services means in the building's records.

"Any issues with the elevators?" was answered "none", with two open faults of the main lift in the
log, and "have you ever had any major HVAC issues?" "never", because a log names the chiller and
the lift and nobody writes "HVAC" or "elevator" there (28 December 2026). A word on the left is
asked, the words on the right are what a record may call it. Ordinary English and no building.
"""

from __future__ import annotations

import re
from typing import Dict, FrozenSet, Iterable, Set, Tuple

from orchestrator.services.agent import by_meaning

_AIR = "ahu handling ventilation fan damper extract vav fcu"
_WARM = "heating heater boiler radiator calorifier"
_COLD = "cooling chiller chilled"
_MEANS: Tuple[Tuple[str, str], ...] = (
    ("lift lifts elevator elevators", "lift elevator"),
    (
        "toilet toilets restroom restrooms washroom washrooms bathroom bathrooms lavatory wc loo loos",
        "toilet restroom washroom bathroom lavatory wc loo urinal cistern",
    ),
    ("hvac conditioning aircon climate", f"hvac conditioning aircon {_AIR} {_WARM} {_COLD}"),
    ("heating heater heaters", f"{_WARM} heat"),
    ("cooling cooler", f"{_COLD} conditioning"),
    ("ventilation ventilated", _AIR),
    ("electricity electrical electric power", "electricity electrical ups generator switchgear"),
    ("plumbing", "plumbing leak tap pipe drain toilet basin cistern"),
    ("lights lighting light lamps", "light lighting lamp luminaire bulb"),
    ("wifi internet network", "wifi network internet broadband"),
    ("solar photovoltaic pv", "solar photovoltaic pv"),
)


def _by_stem() -> Dict[str, FrozenSet[str]]:
    out: Dict[str, Set[str]] = {}
    for asked, held in _MEANS:
        for word in by_meaning.stems(asked):
            out.setdefault(word, set()).update(by_meaning.stems(held))
    return {word: frozenset(words) for word, words in out.items()}


_GROUPS = _by_stem()


def means(stem: str) -> FrozenSet[str]:
    """The stems a record may use for one that was asked for, itself included."""
    return _GROUPS.get(stem, frozenset()) | {stem}


#: "A lifted desk edge" is no lift.
_WHAT_IS_DONE_RE = re.compile(r"\b(?:lift(?:ed|ing)|heated|cooled|lit)\b", re.IGNORECASE)


_RUN_TOGETHER_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z][a-z])")


def things_in(text: str) -> Set[str]:
    """The stems of a record's words, without what was done to a thing.

    A name that is written as one word is read as its words too: "WaterPoint_Floor2_b".
    """
    said = _WHAT_IS_DONE_RE.sub(" ", str(text or ""))
    return by_meaning.stems(said) | by_meaning.stems(_RUN_TOGETHER_RE.sub(" ", said))


def fitting(wanted: Iterable[str], said: Set[str]) -> int:
    """How many of the words asked for a text has, each by any of the names it goes by."""
    return sum(1 for word in wanted if means(word) & said)
