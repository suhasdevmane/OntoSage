# -*- coding: utf-8 -*-
"""Which of the building's registers and topics have the words of a question in their names.

"Are we over budget anywhere?" was answered "none of the available data sources contain a budget
field", without a lookup, by a building with a register of cost lines whose first figure is the
budget. The model cannot ask for what it does not know is there. The names are given with the
question, as a guess made from its words; what the rows say is still looked up.

The scored vocabulary is the register lane's (``record_registry.rank_record_classes``), which is
read from the ontology's own lay terms, so a new building's registers are known here at once.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, is_dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from . import by_meaning
from . import registers as reg

#: Below this a register shares one common word with the question.
_LEAST_SCORE = 4.0
_FIELDS_SHOWN = 14
_REGISTERS_SHOWN = 2
_TOPICS_SHOWN = 3
#: Fields nearly every register has say nothing about which one it is.
_COMMON = frozenset(
    {"recordId", "recordOwner", "recordStatus", "effectiveFrom", "evidenceReference", "label",
     "onFloorEntity", "locatedInSpace"}
)  # fmt: skip
#: First words of a register's title that people use for other things.
_LOOSE = frozenset(
    {"access", "accessible", "asset", "building", "circulation", "condition", "department", "door",
     "event", "operating", "planned", "public", "room", "service", "work", "energy", "teaching",
     "closure", "emergency", "fire"}
)  # fmt: skip


#: Words of a question that say how it is asked and nothing of what it is about.
_ASKING = frozenset(
    "about after again all also and any anyone anything are been before best between can come could "
    "current currently date did does doing done during each ever every for from get give good has "
    "have here how into its just keep know last late like list long look made make many may mean "
    "more most much must need new next not now off often one only our out over per please possible "
    "recent right see should show since some still such take tell than that the their them then "
    "there these they thing this those time today too under use used using very want was way week "
    "well were what when where which while who whose why will with work would year yes yet you "
    "your month day days hour hours minute number compared something somewhere building room "
    "rooms floor place site area space people person first second third three two four five six".split()
)
#: A word that stands in more rows than this tells no row from another.
_RARE = 40
_ROWS_SHOWN = 4
#: One word alone counts when at least this many rows are named by it: pumps, extinguishers. In
#: one row's name, or in a note, it is there by chance.
_A_KIND_OF_THING = 3
#: Longer values are notes: every word is in one of them somewhere.
_SHORT = 60


def _stem(word: str) -> str:
    return re.sub(r"(?:ies|y|es|s)$", "", word) if len(word) > 3 else word


_Rows = Dict[str, Set[Tuple[str, int]]]


def _index(book: reg.Registers) -> Tuple[_Rows, _Rows]:
    """Each word -> the rows (register, position) with it: anywhere, and in the row's name."""
    held = getattr(book, "_words_of_rows", None)
    if held is None:
        anywhere: _Rows = {}
        in_names: _Rows = {}
        for name, rows in book.rows.items():
            for i, row in enumerate(rows):
                values = [
                    v for k, v in row.fields.items() if k not in reg._FILING and len(v) <= _SHORT
                ]
                for word in {_stem(w) for text in (row.label, *values) for w in reg.words(text)}:
                    anywhere.setdefault(word, set()).add((name, i))
                for word in {_stem(w) for w in reg.words(row.label)}:
                    in_names.setdefault(word, set()).add((name, i))
        held = book._words_of_rows = (anywhere, in_names)  # type: ignore[attr-defined]
    return held


