# -*- coding: utf-8 -*-
"""A building's model made from three lists: its rooms, its equipment and its sensors.

The model is the one part of a building that OntoSage cannot do without, and it is written in Brick,
which few building managers know. Every manager has a list of rooms and a list of points. This takes
those lists as a spreadsheet, says which line is not understood and why, and writes the Turtle.

The lists can be taken out again: they are read back from the file this wrote, so the file stays the
only place where the building is described. A list that is not sent stays as it is. Rooms and floors
that another file of the model names already are used and not written a second time.

The words people use for a kind of room, equipment or reading are in ``config/model_words.yaml``;
the names of Brick's own classes work as well. Nothing here names a building.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import yaml

from orchestrator.services import sheets
from orchestrator.services.sheets import Column

_REPO = Path(__file__).resolve().parents[2]
BRICK = "https://brickschema.org/schema/Brick#"
REC = "https://w3id.org/rec#"
REF = "https://brickschema.org/schema/Brick/ref#"
UNIT = "http://qudt.org/vocab/unit/"
HBCO = "http://ontosage.org/hbco#"

ROOMS, EQUIPMENT, SENSORS = "rooms", "equipment", "sensors"
#: The most lines of one list. A list of this length is a building; a longer one is a mistake.
MOST = 20000

COLUMNS: Dict[str, List[Column]] = {
    ROOMS: [
        Column("room", "What people call it: 3.08, Main hall.", True),
        Column("floor", "The floor it is on: 3, Ground floor.", True),
        Column("type", "What it is used as: office, meeting room, toilet, plant room."),
        Column("area_m2", "Its floor area in square metres."),
        Column("seats", "How many people it is meant for."),
        Column("also_called", "Another name people use for it."),
    ],
    EQUIPMENT: [
        Column("equipment", "Its name: AHU 1, Main electricity meter.", True),
        Column("type", "What it is: air handling unit, lift, water meter.", True),
        Column("where", "The room or floor it stands in."),
        Column("serves", "The rooms, floors or equipment it serves, with a comma between them. For a "
                         "meter, what it meters. 'building' for all of it."),
    ],
    SENSORS: [
        Column("sensor", "Its name: Room 3.08 CO2.", True),
        Column("measures", "What it measures: temperature, CO2, electricity.", True),
        Column("where", "The room, floor or equipment it belongs to, or 'building'.", True),
        Column("unit", "What it reads in, such as °C, ppm or kWh. Empty: the usual unit."),
        Column("reading_id", "Its id in the database with the readings.", True),
        Column("store", "The name of that database in the console. Empty: the only one."),
    ],
}  # fmt: skip

_WHOLE = ("building", "the building", "whole building", "all")


@dataclass
class Made:
    """The model that lists make, with what is wrong in them and what was taken for granted."""

    ttl: str = ""
    wrong: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)


@dataclass
class Vocabulary:
    """The words for classes and units, and the classes the building's graph knows."""

    words: Dict[str, Dict[str, str]]
    units: Dict[str, str]
    usual: Dict[str, str]
    known: Dict[str, Dict[str, str]]
    #: For each list, the word a class is given out as: the first that is listed for it.
    shown: Dict[str, Dict[str, str]] = field(default_factory=dict)

    @classmethod
    def load(cls, known: Optional[Dict[str, Dict[str, str]]] = None) -> "Vocabulary":
        """``known``: for each list, the name of a class to its IRI, as the graph has them."""
        path = next(
            p / "model_words.yaml"
            for p in (Path("/app/config"), _REPO / "config")
            if (p / "model_words.yaml").exists()
        )
        said = yaml.safe_load(path.read_text(encoding="utf-8"))
        words: Dict[str, Dict[str, str]] = {}
        usual: Dict[str, str] = {}
        shown: Dict[str, Dict[str, str]] = {}
        for part in (ROOMS, EQUIPMENT, SENSORS):
            words[part], shown[part] = {}, {}
            for name, given in said[part].items():
                listed = given["words"] if isinstance(given, dict) else given
                if isinstance(given, dict):
                    usual[name] = given.get("unit") or ""
                shown[part][name] = str(listed[0])
                for word in listed:
                    words[part][_plain(str(word))] = name
        return cls(words, dict(said["units"]), usual, known or {}, shown)

    def class_of(self, part: str, said: str) -> str:
        """The class a word means, as an IRI, or "" when no class has that name."""
        there = self.known.get(part) or {}
        named = self.words[part].get(_plain(said)) or self.words[part].get(_plain(said).rstrip("s"))
        if named:
            return there.get(named) or _iri_of(named)
        by_name = {_plain(k): v for k, v in there.items()}
        for tried in (said, f"{said} sensor", f"{said} level sensor"):
            if _plain(tried) in by_name:
                return by_name[_plain(tried)]
        return ""

    def nearest(self, part: str, said: str) -> str:
        """The word nearest to one that is not known, to offer."""
        import difflib

        named = {_plain(k): k for k in self.known.get(part) or {}}
        near = difflib.get_close_matches(_plain(said), [*self.words[part], *named], 1, 0.6)
        return named.get(near[0], near[0]) if near else ""


