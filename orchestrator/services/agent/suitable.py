"""Rooms that meet several needs at once: quiet AND free AND big enough AND with a projector.

Plan of 24 December 2026, v3, step S5.

WHY THIS IS ONE LOOKUP. Asked one need at a time, a model gets one list per need, each cut to
its first rows, and has to intersect them itself; the room that meets all of them may be on
none of the lists it was shown. Here every need is checked for every room and only the result
is returned.

THREE ANSWERS PER ROOM AND NEED: met, not met, and NOT RECORDED. A room whose seats nobody
wrote down is neither big enough nor too small, so it is reported apart. A need no record can
answer for any room is named in ``could_not_check`` and filters nothing: dropped in silence, it
would read as met.

This module holds the parts that need no store: what a record says about a feature, and how
the verdicts combine. The toolbox reads the sensors, the log and the graph.

Building-agnostic: a feature is matched on the words of the building's own records, whatever
their fields are called, and no register is named here.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import by_meaning
from .catalogue import Kept, Place, RunQuery, bindings
from .registers import _FILING, Record, Registers, _joined, plain, words

#: Rooms shown in full. The count is always of all of them.
SHOWN = 12
#: Rooms that are at least named, when more than those meet every need.
NAMED = 40
#: Rooms that miss one need only, shown when none meets them all.
CLOSEST = 5
#: With fewer rooms than this that meet every need, those one need short are shown too.
FEW = 3

#: A register with one of these fields records things that HAPPEN in a room (a booking, a
#: lecture, an incident) and not what the room has. A lecture on projectors is not a projector.
_HAPPENING = frozenset(
    {"startsat", "endsat", "starttime", "endtime", "effectiveto", "completeddate", "completedat"}
)
#: Fields that say who keeps a record and where it is filed, never what the room is like.
_ABOUT_THE_RECORD = _FILING | frozenset(
    {
        "recordId", "recordOwner", "recordStatus", "evidenceReference", "locationText",
        "responsibleRole", "effectiveFrom", "surveyedBy", "onFloor", "onFloorEntity",
    }
)  # fmt: skip
#: Statuses of a record that is simply in force.
_NOTHING_TO_SAY = frozenset({"active", "current", "in force"})
#: A longer value is a sentence somebody wrote, and is no word to ask by.
_A_SHORT_VALUE = 40
_NO = re.compile(r"^(?:no|none|not?\b.*|n/a|nil|absent|unavailable)$", re.IGNORECASE)

#: Brick classes nobody is sent to, beside the ones the recommendation lane already leaves out.
_ALSO_NOT_FOR_PEOPLE = frozenset(
    {"Staircase", "Corridor", "Hallway", "Rooftop", "Elevator", "Outdoor_Area"}
)
#: The same said by the name, where the model types a way out as any other space.
_WAY_OUT_RE = re.compile(
    r"\b(?:(?:fire|emergency)\s+(?:exit|escape)|escape\s+route|assembly\s+point|stair\s?wells?|"
    r"stairs?|risers?|shafts?)\b",
    re.IGNORECASE,
)


@dataclass
class Need:
    """One need, and what is known of it for each room."""

    said: str
    #: The field a room's row shows it under.
    key: str
    #: room IRI -> met or not met. A room that is absent has nothing recorded.
    met: Dict[str, bool] = field(default_factory=dict)
    shown: Dict[str, Any] = field(default_factory=dict)
    #: A number to order the rooms by, lowest first, when this need asks for the best room.
    order: Dict[str, float] = field(default_factory=dict)
    note: str = ""
    #: False when it only puts the rooms in order: "the quietest" rules no room out.
    filters: bool = True
    #: What is recommended for the reading, for a word that sets no limit: "heated", "stuffy".
    advised: Dict[str, Any] = field(default_factory=dict)


def _stems(names: Iterable[str]) -> Set[str]:
    return {re.sub(r"(?<=\w{3})s$", "", w) for w in names}


def not_for_people(place: Place) -> bool:
    """Whether nobody works, studies or meets in a room of this kind."""
    from orchestrator.services.deliberation.candidates import NON_OCCUPIABLE_KINDS

    return bool(
        set(place.types) & (NON_OCCUPIABLE_KINDS | _ALSO_NOT_FOR_PEOPLE)
        or _WAY_OUT_RE.search(place.label or place.said)
    )


def for_machines(place: Place) -> bool:
    """Whether a room is kept for equipment or goods, so that no comfort range applies to it."""
    from orchestrator.services.deliberation.candidates import NON_OCCUPIABLE_KINDS

    for_a_visit = {"Restroom", "Toilet", "Stairwell"}
    return bool(set(place.types) & (NON_OCCUPIABLE_KINDS - for_a_visit))


def _so_called(rooms: Sequence[Place], pattern: Any, kind: str, general: str) -> List[Place]:
    """The rooms of a kind that are called what was asked, when that is not the kind's own name.

    Seminar rooms are typed Conference_Room beside the meeting rooms. Asked for, they are the ones
    called so; "meeting rooms" stands for all of them (CAVEAT-2168).
    """
    asked = _stems(words(pattern.search(kind).group(0))) - _stems(words(general)) - {"room"}
    typed = {w for r in rooms for t in r.types for w in words(t.replace("_", " "))}
    if not asked or asked & _stems(typed):
        return []
    return [r for r in rooms if asked <= _stems(words(r.label))]


def called(rooms: Sequence[Place]) -> Dict[str, int]:
    """What rooms are called without their numbers, and how many are called so, commonest first.

    {} when nearly each has a name of its own.
    """
    held: Dict[str, int] = {}
    for r in rooms:
        said = [w for w in re.findall(r"[^\W\d_]+|\S*\d\S*", r.label or "")]
        kept = [w for w in said if not re.search(r"\d", w)]
        if len(kept) > 1 and kept[0].lower() in ("room", "space"):
            kept = kept[1:]  # "Room 2.13 - Meeting Room"
        name = " ".join(kept) or "no name"
        held[name] = held.get(name, 0) + 1
    if len(held) > max(6, len(rooms) // 3):
        return {}
    return dict(sorted(held.items(), key=lambda kv: (-kv[1], kv[0])))


def of_kind(rooms: Sequence[Place], kind: str) -> Optional[List[Place]]:
    """The rooms of a kind said in words; None when the building model types none so."""
    from orchestrator.services.room_kind_words import _KIND_WORDS

    def says(room: Place, wanted: Set[str]) -> bool:
        named = (w for text in (*room.types, room.label) for w in words(text.replace("_", " ")))
        return wanted <= _stems(named)

    any_room = {"room", "space", "area", "place", "any"}
    for pattern, names, general in _KIND_WORDS:
        if not pattern.search(kind or ""):
            continue
        classes = {c.lower() for c in names}
        held = [r for r in rooms if {t.lower() for t in r.types} & classes]
        # A "computer lab" is ten of the seventy-one laboratories, by what the rooms are called.
        more = _stems(words(pattern.sub(" ", kind))) - any_room
        if held:
            held = [r for r in held if more and says(r, more)] or held
            return _so_called(held, pattern, kind, general) or held
        break
    want = _stems(words(kind)) - any_room
    if not want:
        return list(rooms)
    return [r for r in rooms if says(r, want)] or None


def kind_ranked(question: str) -> str:
    """The kind of room a question wants put in order, in its own words, or "".

    "Which meeting room is the warmest?" was answered with a research laboratory: the ranking was
    made over every room, and nothing said that it should not be (BUG-2214).
    """
    from orchestrator.services.room_kind_words import _KIND_WORDS

    text = question or ""
    named = [(p, m) for p, _classes, _said in _KIND_WORDS for m in [p.search(text)] if m]
    if len(named) != 1:
        return ""
    pattern, found = named[0]
    if re.search(
        r"\b(?:rooms?|places?|spaces?|areas?|zones?|floors?)\b(?!\s+-?\d)",
        pattern.sub(" ", text),
        re.I,
    ):
        return ""  # "which room is as warm as the labs?" is of any room
    before = text[: found.start()]
    asked = re.search(
        r"\b(?:which|what|any|all|every|how\s+many|the\s+[a-z]+est|(?:most|least)\s+[a-z]+|rank|compare|"
        r"list|order)\b(?:\s+(?!than\b|as\b|near\b|next\b|to\b|from\b)[\w'-]+){0,3}\s*$",
        before,
        re.IGNORECASE,
    )
    return found.group(0) if asked else ""


#: Rooms asked for by what is done in them.
TEACHING_RE = re.compile(
    r"\b(?:teaching|taught|lectures?|class(?:es)?)\b|\bclassrooms?\b", re.IGNORECASE
)
_TIMETABLE_RE = re.compile(r"timetabl|\bteaching\b|\blecture", re.IGNORECASE)


def taught_in(rooms: Sequence[Place], book: Registers) -> Dict[str, str]:
    """Room IRI -> how many sessions a timetable holds there, in words.

    "Which teaching rooms get stuffy?" was answered for one seminar room: no room of the model is
    typed a teaching room, and the timetable names every room that is taught in.
    """
    named = {_joined(plain(r.local)): r.iri for r in rooms}
    held: Dict[str, int] = {}
    for name, rows in book.rows.items():
        title = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", book.titles.get(name, name))
        if not _TIMETABLE_RE.search(title):
            continue
        for row in rows:
            parts = (
                _joined(plain(p))
                for key, value in row.fields.items()
                if key not in _FILING
                for p in value.split("; ")
            )
            for iri in {named[p] for p in parts if p in named}:
                held[iri] = held.get(iri, 0) + 1
    return {iri: f"{n} timetabled sessions" for iri, n in held.items()}


def records_about(rooms: Sequence[Place], book: Registers) -> Dict[str, List[Record]]:
    """Each room's rows in the registers that say what is in it or what it is like."""
    named = {_joined(plain(r.local)): r.iri for r in rooms}
    out: Dict[str, List[Record]] = {}
    for rows in book.rows.values():
        if _HAPPENING & {_joined(plain(key)) for row in rows for key in row.fields}:
            continue
        for row in rows:
            at = {
                named[part]
                for key, value in row.fields.items()
                if key not in _FILING
                for part in (_joined(plain(p)) for p in value.split("; "))
                if part in named
            }
            for iri in at:
                out.setdefault(iri, []).append(row)
    return out