def rows_saying(
    question: str, book: reg.Registers, near: Optional[Callable[[str], bool]] = None
) -> List[str]:
    """The registers with rows that hold the question's rarer words, and one row of each.

    "When was the last evacuation drill?" was answered "not recorded": the drill is a row of the
    register of fire-safety assets, whose name says nothing of drills. "Which pumps are due a
    service?" was answered from one of the three registers with pumps in them.

    ``near`` says whether a row (its id) is near the question in meaning, once there is an index
    of them. A shared word is little: of 33 questions with such rows in 70 (28 December 2026) most
    rows were about something else, as the cold water tank for "during cold and flu season".
    """
    anywhere, in_names = _index(book)
    asked = {_stem(w): w for w in reg.words(question) if len(w) > 3 and w not in _ASKING}
    per: Dict[Tuple[str, int], Set[str]] = {}
    for stem, word in asked.items():
        rows = anywhere.get(stem) or set()
        if 0 < len(rows) <= _RARE:
            for at in rows:
                per.setdefault(at, set()).add(word)
    things = {
        word
        for stem, word in asked.items()
        if _A_KIND_OF_THING <= len(in_names.get(stem) or ()) <= _RARE
    }
    per = {at: said for at, said in per.items() if len(said) >= 2 or said & things}
    if near is not None:
        per = {(name, i): said for (name, i), said in per.items() if near(book.rows[name][i].id)}
    by_register: Dict[str, List[Tuple[int, int]]] = {}
    for (name, i), said in per.items():
        by_register.setdefault(name, []).append((-len(said), i))
    out = []
    order = sorted(by_register, key=lambda n: (min(by_register[n])[0], len(by_register[n]), n))
    for name in order[:_ROWS_SHOWN]:
        best = min(by_register[name])
        alike = [i for score, i in sorted(by_register[name]) if score == best[0]]
        row = book.rows[name][alike[0]]
        words = ", ".join(sorted(per[(name, alike[0])]))
        out.append(
            f"- {len(alike)} row{'s' if len(alike) > 1 else ''} of the register "
            f"'{book.titles.get(name, name)}' with {words}: {row.id} "
            f"{row.called if row.label else ''}"[:220]
        )
    return out


def _by_first_word(question: str, titles: Dict[str, str]) -> List[str]:
    """Registers whose title begins with a word of the question that no other title begins with."""
    firsts = {name: (reg.words(title) or [""])[0] for name, title in titles.items()}
    how_many = Counter(firsts.values())
    said = {re.sub(r"(?:ies|s)$", "", w) for w in reg.words(question)}
    return sorted(
        name
        for name, first in firsts.items()
        if len(first) > 3
        and first not in _LOOSE
        and how_many[first] == 1
        and re.sub(r"(?:y|s)$", "", first) in said
    )


def registers_for(question: str, book: reg.Registers, classes: Sequence[Any]) -> List[str]:
    """The registers a question's words fit, best first."""
    from orchestrator.services.record_registry import rank_record_classes

    ranked = [
        c.local_name
        for score, c in rank_record_classes(question or "", list(classes))
        if score >= _LEAST_SCORE and c.local_name in book.rows
    ]
    held = {n: t for n, t in book.titles.items() if n in book.rows}
    return (ranked or _by_first_word(question, held))[:_REGISTERS_SHOWN]


def _fields(rows: Sequence[reg.Record]) -> List[str]:
    keys = Counter(k for r in rows for k in r.fields if k not in _COMMON and k not in reg._FILING)
    return [k for k, _ in sorted(keys.items(), key=lambda kv: (-kv[1], kv[0]))][:_FIELDS_SHOWN]


def _in_the_log(title: str, tools: Any) -> str:
    """The live log that holds what a register lists some of, in words, or "".

    Named as a register alone, "how long do plumbing jobs take?" was read from thirty-four rows
    that give no trade, beside a log with the trade, the start and the end of every job.
    """
    kind = _logged_kind(title, tools)
    if not kind:
        return ""
    return (
        f"{_THE_LOG_OF.format(kind=kind)}: use this and not the register '{title}' to count or "
        "list them, or for how long they take"
    )


_THE_LOG_OF = (
    "- the live log of {kind}s (query_events), which holds every one with its room, status, "
    "start and end, and for work orders the trade and the priority"
)


def _logged_kind(said: str, tools: Any) -> str:
    """The one kind of logged event some words name, when this building has a log; or ""."""
    from .toolbox import _event_kind

    return _event_kind(said) if getattr(tools, "_events", None) is not None else ""


#: "When was the air last tested?" is about the air, and not the conditioning of it.
_THE_AIR_RE = re.compile(
    r"\bair\b(?!\s*-?\s*(?:con|handling|source|flow|lock|curtain|duct|filter|pump|tight))", re.I
)
#: "Has anyone logged it?" counts nobody.
_THE_PEOPLE_RE = re.compile(
    r"\b(?:people|persons|busy|busiest|empt(?:y|iest)|full(?:est)?|crowd\w*|occup\w*|footfall|"
    r"unused|anyone\s+(?:in|there|here)|how\s+many|desks?|seats?|using|used)\b",
    re.IGNORECASE,
)