def _iri_of(name: str) -> str:
    return REC + name[4:] if name.startswith("rec:") else BRICK + name


def _plain(name: Any) -> str:
    """A name as it is compared: "Meeting-Room" and "meeting room" are one."""
    return re.sub(r"[\s_\-]+", " ", str(name or "").lower().replace("₂", "2")).strip()


def _local(name: str, before: str = "") -> str:
    """A name for the graph: "3.08" and "Room 3.08" of a room are both room_3_08."""
    if before:
        name = re.sub(rf"^{before}\s+(?=\d)", "", name, flags=re.IGNORECASE)
    made = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "x"
    return f"{before}_{made}" if before and not made[0].isalpha() else made


def _short(iri: str, namespace: str) -> str:
    """An IRI under its prefix, as a person would write it."""
    for prefix, base in (("bldg", namespace), ("brick", BRICK), ("rec", REC)):
        if iri.startswith(base) and re.fullmatch(r"[A-Za-z0-9_](?:[\w.\-]*\w)?", iri[len(base) :]):
            return f"{prefix}:{iri[len(base):]}"
    return f"<{iri}>"


def _text(value: str) -> str:
    said = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")
    return f'"{said}"'


# ------------------------------------------------------------------ the lists sent
def part_of(sheet: sheets.Sheet) -> str:
    """Which of the three lists a sheet is, by its name or by its columns."""
    for part in (ROOMS, EQUIPMENT, SENSORS):
        if _plain(sheet.name).startswith(part[:5]):
            return part
    held = set(sheet.header)
    if held & {"measures", "reading_id", "sensor"}:
        return SENSORS
    if held & {"equipment", "serves"}:
        return EQUIPMENT
    return ROOMS if held & {"room", "floor"} else ""


def read(filename: str, content: bytes) -> Dict[str, sheets.Sheet]:
    """The lists in an uploaded workbook or text file."""
    known = [c.name for part in COLUMNS.values() for c in part]
    out: Dict[str, sheets.Sheet] = {}
    for sheet in sheets.read(filename, content, known):
        part = part_of(sheet)
        if part and part not in out and sheet.rows:
            out[part] = sheet
    if not out:
        raise sheets.NotATable(
            "none of its tables is a list of rooms, equipment or sensors; start from the form"
        )
    return out


# ------------------------------------------------------------------ names of things
@dataclass(frozen=True)
class Known:
    """A place or a piece of equipment that another file of the model has already."""

    name: str
    iri: str
    kind: str = "room"  # building, floor, room or equipment


class _Names:
    """Every place and piece of equipment there is, by what people call it."""

    def __init__(self, known: Iterable[Known]) -> None:
        self._whole: Dict[str, Dict[str, Known]] = {}
        self._short: Dict[str, Dict[str, Known]] = {}
        for one in known:
            self.add(one)

    def add(self, one: Known) -> None:
        """Know a thing by its name, and a room or floor also without that word."""
        said = _plain(one.name)
        self._whole.setdefault(said, {})[one.iri] = one
        short = re.sub(r"^(?:room|floor|level)\s+", "", said)
        if short and short != said:
            self._short.setdefault(short, {})[one.iri] = one

    def find(self, name: str, kinds: Sequence[str] = ()) -> Tuple[str, str]:
        """(IRI, "") or ("", why not). A whole name comes before one without its first word."""
        said = _plain(name)
        for held in (self._whole, self._short):
            found = [k for k in held.get(said, {}).values() if not kinds or k.kind in kinds]
            if len(found) == 1:
                return found[0].iri, ""
            if found:
                these = ", ".join(sorted(f"{k.name} ({k.kind})" for k in found)[:4])
                return "", f"'{name}' is the name of {len(found)} things: {these}"
        return "", f"'{name}' is in no list and not in the model"