def says(record: Record, want: Set[str]) -> Optional[Tuple[bool, str, str]]:
    """(met, the field, the words shown) when a record speaks of a feature, else None."""
    by_value: Optional[Tuple[bool, str, str]] = None
    by_name: Optional[Tuple[bool, str, str]] = None
    for key in sorted(record.fields):
        if key in _ABOUT_THE_RECORD:
            continue
        value = record.fields[key]
        named = _stems(words(key))
        if value.lower() in ("true", "false"):
            if want <= named:
                return value.lower() == "true", key, f"{key}: {value}"
            continue
        said = _stems(words(value))
        if want <= said:
            by_value = by_value or (True, key, f"{key}: {value}")
        elif want <= (named | said) and want & named:
            by_name = by_name or (not _NO.match(value.strip()), key, f"{key}: {value}")
    # A projector whose record says "failed" is there and does not work: the status goes with it.
    state = record.fields.get("recordStatus", "")
    status = f" (status: {state})" if state and state.lower() not in _NOTHING_TO_SAY else ""
    if by_value:
        return (*by_value[:2], by_value[2] + status)
    if want <= _stems(words(record.label)):
        return True, "label", record.label + status
    return by_name and (*by_name[:2], by_name[2] + status)


def feature(phrase: str, rooms: Sequence[Place], about: Dict[str, List[Record]]) -> Need:
    """What the building's records say of one feature, room by room.

    A room is known NOT to have it only when a record of the same kind, and with the same field,
    is held for it and says otherwise. A room no such record mentions is left unknown.
    """
    need = Need(phrase, "features")
    want = _stems(words(phrase)) - {"with", "has", "have", "room"}
    if not want:
        return need
    asked_of: Set[Tuple[str, str]] = set()
    heard_in = {
        room.iri: [(row, s) for row in about.get(room.iri, []) if (s := says(row, want))]
        for room in rooms
    }
    # When the records keep a field for it, only that field answers: "power access: at every seat"
    # does, and a door that "drops arms on power loss" does not make a room one with power.
    kept_as = {s[1] for found in heard_in.values() for _, s in found if want & _stems(words(s[1]))}
    for room in rooms:
        found = [
            (row, s) for row, s in heard_in[room.iri] if not kept_as or s[1] in kept_as | {"label"}
        ]
        asked_of |= {(row.register, s[1]) for row, s in found}
        yes = next((s for _, s in found if s[0]), None)
        if yes:
            need.met[room.iri], need.shown[room.iri] = True, yes[2]
        elif found:
            need.met[room.iri], need.shown[room.iri] = False, found[0][1][2]
        elif want <= _stems(
            w for text in (*room.types, room.label) for w in words(text.replace("_", " "))
        ):
            need.met[room.iri], need.shown[room.iri] = True, room.label or room.said
    for room in rooms:
        if room.iri not in need.met and any(
            (row.register, key) in asked_of and (key == "label" or key in row.fields)
            for row in about.get(room.iri, [])
            for _, key in asked_of
        ):
            need.met[room.iri] = False
    return need