async def measured(tools: Any, question: str) -> Dict[str, int]:
    """The quantities a question's words mean that sensors here measure -> how many sensors.

    "Which teaching rooms get stuffy in the afternoon?" was looked for in a register of
    complaints and in the documents, and answered "not recorded", in a building with a CO2 sensor
    in 280 places (BUG-2011). The words are read as the rest of the system reads them: the
    building's own names for its quantities, then the lay terms of the ontology.
    """
    from orchestrator.services.sensor_binder import detect_quantities

    from . import question_notes

    if question_notes.nothing_measures_it(question):
        return {}
    building = getattr(tools, "building_id", "") or None
    found = list(detect_quantities(question, None, building) or [])
    if not found and getattr(tools, "_concepts", None):
        concepts = [
            m.to_dict() if hasattr(m, "to_dict") else m for m in await tools._concepts(question)
        ]
        found = list(detect_quantities(question, concepts, building) or [])
    if not found and _THE_AIR_RE.search(question or ""):
        found = list(await tools._specs("air quality"))
    book = await tools._map()
    out: Dict[str, int] = {}
    for spec in found:
        sensors = book.sensors([spec])
        # A lay term is named for the feeling ("too cold"); what is read there is a temperature.
        names = Counter(n for point, _ in sensors for n in book.quantities_of(point))
        name = spec.name if spec.name in names or not names else names.most_common(1)[0][0]
        people = name.startswith("occupancy")
        if sensors and not (people and not _THE_PEOPLE_RE.search(question or "")):
            # Told "energy submeter (6 sensors)", the model gave the meter as the place to read.
            said = re.sub(r"\s+(?:sub)?meter$", "", name.replace("_", " "))
            out[said] = max(out.get(said, 0), len(sensors))
    return out


async def _near_in_meaning(tools: Any, question: str) -> Optional[Callable[[str], bool]]:
    """Whether a row (its id) or a topic (its name) is near the question; None with no index."""
    from .toolbox import by_meaning_on

    if not by_meaning_on():
        return None
    called = await by_meaning.called_near(tools, question)
    return None if called is None else called.__contains__


async def in_words(tools: Any, question: str) -> str:
    """The registers and topics that fit, in a few lines for the model, or ""."""
    book, classes = await tools._book()
    lines = []
    read = await measured(tools, question)
    if read:
        what = ", ".join(f"{name} ({n} sensors)" for name, n in read.items())
        lines.append(
            f"- measured here: {what}. If the question asks how it is, was or usually is, or "
            "where it is highest, read it: read_now, read_period, rank_places, what_is_usual"
        )
    for name in registers_for(question, book, classes):
        rows = book.rows[name]
        title = book.titles.get(name, name)
        logged = _in_the_log(title, tools)
        if logged:
            lines.append(logged)
            continue
        lines.append(f"- register '{title}', {len(rows)} rows, with {', '.join(_fields(rows))}")
    logged = _logged_kind(question, tools)
    if logged and not any("query_events" in line for line in lines):
        # A building may log its work orders and have no register of that name. "How many were
        # raised in that week?" was told that it keeps none.
        lines.append(_THE_LOG_OF.format(kind=logged) + ": count or list them from it")
    facts = await tools._capabilities(question) if tools._capabilities else []
    labels = [
        str((asdict(f) if is_dataclass(f) else dict(f)).get("label") or "") for f in list(facts)
    ]
    near = await _near_in_meaning(tools, question)
    topics = [x for x in dict.fromkeys(labels) if x and (near is None or near(x))][:_TOPICS_SHOWN]
    if topics:
        lines.append("- described by the building: " + "; ".join(f"'{t}'" for t in topics))
    lines += rows_saying(question, book, near)
    if not lines:
        return ""
    return (
        "Held here under words of the question. A guess from its words: use what fits and pass "
        "over what does not. Read it (query_records for a register, find_facility_or_topic for "
        "a description) before saying that something is not recorded:\n" + "\n".join(lines)
    )