def _floor_name(said: str) -> str:
    return f"Floor {int(said)}" if re.fullmatch(r"-?\d{1,3}", said) else said


# ------------------------------------------------------------------ making the model
class _Maker:
    def __init__(
        self, words: Vocabulary, namespace: str, known: Sequence[Known], name: str
    ) -> None:
        self.words, self.ns, self.out = words, namespace, Made()
        self.names = _Names(known)
        self.taken: Set[str] = {k.iri for k in known}
        self.machines: Set[str] = {k.iri for k in known if k.kind == "equipment"}
        whole = next((k.iri for k in known if k.kind == "building"), "")
        self.blocks: Dict[str, List[str]] = {"places": [], ROOMS: [], EQUIPMENT: [], SENSORS: []}
        self.building = whole or f"{namespace}building"
        for word in (*_WHOLE, name):
            self.names.add(Known(word, self.building, "building"))
        if not whole:
            self.blocks["places"].append(self._about(self.building, [f"{BRICK}Building"], name))

    def _about(self, iri: str, classes: Iterable[str], label: str, *more: str) -> str:
        lines = [
            f"{self.short(iri)} a {', '.join(self.short(c) for c in classes)}",
            f"rdfs:label {_text(label)}",
        ]
        return " ;\n    ".join([*lines, *more]) + " ."

    def short(self, iri: str) -> str:
        """An IRI as it stands in the file."""
        return _short(iri, self.ns)

    def new(self, local: str) -> str:
        """An IRI nothing else here has."""
        iri, n = f"{self.ns}{local}", 1
        while iri in self.taken:
            n += 1
            iri = f"{self.ns}{local}_{n}"
        self.taken.add(iri)
        return iri

    def each(
        self, part: str, sheet: Optional[sheets.Sheet]
    ) -> Iterable[Tuple[str, Dict[str, str]]]:
        """(where it stands, row) for each line that has what it needs."""
        if sheet is None:
            return
        needed = [c.name for c in COLUMNS[part] if c.needed]
        absent = [n for n in needed if n not in sheet.header]
        if absent:
            self.out.wrong.append(f"{part}: the list has no column {', '.join(absent)}")
            return
        if len(sheet.rows) > MOST:
            self.out.wrong.append(f"{part}: {len(sheet.rows):,} lines are more than {MOST:,}")
            return
        seen: Dict[str, int] = {}
        for line, row in zip(sheet.lines, sheet.rows):
            where = f"{part}, line {line}"
            empty = [n for n in needed if not row.get(n)]
            name = _plain(row.get(needed[0], ""))
            if empty:
                self.out.wrong.append(f"{where}: {', '.join(empty)} is empty")
            elif name in seen:
                self.out.wrong.append(
                    f"{where}: '{row[needed[0]]}' is on line {seen[name]} already; each needs a "
                    "name of its own"
                )
            else:
                seen[name] = line
                yield where, row

    def number(self, where: str, column: str, said: str) -> str:
        """A number as written, without its thousands sign or unit; or "" and why."""
        found = re.fullmatch(r"\s*([\d.,]+)\s*(?:m2|m²|sqm|sq m)?\s*", said, re.I)
        text = found[1].replace(",", "") if found else ""
        try:
            float(text)
            return text
        except ValueError:
            self.out.wrong.append(f"{where}: {column} is '{said}', which is no number")
            return ""

    def kind(self, part: str, where: str, said: str) -> str:
        """The class a word means, or "" and the word that is nearest."""
        found = self.words.class_of(part, said)
        if not found:
            near = self.words.nearest(part, said)
            offer = f"; did you mean '{near}'?" if near else ""
            of = {ROOMS: "room", SENSORS: "reading"}.get(part, part)
            self.out.wrong.append(f"{where}: no kind of {of} is called '{said}'{offer}")
        return found

    # -- the three lists
    def rooms(self, sheet: Optional[sheets.Sheet]) -> None:
        """Rooms, and the floors they name."""
        there = 0
        for where, row in self.each(ROOMS, sheet):
            if self.names.find(row["room"], ("room",))[0]:
                there += 1  # in another file of the model, or this room under a second name
                continue
            named = _floor_name(row["floor"])
            floor, _why = self.names.find(named, ("floor",))
            if not floor:
                floor = self.new(_local(named, "floor"))
                self.names.add(Known(named, floor, "floor"))
                part = f"brick:isPartOf {self.short(self.building)}"
                self.blocks["places"].append(self._about(floor, [f"{BRICK}Floor"], named, part))
            kind = f"{BRICK}Room"
            if row.get("type"):
                kind = self.kind(ROOMS, where, row["type"])
                if not kind:
                    continue
            more = [f"brick:isPartOf {self.short(floor)}"]
            if row.get("area_m2"):
                area = self.number(where, "area_m2", row["area_m2"])
                more += [f"brick:area [ brick:value {area} ; brick:hasUnit unit:M2 ]"] * bool(area)
            if row.get("seats"):
                seats = self.number(where, "seats", row["seats"])
                more += [f"hbco:roomCapacity {int(float(seats))}"] if seats else []
            if row.get("also_called"):
                more.append(f"rec:name {_text(row['also_called'])}")
            iri = self.new(_local(row["room"], "room"))
            classes = [kind] if kind.startswith(BRICK) else [kind, f"{BRICK}Room"]
            label = f"Room {row['room']}" if row["room"][0].isdigit() else row["room"]
            self.names.add(Known(label, iri, "room"))
            if row.get("also_called"):
                self.names.add(Known(row["also_called"], iri, "room"))
            self.blocks[ROOMS].append(self._about(iri, classes, label, *more))
        if there:
            self.out.notes.append(f"{there} rooms are in the model already and stay as they are")

    def equipment(self, sheet: Optional[sheets.Sheet]) -> None:
        """Equipment; first all the names, since one may serve another further down."""
        rows = []
        for where, row in self.each(EQUIPMENT, sheet):
            iri = self.new(_local(row["equipment"], "equipment"))
            self.names.add(Known(row["equipment"], iri, "equipment"))
            self.machines.add(iri)
            rows.append((where, row, iri))
        for where, row, iri in rows:
            kind = self.kind(EQUIPMENT, where, row["type"])
            if not kind:
                continue
            more = []
            if row.get("where"):
                place, why = self.names.find(row["where"])
                self.out.wrong += [f"{where}: {why}"] * bool(why)
                more += [f"brick:hasLocation {self.short(place)}"] * bool(place)
            serves = "brick:meters" if kind.endswith("Meter") else "brick:feeds"
            for one in self._several(row.get("serves", "")):
                place, why = self.names.find(one)
                self.out.wrong += [f"{where}: {why}"] * bool(why)
                more += [f"{serves} {self.short(place)}"] * bool(place)
            self.blocks[EQUIPMENT].append(self._about(iri, [kind], row["equipment"], *more))

    def _several(self, said: str) -> List[str]:
        """The names in one cell. A comma parts them too, unless it is inside a name."""
        out: List[str] = []
        for one in [s.strip() for s in re.split(r"[;\n]", said) if s.strip()]:
            parts = [p.strip() for p in re.split(r",|\s+and\s+", one) if p.strip()]
            out += [one] if self.names.find(one)[0] else parts
        return out

    def sensors(
        self, sheet: Optional[sheets.Sheet], stores: Sequence[str], ids: Mapping[str, str]
    ) -> None:
        """Sensors, each with the place it reads and where its readings are."""
        from orchestrator.services.units import is_known, normalise

        used: Dict[str, str] = {}
        for where, row in self.each(SENSORS, sheet):
            kind = self.kind(SENSORS, where, row["measures"])
            place, why = self.names.find(row["where"])
            self.out.wrong += [f"{where}: {why}"] * bool(why)
            store = row.get("store") or (stores[0] if len(stores) == 1 else "")
            if store not in stores:
                said = f"the store '{store}' is not set up" if store else "say which store it is in"
                more_of = f" and {len(stores) - 5} more" if len(stores) > 5 else ""
                there = ", ".join(stores[:5]) + more_of
                self.out.wrong.append(f"{where}: {said}; there is {there or 'none'}")
            reading = row["reading_id"]
            other = used.get(reading) or ids.get(reading)
            if other:
                self.out.wrong.append(f"{where}: reading_id {reading} is that of '{other}' already")
            used[reading] = row["sensor"]
            unit = normalise(row.get("unit") or self.words.usual.get(kind.rsplit("#", 1)[-1], ""))
            if unit and not is_known(unit):
                self.out.wrong.append(f"{where}: '{row['unit']}' is no unit that is known here")
            if not (kind and place and store in stores) or other:
                continue
            at = "brick:isPointOf" if place in self.machines else "brick:hasLocation"
            more = [f"{at} {self.short(place)}"]
            if unit:
                qudt = self.words.units.get(unit)
                more.append(f"brick:hasUnit {f'unit:{qudt}' if qudt else _text(unit)}")
            more.append(
                "ref:hasExternalReference [ a ref:TimeseriesReference ; ref:hasTimeseriesId "
                f"{_text(reading)} ; ref:storedAt {self.short(self.ns + _local(store))} ]"
            )
            iri = self.new(_local(row["sensor"], "sensor"))
            self.blocks[SENSORS].append(self._about(iri, [kind], row["sensor"], *more))