def in_their_words(phrase: str, about: Dict[str, List[Record]]) -> str:
    """What the records do say of rooms, for a feature they do not name in these words.

    "Power sockets" is "power access: at every seat" in the building's own file. The fields that
    share a word with the phrase are shown with their values; when none does, the names of the
    fields that are kept, so that the lookup can be asked again in words that exist.
    """
    want = _stems(words(phrase))
    held: Dict[str, Set[str]] = {}
    for rows in about.values():
        for row in rows:
            for key, value in row.fields.items():
                if key not in _ABOUT_THE_RECORD and len(value) <= _A_SHORT_VALUE:
                    held.setdefault(" ".join(words(key)), set()).add(value)
    near = [
        f"{key} ({', '.join(sorted(values)[:4])})"
        for key, values in sorted(held.items())
        if want & _stems(words(key)) or any(want & _stems(words(v)) for v in values)
    ]
    if near:
        return "nothing is recorded in these words. The records say: " + "; ".join(near[:6])
    if held:
        kept = sorted(held)[:24]
        return "nothing is recorded in these words. What is recorded of rooms: " + ", ".join(kept)
    return ""


def elsewhere(
    need: Need, kind: str, others: Sequence[Place], about: Dict[str, List[Record]]
) -> str:
    """The rooms of another kind that a feature is recorded for, when none of this kind is."""
    found = feature(need.said, others, about)
    have = [r.said for r in others if found.met.get(r.iri)]
    if not have:
        return ""
    return (
        f"not recorded for any {kind}. It is recorded for {len(have)} rooms of other kinds: "
        f"{', '.join(have[:8])}. Leave out kind to search those"
    )