def make(
    lists: Mapping[str, sheets.Sheet],
    *,
    words: Vocabulary,
    namespace: str,
    building: str,
    stores: Sequence[str],
    known: Sequence[Known] = (),
    ids: Optional[Mapping[str, str]] = None,
) -> Made:
    """The model the lists make.

    ``known``: what other files of the model hold already; ``ids``: reading id -> its sensor there.
    """
    maker = _Maker(words, namespace, known, building)
    maker.rooms(lists.get(ROOMS))
    maker.equipment(lists.get(EQUIPMENT))
    maker.sensors(lists.get(SENSORS), list(stores), ids or {})
    out = maker.out
    out.counts = {
        "floors": sum(1 for b in maker.blocks["places"] if " a brick:Floor ;" in b),
        **{part: len(maker.blocks[part]) for part in (ROOMS, EQUIPMENT, SENSORS)},
    }
    untyped = sum(1 for r in (lists[ROOMS].rows if ROOMS in lists else []) if not r.get("type"))
    if untyped:
        out.notes.append(f"{untyped} rooms have no type, so 'which meeting rooms' leaves them out")
    head = (
        "# Made from the lists of rooms, equipment and sensors on the console's Model page.\n"
        "# Take the lists out there, change them and send them again; an edit here is read back\n"
        "# into them as long as it keeps this shape.\n\n"
        f"@prefix bldg:  <{namespace}> .\n@prefix brick: <{BRICK}> .\n@prefix rec:   <{REC}> .\n"
        f"@prefix ref:   <{REF}> .\n@prefix unit:  <{UNIT}> .\n@prefix hbco:  <{HBCO}> .\n"
        "@prefix rdfs:  <http://www.w3.org/2000/01/rdf-schema#> .\n"
    )
    body = [b for part in ("places", ROOMS, EQUIPMENT, SENSORS) for b in maker.blocks[part]]
    out.ttl = "\n\n".join([head, *body]) + "\n"
    return out


# ------------------------------------------------------------------ and back
def lists_in(
    ttl: str, words: Vocabulary, others: Optional[Mapping[str, str]] = None
) -> Dict[str, List[Dict[str, str]]]:
    """The lists a model made here came from. ``others``: IRI -> name of what is in other files."""
    from rdflib import RDF, RDFS, Graph, URIRef

    graph, others = Graph(), others or {}
    graph.parse(data=ttl, format="turtle")
    out: Dict[str, List[Dict[str, str]]] = {ROOMS: [], EQUIPMENT: [], SENSORS: []}
    word = {part: {_iri_of(name): said for name, said in words.shown[part].items()} for part in out}
    shown = {f"{UNIT}{q}": u for u, q in words.units.items()}

    def name(iri: Any) -> str:
        found = graph.value(iri, RDFS.label)
        return str(found) if found is not None else others.get(str(iri), str(iri).split("#")[-1])

    def said(part: str, iri: Any) -> str:
        kinds = [str(k) for k in graph.objects(iri, RDF.type)]
        kind = next((k for k in kinds if k != f"{BRICK}Room"), kinds[0])
        return word[part].get(kind) or re.split(r"[#/]", kind)[-1].replace("_", " ")

    def one(iri: Any, *paths: str) -> Any:
        return next((v for p in paths for v in graph.objects(iri, URIRef(p))), None)

    for thing in graph.subjects(RDFS.label, None):
        kinds = {str(k) for k in graph.objects(thing, RDF.type)}
        if kinds & {f"{BRICK}Building", f"{BRICK}Floor"}:
            continue
        reading = one(thing, f"{REF}hasExternalReference")
        part_of_floor = one(thing, f"{BRICK}isPartOf")
        if reading is not None:
            unit = one(thing, f"{BRICK}hasUnit")
            store = str(one(reading, f"{REF}storedAt") or "")
            out[SENSORS].append(
                {
                    "sensor": name(thing),
                    "measures": said(SENSORS, thing),
                    "where": name(one(thing, f"{BRICK}isPointOf", f"{BRICK}hasLocation")),
                    "unit": "" if unit is None else shown.get(str(unit), str(unit)),
                    "reading_id": str(one(reading, f"{REF}hasTimeseriesId") or ""),
                    "store": re.split(r"[#/]", store)[-1],
                }
            )
        elif part_of_floor is not None:
            area = one(thing, f"{BRICK}area")
            row = {"room": name(thing), "floor": name(part_of_floor), "type": said(ROOMS, thing)}
            row["area_m2"] = "" if area is None else str(one(area, f"{BRICK}value") or "")
            row["seats"] = str(one(thing, f"{HBCO}roomCapacity") or "")
            row["also_called"] = str(one(thing, f"{REC}name") or "")
            out[ROOMS].append(row)
        else:
            serves = [
                name(o)
                for p in ("feeds", "meters")
                for o in graph.objects(thing, URIRef(BRICK + p))
            ]
            place = one(thing, f"{BRICK}hasLocation")
            out[EQUIPMENT].append(
                {
                    "equipment": name(thing),
                    "type": said(EQUIPMENT, thing),
                    "where": "" if place is None else name(place),
                    "serves": ("; " if any("," in s for s in serves) else ", ").join(
                        sorted(serves)
                    ),
                }
            )
    for rows in out.values():
        rows.sort(key=lambda r: [_in_order(v) for v in r.values()][:2])
    return out