@dataclass
class Capacities:
    """How many people each space is declared to hold, as the building's own files settle it."""

    #: space IRI -> ``design_occupancy.DesignOccupancy``
    declared: Dict[str, Any]
    loaded_at: float

    @classmethod
    async def load(cls, run: RunQuery) -> "Capacities":
        from orchestrator.services import design_occupancy

        return cls(await design_occupancy.declared_design_occupancy(run), time.monotonic())


#: Kept because the query reads every number in the graph: 9 to 13 seconds each time.
_CAPACITIES = Kept("capacities", lambda c: bool(c.declared))


async def capacities(run: RunQuery, key: str) -> Capacities:
    """The active building's declared capacities."""
    return await _CAPACITIES.get(key, lambda: Capacities.load(run))


@dataclass
class Facilities:
    """Which rooms the building's own list of facilities places something in."""

    #: a facility's label -> the IRIs it is located in
    rooms: Dict[str, List[str]]
    loaded_at: float

    @classmethod
    async def load(cls, run: RunQuery) -> "Facilities":
        rows = bindings(
            await run(
                "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> "
                "PREFIX ontosage: <http://ontosage.org/capabilities#> "
                "SELECT DISTINCT ?label ?at WHERE { ?f a ontosage:Amenity ; rdfs:label ?label ; "
                "ontosage:locatedIn ?at } LIMIT 2000"
            )
        )
        out: Dict[str, List[str]] = {}
        for r in rows:
            out.setdefault(r["label"], []).append(r["at"])
        return cls(out, time.monotonic())


_FACILITIES = Kept("facilities", lambda f: True)


#: Words that say what a place is like, or that it is a place.
_ANY_PLACE = by_meaning.stems(
    "open quiet public shared small large free available area areas space spaces room rooms place "
    "places zone zones spot spots general common informal"
)


def placed_by_name(phrase: str, placed: Dict[str, List[str]]) -> Dict[str, str]:
    """Room IRI -> facility, for the facilities whose own name has what a phrase asks for.

    "Study areas" were found and "quiet study" was not, so "where is the least crowded place to
    study?" was told that no room is recorded as such (28 December 2026).
    """
    wanted = by_meaning.stems(phrase) - _ANY_PLACE
    out: Dict[str, str] = {}
    for label, rooms in placed.items() if wanted else ():
        # "Study area — Room 1.08 — Computer Laboratory": what it is, before where.
        if wanted <= by_meaning.stems(re.split(r"\s+[\u2014\u2013-]\s+", label)[0]):
            for iri in rooms:
                out.setdefault(iri, label)
    return out


async def facility_rooms(run: RunQuery, key: str) -> Dict[str, List[str]]:
    """The active building's facilities by label, with the places they are in."""
    return (await _FACILITIES.get(key, lambda: Facilities.load(run))).rooms


def invalidate() -> None:
    """Forget the capacities and the facilities, after the graph was changed."""
    _CAPACITIES.forget()
    _FACILITIES.forget()


@dataclass
class Combined:
    """The rooms by how they stand to every need that could be checked."""

    meets: List[Place]
    unknown: List[Place]
    #: (room, the one need it does not meet)
    one_short: List[Tuple[Place, Need]]
    checked: List[Need]
    not_checked: List[Need]
    #: (room, the needs it does not meet), for the rooms that miss the fewest, two or more each
    closest: List[Tuple[Place, List[Need]]] = field(default_factory=list)


def _rank(order: Dict[str, float]) -> Dict[str, int]:
    """Each room's place in one order, first is 0; equal figures share a place."""
    places = {value: i for i, value in enumerate(sorted(set(order.values())))}
    return {iri: places[value] for iri, value in order.items()}


def combine(rooms: Sequence[Place], needs: Sequence[Need]) -> Combined:
    """Every room against every need. A need nothing is recorded for does not filter."""
    checked = [n for n in needs if any(r.iri in n.met for r in rooms)]
    out = Combined([], [], [], checked, [n for n in needs if n not in checked])
    if not checked:
        return out  # nothing is known of any need, which no room "meets"
    for room in rooms:
        verdicts = [n.met.get(room.iri) for n in checked]
        if all(v is True for v in verdicts):
            out.meets.append(room)
        elif False not in verdicts:
            out.unknown.append(room)
        elif verdicts.count(False) == 1 and None not in verdicts:
            out.one_short.append((room, checked[verdicts.index(False)]))
        elif None not in verdicts and True in verdicts:
            missed = [n for n, met in zip(checked, verdicts) if met is False]
            if not out.closest or len(missed) < len(out.closest[0][1]):
                out.closest = []
            if not out.closest or len(missed) == len(out.closest[0][1]):
                out.closest.append((room, missed))

    ranks = [_rank(n.order) for n in checked if n.order]

    def place_in_order(room: Place) -> Tuple[Any, ...]:
        # "Quiet and bright" is neither the quietest room nor the brightest: the ranks are added.
        return (
            sum(rank.get(room.iri, len(rooms)) for rank in ranks),
            bool(owned_by(room)),
            room.said,
        )

    out.meets.sort(key=place_in_order)
    out.unknown.sort(key=place_in_order)
    out.one_short.sort(key=lambda pair: place_in_order(pair[0]))
    out.closest.sort(key=lambda pair: place_in_order(pair[0]))
    return out


def owned_by(place: Place) -> str:
    """The reader's word for a room that belongs to somebody ("office"), or ""."""
    from orchestrator.services.deliberation.candidates import access_word

    return access_word(place.types)


def row_of(place: Place, needs: Sequence[Need]) -> Dict[str, Any]:
    """One room as the lookup returns it, with what each need found there."""
    row: Dict[str, Any] = {"room": place.said, "name": place.label or place.said}
    if place.floor is not None:
        row["floor"] = place.floor
    owner = owned_by(place)
    if owner:
        row["belongs_to_the_people_of_this"] = owner
    for need in needs:
        if place.iri not in need.shown:
            continue
        if need.key == "features":
            row.setdefault("features", {})[need.said] = need.shown[place.iri]
        else:
            row[need.key] = need.shown[place.iri]
    return row


#: How many rooms are named beside a need that nothing is recorded for.
NEARLY = 5