def _in_order(name: str) -> List[Any]:
    """Room 2 comes before Room 10."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p]


def as_sheets(rows: Mapping[str, List[Dict[str, str]]]) -> Dict[str, sheets.Sheet]:
    """The lists of a file as sheets, to put with a list that is sent."""
    return {
        part: sheets.Sheet(
            part, [c.name for c in COLUMNS[part]], held, list(range(2, len(held) + 2))
        )
        for part, held in rows.items()
        if held
    }


def form(rows: Mapping[str, List[Dict[str, str]]], words: Vocabulary) -> bytes:
    """The three lists as one Excel file, with the usual types to choose from."""
    usual = {part: tuple(sorted(held.values())) for part, held in words.shown.items()}
    parts = []
    for part, columns in COLUMNS.items():
        kinds = "measures" if part == SENSORS else "type"
        listed = [
            (
                Column(c.name, c.says + f" Such as: {', '.join(usual[part])}.", c.needed)
                if c.name == kinds
                else c
            )
            for c in columns
        ]
        parts.append((part, listed, rows.get(part) or _EXAMPLES[part]))
    return sheets.as_workbook(
        parts,
        "Three lists that make the building's model. A star marks a column that has to be filled "
        "in. The example lines are to be replaced.",
    )


_EXAMPLES: Dict[str, List[Dict[str, str]]] = {
    ROOMS: [
        {"room": "101", "floor": "1", "type": "meeting room", "area_m2": "32.5", "seats": "12"},
        {"room": "Main hall", "floor": "Ground floor", "type": "lobby", "area_m2": "140"},
    ],
    EQUIPMENT: [
        {"equipment": "AHU 1", "type": "air handling unit", "where": "Main hall", "serves": "101"},
        {"equipment": "Main meter", "type": "main electricity meter", "serves": "building"},
    ],
    SENSORS: [
        {
            "sensor": "Room 101 CO2",
            "measures": "CO2",
            "where": "101",
            "unit": "ppm",
            "reading_id": "101-co2",
        },
        {
            "sensor": "Main meter energy",
            "measures": "electricity",
            "where": "Main meter",
            "unit": "kWh",
            "reading_id": "main-kwh",
        },
    ],
}