def result_of(
    found: Combined, needs: Sequence[Need], pool: int, left_out: int, within: str, statuses: Any
) -> Dict[str, Any]:
    """The lookup's result. ``statuses`` is (ok, nothing matched)."""
    ok, nothing = statuses
    result: Dict[str, Any] = {
        "status": ok if found.meets else nothing,
        "within": within,
        "rooms_considered": pool,
        "needs": [
            {
                "need": n.said,
                **(
                    {"rooms_that_meet_it": sum(1 for v in n.met.values() if v)}
                    if n.filters
                    else {"no_limit_given": "this puts the rooms in order and rules none out"}
                ),
                "rooms_with_nothing_recorded": pool - len(n.met),
                **({"note": n.note} if n.note else {}),
            }
            for n in found.checked
        ],
        "matched": len(found.meets),
    }
    if left_out:
        result["left_out"] = f"{left_out} rooms nobody works in (plant, stores, toilets, stairs)"
    if found.not_checked:
        result["could_not_check"] = [
            f"{n.said}: {n.note or 'nothing is recorded about this for any of these rooms'}"
            for n in found.not_checked
        ]
    if found.meets and any(n.key == "holds" for n in found.not_checked):
        # "Free for the whole day and can accommodate 20 people", of rooms whose size nobody knows.
        some = [r for r in found.meets if not owned_by(r)][:NEARLY] or found.meets[:NEARLY]
        others = " and ".join(n.said for n in found.checked)
        result["_goes_with_too"] = {
            "unless": "|".join(rf"\b{re.escape(r.said.lower())}\b" for r in found.meets),
            "text": f"{len(found.meets)} room{'s are' if len(found.meets) > 1 else ' is'} otherwise "
            f"suitable ({others})"
            f"{', among them' if len(found.meets) > len(some) else ':'} "
            f"{', '.join(r.said for r in some)}.",
        }
        result["_goes_with"] = {
            "unless": r"\b(?:not|no|never|un\w+|cannot|can't|without)\b[^.]{0,90}\b(?:seats?|people|hold|"
            r"capacit\w+|size|big|large|accommodate|record\w*)\b|\b(?:seats?|people|hold|capacit\w+|size)\b"
            r"[^.]{0,60}\b(?:not|no|unknown)\b",
            "text": "How many people these rooms hold is not recorded, so check the size before "
            "you count on one.",
        }
    if found.meets:
        shown = found.meets[:SHOWN]
        result["rooms"] = [row_of(r, needs) for r in shown]
        if len(found.meets) > len(shown):
            result["rooms_not_listed"] = len(found.meets) - len(shown)
            if len(found.meets) <= NAMED:
                result["all_that_meet_it"] = [r.said for r in found.meets]
        ordered = [n.said for n in found.checked if n.order]
        if ordered:
            result["best_first_by"] = (
                ordered[0]
                if len(ordered) == 1
                else f"{' and '.join(ordered)} together, each counted the same"
            )
        open_to_all = [r for r in found.meets if not owned_by(r)]
        if any(owned_by(r) for r in shown):
            result["not_an_office_or_laboratory"] = [r.said for r in open_to_all[:SHOWN]]
        if len(found.meets) < FEW and found.one_short:
            # One room was called the only quiet one: four quieter ones were booked (BUG-1881).
            result["miss_one_need"] = [
                {**row_of(r, needs), "does_not_meet": n.said} for r, n in found.one_short[:CLOSEST]
            ]
    elif found.checked:
        result["note"] = (
            "no room is recorded as meeting all of these. Say which need no room meets, or which "
            "rules most of them out, and name the closest room with what it misses"
        )
        result["miss_one_need"] = [
            {**row_of(r, needs), "does_not_meet": n.said} for r, n in found.one_short[:CLOSEST]
        ]
        if not found.one_short and found.closest:
            # "None of the meeting rooms meet all of those conditions" and nothing more (BUG-1922).
            result["closest_rooms"] = [
                {**row_of(r, needs), "does_not_meet": [n.said for n in missed]}
                for r, missed in found.closest[:CLOSEST]
            ]
    else:
        result["note"] = "none of these needs is recorded for any room, so no room can be chosen"
    if found.unknown and found.checked:
        result["may_meet_them"] = {
            "why": "nothing recorded rules these out, and at least one need is not recorded",
            "rooms": len(found.unknown),
            "first": [r.said for r in found.unknown[:8]],
        }
    return result
