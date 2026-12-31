"""What the building holds, read once from its graph: places, points, series, and which wins.

Plan of 24 December 2026, v3, steps S1 and S4.

WHY ONE MAP
-----------
Until now every lookup asked the graph its own question about a place. The tool loop's took the
first name match and read that entity's points. In two of the three buildings a room and the
HVAC zone that serves it carry the same name, the first match was the zone, and every sensor on
the room was invisible: CO2 and humidity found in 0 of 11 sampled rooms that all have both
(BUG-1761). Asked of one map, "this room" is the room AND the zone with its name, always, and
"which series answers" is decided in one place.

WHAT IT ANSWERS
---------------
``resolve(name)``            which place a name means: one place, several (the reader must choose),
                             or none
``points(place, quantity)``  the place's points measuring a quantity, the answering one first
``rooms_on(floor)``          the rooms of a floor
``measured_in(place)``       the quantities a place has a series for

AUTHORITY. A place can hold two series for one quantity with different readings (bldg1: 33
rooms for CO2, their averages up to 199 ppm apart over the same hours). The building's own
files say which store answers first, as a fact on the store:

    bldg:some_store ontosage:seriesAuthorityRank 1 .

Lower ranks answer first; a store with no rank comes after every ranked one. Ties go to the
room's own point before its zone's. The other series is returned beside the chosen one, so an
answer can name the sensor it used and nothing is hidden (owner's decision, 25 December 2026).

Building-agnostic: the namespace is passed in, places are recognised by Brick and REC class
names, and the queries use no inference, so the same map can be built offline from any
building's own Turtle files (``tests/test_agent_catalogue_three_buildings.py``).
"""

from __future__ import annotations

import asyncio
import difflib
import re
import time
from dataclasses import dataclass, field
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from orchestrator.services.aggregate_support import resolve_unit
from orchestrator.services.graph_snapshot import repository_fingerprint
from orchestrator.services.modality_units import _unit_local, stated_unit
from shared.utils import get_logger

from . import everyday_names, stated

logger = get_logger(__name__)

RunQuery = Callable[[str], Awaitable[Dict[str, Any]]]

FOUND, SEVERAL, NONE = "found", "several", "none"

#: Rank of a store the building's files say nothing about.
UNRANKED = 1000

#: How long a loaded map is used before a fresh one is read behind it. A graph edit through the
#: console clears it at once (``invalidate``); this bounds an edit made any other way.
MAX_AGE_S = 900.0
#: The longest a map is used while the graph's statement count says nothing was added or removed
#: (an edit that takes out as much as it puts in leaves the count as it was).
LONGEST_AGE_S = 6 * 3600.0

_BRICK = "https://brickschema.org/schema/Brick#"
_REF = "https://brickschema.org/schema/Brick/ref#"
_PREFIXES = f"""PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX brick: <{_BRICK}>
PREFIX ref: <{_REF}>
PREFIX ontosage: <http://ontosage.org/capabilities#>
PREFIX rec: <https://w3id.org/rec#>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
PREFIX qudt: <http://qudt.org/schema/qudt/>
"""

#: The ways a model may say where a point is and what is part of what. Brick has two directions
#: for each and REC its own names, and a building is modelled in one of them. Nothing outside
#: this module should have to know which (tests/test_agent_modelling_styles.py).
_POINT_AT = """{ ?p brick:hasLocation|brick:isPointOf|brick:isHostedBy|rec:isPointOf|rec:locatedIn ?loc }
  UNION { ?loc brick:hasPoint|brick:isLocationOf|brick:hosts|rec:hasPoint ?p }"""
_PART_OF = """{ ?a brick:isPartOf|rec:isPartOf ?b } UNION { ?b brick:hasPart|rec:hasPart ?a }"""
#: A meter's own statement of what it covers, and the part-of link. Read for a point that no
#: relation above places: a lift's power meter is "part of" the lift, and the main water meter
#: "serves" the building though it hangs on the ground floor. 73 of bldg1's 3,508 points were in
#: no place at all until these were read (BUG-1845).
_METER_SERVES = "?p ontosage:meterServes ?loc"
#: Brick's own statement of the same thing is made of the METER: its readings are points of the
#: meter, and the meter ``meters`` a floor, a building or a machine (BUG-2172).
_METERED_BY = """{ ?p brick:isPointOf ?m } UNION { ?m brick:hasPoint ?p }
  { ?m brick:meters ?loc } UNION { ?loc brick:isMeteredBy ?m }"""
_POINT_PART_OF = (
    """{ ?p brick:isPartOf|rec:isPartOf ?loc } UNION { ?loc brick:hasPart|rec:hasPart ?p }"""
)
#: Where a machine stands, and what it serves. "What equipment is in the plant room?" is the first.
_STANDS_IN = """{ ?e brick:hasLocation|rec:locatedIn ?loc } UNION { ?loc brick:isLocationOf ?e }"""
_FEEDS = """{ ?e brick:feeds ?loc } UNION { ?loc brick:isFedBy ?e }"""

#: What a unit's own sensors measure in its ducts, pipes and settings, which is never the room.
_INSIDE_THE_UNIT_RE = re.compile(
    r"Supply|Discharge|Return|Mixed|Exhaust|Outside|Preheat|Entering|Leaving|Coil|Duct|Water|"
    r"Refrigerant|Embedded|Setpoint|Command|Status|Alarm|Limit",
    re.IGNORECASE,
)

#: What an air handler's sensors measure in its own ducts. A model often places them on the floor
#: the unit serves, and "how warm is floor 3?" was answered with 16.95 °C, the air the unit was
#: blowing in, while the rooms stood at 24 (BUG-1851).
_IN_THE_DUCTS_RE = re.compile(
    r"Supply|Discharge|Return|Mixed|Exhaust|Outside|Preheat|Entering|Leaving|Coil|Duct",
    re.IGNORECASE,
)

#: A name of what measures and not of where: "the water meter", "gas sensor 1.1".
_AN_INSTRUMENT_RE = re.compile(
    r"\b(?:sub-?)?(?:meter|sensor|detector|counter|monitor|gauge|probe)s?\b", re.IGNORECASE
)

#: "The energy submeter", "main electricity meter": a supply's meter with no word of where. The
#: whole building is meant, whose reading is its own meter or its floors added up.
_A_SUPPLYS_METER_RE = re.compile(
    r"^\W*(?:(?:the|a|an|its|our|main|mains|whole|building(?:'s)?|incoming|total|smart|supply|energy|"
    r"electric\w*|power|water|heat|gas|utility)\s+)*(?:sub-?\s?)?meters?\W*$",
    re.IGNORECASE,
)

_ROOM_CLASS_RE = re.compile(
    r"^(Room|Space|Office|Laboratory|Restroom|Breakroom|Lounge|Kitchen|Lobby|Corridor|Hallway|"
    r"Atrium|Hall|Auditorium|Reception|Staircase|Rooftop|Library|Cafeteria|[A-Za-z_]*_Room|"
    r"[A-Za-z_]*_Kitchen|[A-Za-z_]*_Space|[A-Za-z_]*_Area)$",
    re.IGNORECASE,
)
_ZONE_CLASS_RE = re.compile(r"^(Zone|[A-Za-z_]*_Zone)$", re.IGNORECASE)
_FLOOR_CLASS_RE = re.compile(r"^(Floor|Storey|Level|Basement)$", re.IGNORECASE)
_BUILDING_CLASS_RE = re.compile(r"^(Building|SubBuilding|Site)$", re.IGNORECASE)
#: RealEstateCore writes the kinds as one word: CookingRoom, HVACZone, RoofLevel. A graph that
#: infers adds the wider class to each; one that does not is read by the ending of the name. Only
#: for REC's own classes: an amenity called PrayerRoom is a facility, and may be no room of its own.
_REC_KINDS = (
    (
        "Room",
        re.compile(r"(?:Room|Kitchenette|OfficeLandscape|BackOffice|Laboratory|OutdoorSpace)$"),
    ),
    (
        "Room",
        re.compile(r"^(?:Bathroom|Bedroom|Classroom|Toilet|Hallway|Pantry|Stairwell|Atrium)$"),
    ),
    ("Zone", re.compile(r"Zone$")),
    ("Level", re.compile(r"Level$")),
)

#: What is no place and no machine: a point of one, or a statement about one.
_A_POINT_RE = re.compile(
    r"(?:Point|Sensor|Setpoint|Command|Status|Alarm|Parameter|Meter_?Reading|Collection|"
    r"Reference|Area|Capacity|Address|Observation|Information)$",
    re.IGNORECASE,
)
#: Classes that say nothing about what a thing is.
_VAGUE = frozenset({"Class", "NamedIndividual", "Thing", "Entity", "Location", "Resource"})

_ORDINALS = {
    "ground": 0, "zeroth": 0, "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10, "basement": -1,
}  # fmt: skip
_FLOOR_NUM_RE = re.compile(
    r"\b(?:floor|level|storey|story)\s*(?:no\.?\s*|number\s*)?(-?\d{1,2})\b|"
    r"\b(\d{1,2})(?:st|nd|rd|th)\s+(?:floor|level|storey|story)\b",
    re.IGNORECASE,
)
_FLOOR_WORD_RE = re.compile(
    r"\b("
    + "|".join(_ORDINALS)
    + r")\s+(?:floor|level|storey|story)\b|^\s*(?:the\s+)?basement\s*$",
    re.IGNORECASE,
)
#: The air outside, asked for as a place. The dampers that let it in carry the word in their
#: names, so "outside" was six different places and none of them the weather (BUG-1848).
_OUTSIDE_RE = re.compile(
    r"^\s*(?:the\s+)?(?:air\s+)?(?:outside|outdoors?|out\s+there|(?:building\s+)?exterior|external)"
    r"(?:\s+(?:the\s+building|air|area|weather|conditions?))?\s*$|^\s*(?:the\s+)?weather\s*$",
    re.IGNORECASE,
)
_OUTDOOR_CLASSES = frozenset({"Outside", "Outdoor_Area", "Outdoor_Space", "OutdoorSpace"})
#: A sensor of the air outside, by its class. Not the flow that a unit takes in from there, nor a
#: wall's outer face, nor a difference that a control acts on.
_OUTSIDE_SENSOR_RE = re.compile(
    r"^(?:Outside|Outdoor|Weather)_(?!.*(?:Flow|Damper|Enable|Differential|Surface|Reset)).*Sensor$"
)
#: The same by the name a sensor was given, where its class does not say it.
_OUTSIDE_NAME_RE = re.compile(r"^\s*(?:outside|outdoors?|external|ambient)\b", re.IGNORECASE)
_NOT_ITS_AIR_RE = re.compile(
    r"\b(?:flow|damper|enable|differential|surface|reset|door|lighting|setpoint)\b", re.IGNORECASE
)
#: Classes above several quantities: two sensors of one of these may measure different things.
MANY_KINDS = _VAGUE | {"Sensor", "Point", "Air_Quality_Sensor", "Gas_Sensor"}
#: What stands outside to measure the air there, and is no machine that takes it in.
_OUTSIDE_STATION_RE = re.compile(
    r"\bweather\s+(?:station|mast|sensor)|\b(?:outside|outdoor|external|ambient)\b[\w\s-]*"
    r"\b(?:station|monitor|mast|sensors?|probe)\b",
    re.IGNORECASE,
)
_WHOLE_RE = re.compile(
    r"^\s*(?:the\s+)?(?:whole\s+|entire\s+)?(?:building|site)\s*$"
    r"|^\s*(?:everywhere|anywhere)(?:\s+in\s+the\s+building)?\s*$"
    # "Any room" was looked for as the name of one.
    r"|^\s*(?:any|all|every|each)\s+(?:one\s+)?(?:of\s+)?(?:the\s+|our\s+)?"
    r"(?:rooms?|places?|spaces?|zones?|floors?)(?:\s+(?:in|of)\s+the\s+(?:whole\s+)?building)?\s*$",
    re.IGNORECASE,
)
#: Words that say what KIND of place is meant and are not part of its name.
_KIND_WORDS = frozenset(
    "room rooms zone zones space spaces area areas hvac the number no rm".split()
)


_LINK_WORDS = frozenset("on in at of a an by near from one".split())

#: A name that says the thing is a zone: "north-east-Zone", "Main_Entrance_Zone".
_ZONE_NAME_RE = re.compile(r"(?:^|[^a-z])zone$", re.IGNORECASE)

#: "The lab" is any laboratory, and not only the two rooms with the short word in their names.
_SAME_WORD = {"lab": "laboratory", "labs": "laboratory", "laboratories": "laboratory"}


#: "RM005 CO2 (simulated) [ppm]": how a sensor was made is no part of what it is called.
_HOW_IT_WAS_MADE_RE = re.compile(r"\s*\((?:simulated|synthetic|virtual|dummy)\)", re.IGNORECASE)


def local_name(iri: str) -> str:
    """The part of an IRI after its last ``#`` or ``/``."""
    return str(iri).rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def class_words(name: str) -> str:
    """A class or property name as words: "CookingRoom" and "Cooking_Room" are cooking room."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name)).replace("_", " ").lower()


#: Spellings of one unit, so a sensor's unit can be compared with the unit a range is given in.
_SAME_UNIT = {
    "deg_c": "c", "degc": "c", "°c": "c", "percent": "%", "%rh": "%", "microgm-per-m3": "ug/m3",
    "µg/m³": "ug/m3", "μg/m³": "ug/m3", "decib": "db", "db(a)": "db", "persons": "people",
    "kilow": "kw", "kilow-hr": "kwh",
}  # fmt: skip

Band = Tuple[float, float]


def _bands_by_class(rows: Iterable[Dict[str, str]]) -> Dict[str, Tuple[int, Band, str]]:
    """Class name -> (how deep the class is, its physical range, the unit of the range)."""
    out: Dict[str, Tuple[int, Band, str]] = {}
    for r in rows:
        try:
            band = (float(r["lo"]), float(r["hi"]))
            depth = int(float(r.get("depth") or 0))
        except (KeyError, ValueError):
            continue
        name = local_name(r.get("cls", ""))
        if name and (name not in out or depth > out[name][0]):
            out[name] = (depth, band, r.get("unit", ""))
    return out


def _band_of(
    classes: Iterable[str], unit: str, label: str, bands: Dict[str, Tuple[int, Band, str]]
) -> Optional[Band]:
    """The physical range of the most specific class that declares one.

    In the sensor's own unit: 72 °F is no impossible 72 °C, and 1,500 parts per billion is not
    above a limit of 1,500 parts per million. None when the range cannot be put in that unit.
    """
    declared = [bands[c] for c in classes if c in bands]
    if not declared:
        return None
    _, band, band_unit = max(declared, key=lambda d: d[0])
    from orchestrator.services.aggregate_support import resolve_unit

    def _key(u: str) -> str:
        return _SAME_UNIT.get(u.lower(), u.lower())

    said = resolve_unit(unit, label)[0]
    if said and band_unit and _key(said) != _key(band_unit):
        from orchestrator.services.units import convert

        low, high = (convert(v, band_unit, said) for v in band)
        return (float(low.value), float(high.value)) if low.ok and high.ok else None
    return band


def _kind_measured(classes: Iterable[str]) -> str:
    """What points of these classes measure, for a quantity whose unit differs by country, or "".

    Only those: a bay counter is an Occupancy_Count_Sensor like the ones that count people.
    """
    named = sorted(c.lower() for c in classes if not re.search(r"colou?r", c, re.IGNORECASE))
    # A setpoint and a sensor, of the air or of the water: all temperatures.
    if any("temperature" in c for c in named):
        return "temperature"
    return " ".join(c for c in named if "flow" in c or "pressure" in c)


def _units_by_kind(rows: Iterable[Tuple[Iterable[str], str, str]]) -> Dict[str, str]:
    """What is measured -> the unit, where all the points of the building that state one agree."""
    seen: Dict[str, Set[str]] = {}
    for classes, unit, label in rows:
        said, kind = resolve_unit(unit, label)[0], _kind_measured(classes)
        if said and kind:
            seen.setdefault(kind, set()).add(said)
    return {kind: next(iter(units)) for kind, units in seen.items() if len(units) == 1}


def bindings(result: Dict[str, Any]) -> List[Dict[str, str]]:
    """SPARQL-JSON rows as plain dicts."""
    return [
        {k: str(v.get("value", "")) for k, v in row.items()}
        for row in ((result or {}).get("results") or {}).get("bindings") or []
    ]


def tokens(name: str) -> Tuple[str, ...]:
    """A name as comparable words, without the words that only say it is a room or a zone.

    "Room 5.01", "Zone_5.01", "Room5.01" and "5.01" are the same words; so are "RM001A" and
    "RM001A_room". A letter code glued to digits stays whole, because in most buildings that IS
    the room's name.
    """
    text = str(name or "").lower().replace("’", "'")
    text = re.sub(r"\b(room|zone|floor|level|storey|space)(?=\d)", r"\1 ", text.replace("_", " "))
    words = re.findall(r"[a-z0-9]+(?:[.'][a-z0-9]+)*", text)
    kept = tuple(_SAME_WORD.get(w, w) for w in words if w not in _KIND_WORDS)
    return kept or tuple(words)


#: "RM101", "101", "AHU01", "101a": letters, a number without its first noughts, one letter.
_CODE_RE = re.compile(r"([a-z]{0,4})(0*)([1-9]\d*|0)([a-z]?)")
#: Letters and words before a number that only say it is a room.
_ROOM_WORDS = frozenset(
    ("", "r", "rm", "room", "office", "lab", "laboratory", "class", "classroom", "studio")
)


def _says(match: "Match", name: str) -> bool:
    """Whether the name a place goes by has a word of the name that it was found for."""
    return bool(set(tokens(name)) & set(tokens(match.said)))


def codes(name: Sequence[str]) -> Set[Tuple[str, str, str, str]]:
    """The numbered codes in a name's words: (letters, noughts, number, letter after it).

    The word before a bare number is its letters, so that "AHU 1" and "AHU01" are one code.
    """
    found = set()
    for i, word in enumerate(name):
        match = _CODE_RE.fullmatch(word)
        if match:
            letters, noughts, number, after = match.groups()
            before = name[i - 1] if i and not letters else ""
            found.add((letters or (before if before.isalpha() else ""), noughts, number, after))
    return found


def is_outside(place: Any) -> bool:
    """Whether a place is the outside, in any of the words for it."""
    return bool(_OUTSIDE_RE.match(str(place or "")))


def floor_number(text: str) -> Optional[int]:
    """The floor a phrase names ("floor 3", "3rd floor", "ground floor"), or None."""
    m = _FLOOR_NUM_RE.search(text or "")
    if m:
        return int(m.group(1) or m.group(2))
    w = _FLOOR_WORD_RE.search(text or "")
    if w:
        return _ORDINALS.get((w.group(1) or "basement").lower())
    return None


def floors_named(text: str) -> Set[int]:
    """Every floor a text names."""
    said = text or ""
    found = {int(m.group(1) or m.group(2)) for m in _FLOOR_NUM_RE.finditer(said)}
    words = (
        _ORDINALS.get((m.group(1) or "basement").lower()) for m in _FLOOR_WORD_RE.finditer(said)
    )
    return found | {n for n in words if n is not None}


@dataclass
class Place:
    """One entity of the graph that a person could name: a room, a zone, a floor, equipment."""

    iri: str
    kind: str  # room | zone | floor | building | equipment
    label: str = ""
    types: Tuple[str, ...] = ()
    parents: Set[str] = field(default_factory=set)
    names: Set[Tuple[str, ...]] = field(default_factory=set)
    floor: Optional[int] = None
    #: A longer name, for one of several that are called the same (``Catalogue.tell_apart``).
    apart: str = ""

    @property
    def local(self) -> str:
        return local_name(self.iri)

    @property
    def outdoor(self) -> bool:
        """Whether it is outside the building: no part of the building's average is read there."""
        return bool(_OUTDOOR_CLASSES & set(self.types))

    @property
    def said(self) -> str:
        """What to call it in an answer: its label up to the first dash, else its id."""
        if self.apart:
            return self.apart
        head = re.split(r"\s+[—–-]\s+|\s*\(", self.label or "", maxsplit=1)[0].strip()
        name = re.sub(r"[ _](room|zone)$", "", self.local.replace("_", " "), flags=re.I)
        # "Room1071" where no label is recorded: "RM001A" is a room's own name and stays whole.
        return head or re.sub(r"^(room|zone|floor|level)(?=\d)", r"\1 ", name, flags=re.I)


@dataclass(frozen=True)
class Point:
    """One point of the graph with a stored series."""

    iri: str
    label: str
    classes: Tuple[str, ...]
    uuid: str
    store: str
    unit: str
    at: Tuple[str, ...]
    #: The lowest and highest value this quantity can physically have, when one is declared.
    band: Optional[Tuple[float, float]] = None

    @property
    def local(self) -> str:
        return local_name(self.iri)

    @property
    def text(self) -> str:
        """The words a label filter reads."""
        return f"{self.local} {self.label}"


@dataclass
class Match:
    """What a name meant. ``places`` is ONE place even when it is several graph entities."""

    status: str
    asked: str
    places: List[Place] = field(default_factory=list)
    candidates: List[Place] = field(default_factory=list)
    note: str = ""

    @property
    def main(self) -> Optional[Place]:
        return self.places[0] if self.places else None

    @property
    def said(self) -> str:
        return self.main.said if self.main else self.asked


@dataclass(frozen=True)
class Chosen:
    """One point selected for a quantity, and why it ranks where it does."""

    point: Point
    rank: int
    own: bool  # on the room itself, not on the zone or the unit that serves it

    @property
    def order(self) -> Tuple[int, int, int, str, str]:
        """Between equals the shown name decides, not the id, which a modeller may change."""
        point = self.point
        return (self.rank, 0 if self.own else 1, -len(point.classes), point.label, point.local)


def _ducts_asked(specs: Sequence[Any]) -> bool:
    """Whether what is asked for is the air in the ducts, by name."""
    return any(
        _IN_THE_DUCTS_RE.search(c) for s in specs for c in getattr(s, "classes", ("Supply",))
    )


#: The classes of water that goes round and comes back. What is drawn from a hot tap does not.
_IN_A_LOOP_RE = re.compile(
    r"Chilled_Water|Condenser_Water|(?<!Domestic_)Hot_Water_(?:Supply|Return|Flow|Discharge)"
)
_OF_ANY_WATER = {"water_flow", "water_flow_rate"}


def goes_round(point: Any) -> bool:
    """Whether a point is of water in a closed loop, which is not used up."""
    return any(_IN_A_LOOP_RE.search(c) for c in point.classes)


def _of_water(point: Any) -> bool:
    """Whether a point is of water, and no temperature or pressure of it."""
    return any(re.search(r"Water", c) for c in point.classes) and not any(
        re.search(r"Temperature|Pressure|Level|Quality|Setpoint", c) for c in point.classes
    )


def is_a_sensor(point: Any) -> bool:
    """Whether a point is of a class of sensors."""
    return any(c.endswith("Sensor") for c in point.classes)


def is_a_meter(point: Any) -> bool:
    """Whether a point is of a class of meters ("Water_Meter")."""
    return any(c.endswith("Meter") for c in point.classes)


class Catalogue:
    """The building's places and points. Build it with ``load``; ask it anything twice for free."""

    def __init__(self) -> None:
        self.places: Dict[str, Place] = {}
        self.points: Dict[str, Point] = {}
        self.by_uuid: Dict[str, Point] = {}
        self.at: Dict[str, List[Point]] = {}
        #: Points placed only by what a meter says it serves, or by being part of a thing.
        self.attached: Dict[str, List[Point]] = {}
        self.children: Dict[str, Set[str]] = {}
        self.units: Dict[str, Set[str]] = {}  # a room or zone -> the equipment in it or feeding it
        #: A place -> the equipment that stands in it, and the equipment that serves it, whether or
        #: not a reading of it is stored.
        self.standing_in: Dict[str, Set[str]] = {}
        self.served_by: Dict[str, Set[str]] = {}
        #: What the model names and nothing here reads: equipment without a stored reading.
        self.silent: Dict[str, Place] = {}
        #: The area the model states for a place, in square metres.
        self.area_m2: Dict[str, float] = {}
        self.area_said: Dict[str, str] = {}
        #: The area measured on the floor plans, for a room its model gives none; None unread.
        self.area_drawn: Optional[Dict[str, float]] = None
        self.rank: Dict[str, int] = {}
        #: The quantities the building's modality map names, to tell a point that is one of them
        #: from a point that is another as well. Set by whoever reads the catalogue.
        self.quantities: Sequence[Any] = ()
        #: The outside, where the model names no such place and only sensors of its air.
        self.outside: Optional[Place] = None
        self._named: Dict[str, FrozenSet[str]] = {}
        #: A quantity word -> the quantities it is a family of, once worked out.
        self.families: Dict[str, List[str]] = {}
        self.loaded_at = 0.0

    # ------------------------------------------------------------------ loading
    @classmethod
    async def load(cls, run: RunQuery, namespace: str) -> "Catalogue":
        """Read the map from the graph. Raises when the graph cannot be read: an empty map
        would say, of every place, that the building does not hold it."""
        started = time.monotonic()
        cat = cls()
        ns = re.sub(r'[\\"\n\r<>{}]', "", namespace or "")
        typed = bindings(
            await run(
                _PREFIXES
                + f"""SELECT ?s ?type ?label ?other WHERE {{ ?s a ?type .
  OPTIONAL {{ ?s rdfs:label ?label }} OPTIONAL {{ ?s skos:prefLabel|rec:name ?other }}
  FILTER(STRSTARTS(STR(?s), "{ns}"))
  FILTER(STRSTARTS(STR(?type), "{_BRICK}") || CONTAINS(STR(?type), "w3id.org/rec")
         || STRSTARTS(STR(?type), "http://ontosage.org/")) }}"""
            )
        )
        kinds: Dict[str, Set[str]] = {}
        labels: Dict[str, List[str]] = {}
        machines: Set[str] = set()
        for r in typed:
            its = kinds.setdefault(r["s"], set())
            its.add(local_name(r.get("type", "")))
            if r.get("type", "").startswith(_BRICK):
                machines.add(r["s"])
            elif "w3id.org/rec" in r.get("type", ""):
                its.update(k for k, rx in _REC_KINDS if rx.search(local_name(r["type"])))
            name = r.get("label") or r.get("other")
            if name and name not in labels.setdefault(r["s"], []):
                labels[r["s"]].append(name)

        point_rows = bindings(
            await run(
                _PREFIXES
                + """SELECT ?p ?u ?store ?unit WHERE { ?p ref:hasExternalReference ?r .
  ?r ref:hasTimeseriesId ?u . OPTIONAL { ?r ref:storedAt ?store }
  OPTIONAL { ?p brick:hasUnit ?in_brick } OPTIONAL { ?p qudt:hasUnit ?in_qudt }
  BIND(COALESCE(?in_brick, ?in_qudt) AS ?unit) }"""
            )
        )
        where_rows = bindings(
            await run(
                _PREFIXES
                + "SELECT DISTINCT ?p ?loc WHERE { ?p ref:hasExternalReference ?r . "
                + _POINT_AT
                + " }"
            )
        )
        attached: List[Dict[str, Set[str]]] = []
        for how in (_METER_SERVES, _POINT_PART_OF):
            found: Dict[str, Set[str]] = {}
            for r in bindings(
                await run(
                    _PREFIXES
                    + "SELECT DISTINCT ?p ?loc WHERE { ?p ref:hasExternalReference ?r . "
                    + how
                    + " }"
                )
            ):
                found.setdefault(r["p"], set()).add(r["loc"])
            attached.append(found)
        metered: Dict[str, Set[str]] = {}
        for r in bindings(
            await run(
                _PREFIXES
                + "SELECT DISTINCT ?p ?loc WHERE { ?p ref:hasExternalReference ?r . "
                + _METERED_BY
                + " }"
            )
        ):
            metered.setdefault(r["p"], set()).add(r["loc"])
        levels = {
            r["s"]: r["n"]
            for r in bindings(await run(_PREFIXES + "SELECT ?s ?n WHERE { ?s rec:levelNumber ?n }"))
        }
        cat.area_m2, cat.area_said = await stated.areas(run)
        part_rows = bindings(
            await run(_PREFIXES + "SELECT DISTINCT ?a ?b WHERE { " + _PART_OF + " }")
        )
        stand_rows, feed_rows = [
            bindings(await run(_PREFIXES + "SELECT DISTINCT ?e ?loc WHERE { " + how + " }"))
            for how in (_STANDS_IN, _FEEDS)
        ]
        rank_rows = bindings(
            await run(
                _PREFIXES + "SELECT ?store ?n WHERE { ?store ontosage:seriesAuthorityRank ?n }"
            )
        )
        bands = _bands_by_class(
            bindings(
                await run(
                    _PREFIXES
                    + """SELECT ?cls ?lo ?hi ?unit (COUNT(DISTINCT ?up) AS ?depth) WHERE {
  ?cls ontosage:measuresQuantityKind ?kind . ?kind ontosage:physicalMin ?lo ; ontosage:physicalMax ?hi .
  OPTIONAL { ?kind ontosage:physicalUnit ?unit } OPTIONAL { ?cls rdfs:subClassOf+ ?up }
} GROUP BY ?cls ?lo ?hi ?unit"""
                )
            )
        )

        located: Dict[str, Set[str]] = {}
        for r in where_rows:
            located.setdefault(r["p"], set()).add(r["loc"])
        point_iris = {r["p"] for r in point_rows}
        holders = {loc for locs in located.values() for loc in locs}
        # What a meter serves comes before the thing it is part of.
        hung = {
            p: next(found[p] for found in attached if p in found)
            for p in point_iris
            if p not in located and any(p in found for found in attached)
        }
        for p, locs in metered.items():
            # A floor's meter is on the wall of a plant room, and is the floor's all the same.
            hung[p] = hung.get(p, set()) | (locs - located.get(p, set()))
        holders |= {loc for locs in hung.values() for loc in locs}

        for iri, types in kinds.items():
            if iri in point_iris:
                continue
            kind = cls._kind_of(types, local_name(iri))
            unread = kind is None and iri not in holders
            if unread and (iri not in machines or any(_A_POINT_RE.search(t) for t in types)):
                continue
            names = labels.get(iri) or []
            place = Place(iri, kind or "equipment", names[0] if names else "", tuple(sorted(types)))
            for name in [*names, place.local]:
                head = re.split(r"\s+[—–-]\s+|\s*\(", name, maxsplit=1)[0]
                place.names.update(t for t in (tokens(name), tokens(head)) if t)
            (cat.silent if unread else cat.places)[iri] = place

        for r in part_rows:
            a, b = r["a"], r["b"]
            if a in cat.places and b in cat.places and a != b:
                cat.places[a].parents.add(b)
                cat.children.setdefault(b, set()).add(a)

        # A meter that says what it meters does not measure the room it stands in: "how much
        # electricity did the building use?" was the main meter's reading as the plant room's.
        meters_what: Dict[str, Set[str]] = {}
        for p, locs in hung.items():
            for meter in located.get(p, ()):
                meters_what.setdefault(meter, set()).update(locs)

        for rows, held in ((stand_rows, cat.standing_in), (feed_rows, cat.served_by)):
            for r in rows:
                unit_of = cat.places.get(r["e"]) or cat.silent.get(r["e"])
                if unit_of and unit_of.kind == "equipment" and r["loc"] in cat.places:
                    held.setdefault(r["loc"], set()).add(unit_of.iri)

        for r in [*stand_rows, *feed_rows]:
            if r["loc"] not in meters_what.get(r["e"], {r["loc"]}):
                continue
            unit_of, where = cat.places.get(r["e"]), cat.places.get(r["loc"])
            if unit_of and where and unit_of.kind == "equipment" and where.kind in ("room", "zone"):
                cat.units.setdefault(where.iri, set()).add(unit_of.iri)

        for r in rank_rows:
            try:
                cat.rank[local_name(r["store"])] = int(float(r["n"]))
            except (KeyError, ValueError):
                continue

        alike = _units_by_kind(
            (
                kinds.get(r["p"], set()),
                _unit_local(r.get("unit", "")),
                (labels.get(r["p"]) or [""])[0],
            )
            for r in point_rows
        )
        for r in point_rows:
            iri = r["p"]
            if iri in cat.points or not r.get("u"):
                continue
            classes = tuple(sorted(kinds.get(iri, set()) - _VAGUE))
            # Not local_name: "L/s" is no IRI, and an air flow was told as "506 s" (BUG-2160).
            label, unit = (labels.get(iri) or [""])[0], _unit_local(r.get("unit", ""))
            label = _HOW_IT_WAS_MADE_RE.sub("", label)
            if not resolve_unit(unit, label)[0]:
                # Said once for the building in its building.yaml, or by every other sensor of
                # its kind there: the shared default calls each of them °C.
                unit = stated_unit(classes) or alike.get(_kind_measured(classes), "")
            point = Point(
                iri,
                label,
                classes,
                r["u"],
                local_name(r.get("store", "")),
                unit,
                tuple(sorted(located.get(iri, ()))),
                _band_of(classes, unit, label, bands),
            )
            cat.points[iri] = point
            cat.by_uuid[point.uuid] = point
            for loc in point.at:
                cat.at.setdefault(loc, []).append(point)
            for loc in hung.get(iri, ()):
                cat.attached.setdefault(loc, []).append(point)

        whole = cat.whole()
        if whole is not None:
            # In no place at all, by any relation: it is somewhere in the building.
            lost = [p for i, p in cat.points.items() if not p.at and not hung.get(i)]
            cat.attached.setdefault(whole.iri, []).extend(lost)

        for place in cat.places.values():
            place.floor = cat._floor_of(place, levels)
        cat._find_the_outside()
        cat.tell_apart()
        cat.loaded_at = time.monotonic()
        logger.info(
            f"[agent.catalogue] {len(cat.places)} places, {len(cat.points)} points with a series, "
            f"{len(cat.rank)} ranked stores in {cat.loaded_at - started:.1f}s"
        )
        return cat

    def _of_the_air_outside(self, point: Point) -> bool:
        """Whether a sensor reads the air outside: by its class, its name, or what it is part of.

        Brick has a class for the CO2 of the outside air and none for its ozone, so a station on a
        roof is known by its name, or by its sensors' names, and not by their classes alone.
        """
        if not any(c.endswith("Sensor") for c in point.classes):
            return False
        if any(_OUTSIDE_SENSOR_RE.match(c) for c in point.classes):
            return True
        if _NOT_ITS_AIR_RE.search(point.text.replace("_", " ")):
            return False
        on = [self.places[i] for i in point.at if i in self.places]
        return bool(_OUTSIDE_NAME_RE.match(point.label)) or any(
            "Weather_Station" in p.types or _OUTSIDE_STATION_RE.search(p.label) for p in on
        )

    def _find_the_outside(self) -> None:
        """Make the outside a place where the model has only sensors of its air.

        "How cold is it outside?" was told that nothing is named so, in a building with an
        outside air temperature sensor. One in an air handler's intake is read when no other is.
        """
        found = [p for p in self.points.values() if self._of_the_air_outside(p)]
        named = [p for p in self.places.values() if p.outdoor and self.at.get(p.iri)]
        if named:
            if len(named) == 1:
                # A garden with a rain gauge, and a station on the roof with the rest.
                read = {c for p in self.at[named[0].iri] for c in p.classes} - MANY_KINDS
                self.at[named[0].iri] += [
                    p
                    for p in found
                    if named[0].iri not in p.at
                    and not self._in_a_unit(p)
                    and not read & set(p.classes)
                ]
            return
        in_units = [p for p in found if self._in_a_unit(p)]
        if found:
            self.outside = Place("urn:outside", "room", "Outside", ("Outside",))
            free = [p for p in found if p not in in_units]
            measured = {c for p in free for c in p.classes}
            self.at[self.outside.iri] = free + [
                p for p in in_units if not measured & {c for c in p.classes if "Outside" in c}
            ]

    def _in_a_unit(self, point: Point) -> bool:
        """Whether a sensor of the outside is part of a machine that takes its air in."""
        on = [self.places[i] for i in point.at if i in self.places]
        return any(
            p.kind == "equipment"
            and not ("Weather_Station" in p.types or _OUTSIDE_STATION_RE.search(p.label))
            for p in on
        )

    def tell_apart(self) -> None:
        """Give places that share a short name one that says which is meant.

        "Telecommunications Room", up to the first dash of its label, is six rooms on six floors:
        every count by room took them for one, and an answer named a room nobody could find.
        """
        alike: Dict[Tuple[str, str], List[Place]] = {}
        for place in self.places.values():
            if place.kind not in ("building", "floor"):
                alike.setdefault((place.kind, place.said.lower()), []).append(place)
        for same in alike.values():
            if len(same) < 2:
                continue
            whole = [re.sub(r"\s+[—–-]\s+", ", ", p.label or "") for p in same]
            for place, name in zip(same, whole):
                if name and whole.count(name) == 1:
                    place.apart = name
                elif place.floor is not None:
                    place.apart = f"{place.said}, Floor {place.floor}"

    @staticmethod
    def _kind_of(types: Iterable[str], name: str = "") -> Optional[str]:
        """What a thing is, from its class names, given or inferred.

        "Space" is read last: a graph that infers makes every zone a Space too, and a zone taken
        for a room is a second room with the same name. A thing typed a Space and nothing closer
        is what its own name calls it: six zones that share their sensors with the rooms in them
        were counted as rooms, and stood in a ranking beside those rooms (BUG-1857).
        """
        names = set(types) - _VAGUE
        for kind, rx, classes in (
            ("building", _BUILDING_CLASS_RE, names),
            ("floor", _FLOOR_CLASS_RE, names),
            ("room", _ROOM_CLASS_RE, names - {"Space"}),
            ("zone", _ZONE_CLASS_RE, names),
            ("room", _ROOM_CLASS_RE, names),
        ):
            if any(rx.match(t) for t in classes):
                named_a_zone = kind == "room" and names <= {"Space", "Location"}
                return "zone" if named_a_zone and _ZONE_NAME_RE.search(name) else kind
        return None

    def whole(self) -> Optional[Place]:
        """The building itself: a building before the plot it stands on, then the larger one."""
        found = [p for p in self.places.values() if p.kind == "building"]
        return min(
            found,
            key=lambda p: ("Building" not in p.types, -len(self.children.get(p.iri, ())), p.iri),
            default=None,
        )

    def _floor_of(self, place: Place, levels: Optional[Dict[str, str]] = None) -> Optional[int]:
        """The number of the floor a place is on, following part-of upwards.

        By the floor's own name first: people ask for "the first floor" by what it is called. A
        floor named for something else is numbered by the level the model gives it.
        """
        seen, queue = {place.iri}, [place]
        while queue:
            here = queue.pop(0)
            if here.kind == "floor":
                for name in (here.label, here.local.replace("_", " ")):
                    n = floor_number(re.sub(r"(?<=[A-Za-z])(?=-?\d)", " ", name))
                    if n is not None:
                        return n
                try:
                    return int(float((levels or {})[here.iri]))
                except (KeyError, ValueError):
                    return None
            for up in here.parents:
                if up not in seen and up in self.places:
                    seen.add(up)
                    queue.append(self.places[up])
        return None

    # ------------------------------------------------------------------ places
    def resolve(self, name: str) -> Match:
        """Which place a name means, by its own name or by another ordinary name of the same."""
        found = self._by_its_name(name)
        # "Car park" stood in the full name of an assembly point, whose own name says nothing of it.
        by_the_way = found.status == FOUND and bool(found.note) and not _says(found, name)
        if found.status != NONE and not by_the_way:
            return found
        for other in everyday_names.others(name):
            match = self._by_its_name(other)
            if match.status != NONE and (not by_the_way or _says(match, other)):
                called = match.said if match.status == FOUND else f"'{other}'"
                match.note = f"nothing here is called '{found.asked}': read as {called}"
                match.asked = found.asked
                return match
        return found

    def _by_its_name(self, name: str) -> Match:
        """Which place a name means. Several different places are SEVERAL, never the first."""
        asked = " ".join(str(name or "").split())
        if not asked:
            return Match(NONE, asked)
        if _WHOLE_RE.match(asked):
            return Match(FOUND, asked, [self.whole() or Place("", "building", asked)])
        if _OUTSIDE_RE.match(asked):
            # The one outdoor place with readings; a green roof is outdoors and measures nothing.
            out = [p for p in self.places.values() if p.outdoor and self.at.get(p.iri)]
            if len(out) == 1 or (not out and self.outside is not None):
                return Match(FOUND, asked, out or [self.outside])
        want = tokens(asked)
        exact = [p for p in self.places.values() if want in p.names]
        if len(exact) > 1 and all(p.kind == "building" for p in exact):
            # One building is served. A model that holds it under two identifiers was asked which.
            exact = [self.whole() or exact[0]]
        if not exact and _OUTSIDE_RE.match(asked):
            return Match(NONE, asked, note="the building model holds no reading of the outside")
        number = floor_number(asked)
        if number is not None and not [p for p in exact if p.kind != "floor"]:
            floors = [p for p in self.floors() if p.floor == number]
            # "The lab on floor 5" is a lab and not the floor. Words that name nothing there
            # ("the north side of floor 5") leave the floor itself, as before.
            rest = _FLOOR_WORD_RE.sub(" ", _FLOOR_NUM_RE.sub(" ", asked))
            also = {w for w in tokens(rest) if w not in _LINK_WORDS} if rest.strip() else set()
            there = [
                p
                for p in self.places.values()
                if also
                and p.floor == number
                and p.kind != "floor"
                and any(also <= set(n) for n in p.names)
            ]
            if there:
                return self._one_place(asked, there)
            if floors:
                return Match(FOUND, asked, floors)
            return Match(NONE, asked, note=f"the building model has no floor {number}")
        if exact:
            return self._one_place(asked, exact)
        if self.called_with_no_readings(asked):
            # "Chilled Water Pump 1" is held under that very name and has no readings. It was read
            # as "Heat Pump 1", whose alarms were then given as its own (28 December 2026).
            return Match(NONE, asked)
        if want:
            loose = [p for p in self.places.values() if any(set(want) <= set(n) for n in p.names)]
            if loose:
                match = self._one_place(asked, loose)
                alone = re.fullmatch(r"(?:zone|room|area|space)\s*(\d{1,2})", asked, re.IGNORECASE)
                if match.status == SEVERAL and alone:
                    # "Zone 5" was asked back as the fire exit, the server room or the telecoms
                    # room of floor 5: nothing is called that, and a floor has that number.
                    floors = [p for p in self.floors() if p.floor == int(alone.group(1))]
                    if floors:
                        said = f"nothing here is called '{asked}': read as floor {alone.group(1)}"
                        return Match(FOUND, asked, floors, note=said)
                if match.status == FOUND:
                    match.note = f"read '{asked}' as {match.said}"
                return match
        return self._by_its_number(asked, want)

    def _by_its_number(self, asked: str, want: Sequence[str]) -> Match:
        """A room or a machine by the number people say it by, however the model writes it.

        "Room 101" was told that nothing is named so in a building whose rooms are RM101 and
        RM027, and so was "AHU 1" where the unit is AHU01. Tried last, when no name fits.
        """
        said = codes(want)
        if len(said) != 1:
            return Match(NONE, asked)
        [(letters, noughts, number, after)] = said
        # "Chilled water pump 1" is no "Heat Pump 1": every word that says which one must fit.
        which = {
            w
            for w in want
            if w.isalpha() and len(w) > 2 and w != letters and w not in _ROOM_WORDS | _LINK_WORDS
        } - {"the", "floor", "level", "number", "unit", "no"}

        def all_said_of(place: Place) -> bool:
            its = {w for name in (*place.names, *map(tokens, place.types)) for w in name}
            return which <= {_SAME_WORD.get(w, w) for w in its}

        def alike(place: Place, its: str) -> bool:
            if letters not in _ROOM_WORDS:
                return its == letters
            # "Room 101" may be RM101 or MR101; "RM101" is not MR101.
            any_code = letters not in ("r", "rm") or its in _ROOM_WORDS
            return place.kind in ("room", "zone") and any_code

        near: Dict[str, Tuple[bool, bool]] = {}
        for place in self.places.values():
            if which and place.kind == "equipment" and not all_said_of(place):
                continue
            for its, zeros, digits, tail in {c for name in place.names for c in codes(name)}:
                if digits == number and tail in (after, after or tail) and alike(place, its):
                    fit = (tail == after, zeros == noughts)
                    near[place.iri] = max(near.get(place.iri, fit), fit)
        if not near:
            return Match(NONE, asked)
        best = max(near.values())
        match = self._one_place(asked, [self.places[i] for i, f in near.items() if f == best])
        if match.status == FOUND:
            match.note = f"read '{asked}' as {match.said}"
        return match

    def equipment_of(self, place: Place, how: Dict[str, Set[str]]) -> List[Place]:
        """The equipment that ``how`` (``standing_in`` or ``served_by``) gives a place, by name.

        What stands on a floor stands in its rooms, so for a floor its rooms are looked through too.
        """
        places = {place.iri}
        if place.kind == "floor" and how is self.standing_in:
            places |= self.children.get(place.iri, set())
        found = [self.places.get(i) or self.silent[i] for p in places for i in how.get(p, ())]
        by_name = {
            p.iri: [int(w) if w.isdigit() else w for w in re.split(r"(\d+)", p.said.lower())]
            for p in found
        }
        return sorted({p.iri: p for p in found}.values(), key=lambda p: by_name[p.iri])

    def called_with_no_readings(self, asked: str) -> List[Place]:
        """The equipment of exactly this name that no reading is stored for."""
        want = tokens(" ".join(str(asked or "").split()))
        return [p for p in self.silent.values() if want and want in p.names]

    def others_of_the_kind(self, asked: str, found: Sequence[Place]) -> List[Place]:
        """The equipment of the kind that was asked for and that has no reading stored.

        "Which rooms does the air handling unit serve?" was answered with the floor of the one
        unit that has readings; the building's other unit feeds two floors and was left out.
        Nothing is added to a machine asked for by its own name or number.
        """
        want = tokens(" ".join(str(asked or "").split()))
        if not found or not want or any(p.kind != "equipment" for p in found):
            return []
        if any(w.isdigit() for w in want) or codes(want) or any(want in p.names for p in found):
            return []
        silent = self.unread(asked)
        have = {p.iri for p in found}
        return [p for p in silent.places or silent.candidates if p.iri not in have]

    def unread(self, asked: str) -> Match:
        """``resolve`` among the equipment no reading is stored for, which the building does have.

        "Nothing in the building model is named 'rooftop unit'" was said of a building whose one
        rooftop unit feeds every room: it had no stored reading, so the map had left it out.
        """

        want = tokens(" ".join(str(asked or "").split()))

        def fits(place: Place) -> bool:
            kinds = (tokens(class_words(t)) for t in place.types)
            return any(set(want) <= set(n) for n in (*place.names, *kinds))

        exact = self.called_with_no_readings(asked)
        found = exact or [p for p in self.silent.values() if want and fits(p)]
        if not found:
            return Match(NONE, asked)
        # "Hot water pump 1" is the pump, and not the sensor that is named for it.
        asked_for_one = "sensor" in want or "monitor" in want
        no_sensors = [p for p in found if not any("Sensor" in t for t in p.types)]
        found = found if asked_for_one else no_sensors or found
        if len(found) > 1:
            return Match(SEVERAL, asked, candidates=sorted(found, key=lambda p: p.said))
        note = f"{found[0].said} is in the building model, and no reading of it is stored"
        return Match(FOUND, asked, found, note=note)

    def _one_place(self, asked: str, hits: Sequence[Place]) -> Match:
        """Fold a room and the zone(s) of the same name into one place, or say there are several."""
        zone_asked = bool(re.search(r"\bzone\b", asked, re.IGNORECASE))
        rank = {"room": 0, "zone": 1, "floor": 2, "equipment": 3, "building": 4}
        if zone_asked:
            rank["zone"], rank["room"] = 0, 1
        ordered = sorted(hits, key=lambda p: (rank.get(p.kind, 5), p.iri))
        best = [p for p in ordered if p.kind == ordered[0].kind]
        if len(best) > 1:
            return Match(SEVERAL, asked, candidates=best)
        main = best[0]
        twins = [
            p
            for p in ordered[1:]
            if {p.kind, main.kind} == {"room", "zone"} and (p.names & main.names)
        ]
        return Match(FOUND, asked, [main, *twins])

    def serving_zones(self, place: Place) -> List[Place]:
        """The zones a room is part of, or is divided into: models say it either way round."""
        return [
            self.places[i]
            for i in sorted(place.parents | self.children.get(place.iri, set()))
            if i in self.places and self.places[i].kind == "zone"
        ]

    def rooms_on(self, floor: Optional[int]) -> List[Place]:
        """Every room, or every room of one floor. The outdoors is typed a space and is none."""
        return sorted(
            (
                p
                for p in self.places.values()
                if p.kind == "room" and not p.outdoor and (floor is None or p.floor == floor)
            ),
            key=lambda p: p.iri,
        )

    # ------------------------------------------------------------------ points
    def points_of(self, match: Match) -> List[Tuple[Point, bool]]:
        """The points of a place, each with whether it is on the place itself.

        A room's points are its own, those of the zone with its name, and those of the zones it
        is part of. A floor's or the building's are its own only: "floor 3" as a set of rooms is
        a different question (``rooms_on``).
        """
        out: Dict[str, Tuple[Point, bool]] = {}
        main = match.main
        if main is None:
            return []
        for point in self.at.get(main.iri, []):
            out.setdefault(point.iri, (point, True))
        others = list(match.places[1:])
        if main.kind == "room":
            others += self.serving_zones(main)
        for place in others:
            for point in self.at.get(place.iri, []):
                out.setdefault(point.iri, (point, False))
        return list(out.values())

    def points_of_units(self, match: Match, specs: Sequence[Any] = ()) -> List[Point]:
        """The room conditions measured by the equipment in a room, or feeding it or its zone.

        The usual Brick model of an air-conditioned room: the thermostat is a point of the
        terminal unit, the unit feeds the zone and the room is part of the zone. Read only when
        the room and its zones have no point for the quantity, and never for what the unit
        measures inside itself (its supply air is not the room's air), unless that is what was
        asked for by name: what the thermostat is set to, how much air the unit sends in.
        """
        by_name = any(getattr(s, "by_name", False) for s in specs)
        main = match.main
        if main is None or main.kind not in ("room", "zone"):
            return []
        served = [*match.places, *(self.serving_zones(main) if main.kind == "room" else [])]
        units = sorted({u for p in served for u in self.units.get(p.iri, ())})
        return [
            point
            for unit in units
            for point in self.at.get(unit, [])
            if by_name or not any(_INSIDE_THE_UNIT_RE.search(c) for c in point.classes)
        ]

    def floors(self) -> List[Place]:
        """The building's floors, lowest first, one for each number.

        A car park at ground level is a level too. The one with most parts is the floor meant.
        """
        best: Dict[int, Place] = {}
        for p in sorted(self.places.values(), key=lambda p: p.iri):
            if p.kind != "floor" or p.floor is None:
                continue
            held = best.get(p.floor)
            parts = len(self.children.get(p.iri, ()))
            if held is None or parts > len(self.children.get(held.iri, ())):
                best[p.floor] = p
        return [best[n] for n in sorted(best)]

    def choose_attached(self, match: Match, specs: Sequence[Any]) -> List[Chosen]:
        """The same among the points placed only by what they serve or are part of.

        Asked for after the place's own points and, for a floor or the building, after its rooms:
        one humidity sensor filed under a floor is not that floor's humidity when 60 rooms on it
        have their own.
        """
        main = match.main
        held = self.attached.get(main.iri, []) if main else []
        ducts = main is None or main.kind not in ("building", "floor") or _ducts_asked(specs)
        return self._only_this(
            sorted(
                (
                    Chosen(p, self.rank.get(p.store, UNRANKED), True)
                    for p in held
                    if any(s.matches(p.classes, p.text) for s in specs)
                    and (ducts or not any(_IN_THE_DUCTS_RE.search(c) for c in p.classes))
                ),
                key=lambda c: c.order,
            )
        )

    def quantities_of(self, point: Point) -> FrozenSet[str]:
        """The names of the building's quantities a point is one of."""
        if point.iri not in self._named:
            names = {q.name for q in self.quantities if q.matches(point.classes, point.text)}
            if goes_round(point):
                # "Water flow" was listed as measured, of a building with a chiller's loop alone.
                names = (names - _OF_ANY_WATER) or names
            self._named[point.iri] = frozenset(names)
        return self._named[point.iri]

    def _only_this(self, chosen: List[Chosen]) -> List[Chosen]:
        """Without the points that are another quantity as well, when one is this alone.

        A PM1 sensor is a kind of particulate sensor, as a PM2.5 sensor is, and stood first by
        its label: "PM2.5 on floor 3" was the PM1 reading (BUG-1915). A chilled-water meter is a
        kind of water meter, and is not the floor's water: beside a meter of what is drawn, it is
        left out ("is the water supply upstairs okay?" was answered from the chiller's loop).
        """
        drawn = [c for c in chosen if not goes_round(c.point)]
        if drawn and len(drawn) < len(chosen) and all(_of_water(c.point) for c in drawn):
            chosen = drawn
        if len(chosen) < 2 or not self.quantities:
            return chosen
        names = [self.quantities_of(c.point) for c in chosen]
        return [c for c, its in zip(chosen, names) if not any(other < its for other in names)]

    def measuring(self, specs: Sequence[Any], kind: str = "") -> List[Place]:
        """The places with a sensor for one of ``specs`` on them, of one kind or of any."""
        out: Dict[str, Place] = {}
        for held in (self.at, self.attached):
            for iri, points in held.items():
                place = self.places.get(iri)
                if place is None or (kind and place.kind != kind) or iri in out:
                    continue
                if any(s.matches(p.classes, p.text) for p in points for s in specs):
                    out[iri] = place
        return sorted(out.values(), key=lambda p: (p.floor is None, p.floor or 0, p.said))

    def sensors(
        self, specs: Sequence[Any] = (), meters: bool = False
    ) -> List[Tuple[Point, Optional[Place]]]:
        """Every sensor once, or every one for ``specs``, with the place it is on.

        With ``meters``, the meters that keep readings of their own as well: a building whose
        water is metered on every floor was said to have 13 flow sensors "for the whole building".
        """
        out: Dict[str, Tuple[Point, Optional[Place]]] = {}
        for held in (self.at, self.attached):
            for iri, points in held.items():
                for p in points:
                    if p.iri in out:
                        continue
                    if not is_a_sensor(p) and not (meters and p.uuid and is_a_meter(p)):
                        continue
                    if not specs or any(s.matches(p.classes, p.text) for s in specs):
                        out[p.iri] = (p, self.places.get(iri))
        return list(out.values())

    def on_which(self, name: str) -> List[Place]:
        """The places that hold a sensor or a meter of this name; [] for a name of none.

        A supply's meter that stands on every floor, or under another name, is the building's:
        "I don't have any electricity consumption data" was told of a building with six.
        """
        found = self._holding(name)
        whole = self.resolve("the building").main
        if len(found) != 1 and whole is not None and _A_SUPPLYS_METER_RE.match(name):
            if all(p.kind == "floor" for p in found):
                return [whole]
        return found

    def _holding(self, name: str) -> List[Place]:
        if not _AN_INSTRUMENT_RE.search(name):
            return []

        def words(text: str) -> set:
            # "The electricity meter" is labelled "Electrical Energy Meter".
            said = re.sub(r"electric\w*", "electric", text.lower())
            return set(re.findall(r"[a-z0-9.]+", said)) - {"the", "s"}

        asked = words(name)
        found: Dict[str, Place] = {}
        for held in (self.at, self.attached):
            for iri, points in held.items():
                for p in points:
                    if iri in self.places and asked <= words(p.text):
                        found[iri] = self.places[iri]
        return sorted(found.values(), key=lambda p: p.said)

    def choose(self, match: Match, specs: Sequence[Any]) -> List[Chosen]:
        """The place's points that measure one of ``specs`` (``sensor_binder.QuantitySpec``),
        the one that answers first."""

        # Asked for by name, the supply air is what is wanted; and a unit's own sensors are its own.
        main = match.main
        of_a_unit = main is None or main.kind == "equipment" or main.outdoor
        ducts_asked = of_a_unit or _ducts_asked(specs)

        def picked(points: Iterable[Tuple[Point, bool]]) -> List[Chosen]:
            return self._only_this(
                sorted(
                    (
                        Chosen(point, self.rank.get(point.store, UNRANKED), own)
                        for point, own in points
                        if any(s.matches(point.classes, point.text) for s in specs)
                        and (
                            ducts_asked
                            or not any(_IN_THE_DUCTS_RE.search(c) for c in point.classes)
                        )
                    ),
                    key=lambda c: c.order,
                )
            )

        return picked(self.points_of(match)) or picked(
            (point, False) for point in self.points_of_units(match, specs)
        )

    def measured_in(self, match: Match, catalogue_specs: Sequence[Any]) -> List[str]:
        """The names of the quantities a place holds a series for."""
        points = [p for p, _ in self.points_of(match)] + self.points_of_units(match)
        points += self.attached.get(match.main.iri, []) if match.main else []
        return [
            s.name for s in catalogue_specs if any(s.matches(p.classes, p.text) for p in points)
        ]


class Kept:
    """Something read from the graph and kept for a while, refreshed behind the reader's back.

    Reading a building takes several seconds. Only the first question after a start waits for
    it: once a copy is held, a stale one is used while a fresh one is read, so nobody pays for
    the refresh. A copy dropped because the graph was edited (``forget``) is never served again.

    A stale copy is read again only when the graph holds a different number of statements. The
    refresh took 80 to 108 seconds of the graph's time every quarter of an hour while questions
    were being answered, and brought back the same rows each time (BUG-1824); the count takes
    five milliseconds.
    """

    def __init__(
        self,
        name: str,
        usable: Callable[[Any], bool],
        count: Callable[[], Awaitable[Optional[int]]] = repository_fingerprint,
    ) -> None:
        self._name, self._usable, self._count = name, usable, count
        self._held: Dict[str, Any] = {}
        #: The graph's statement count when the held copy was read, and when that was last asked.
        #: The first read does not ask, so the first refresh always reads: nobody waits for that.
        self._statements: Optional[int] = None
        self._checked_at = 0.0
        self._busy: Dict[str, "asyncio.Task[Any]"] = {}
        self._first: Dict[Tuple[str, int], "asyncio.Task[Any]"] = {}
        self._edition = 0

    async def _read(
        self, key: str, load: Callable[[], Awaitable[Any]], statements: Optional[int] = None
    ) -> Any:
        edition = self._edition
        loaded = await load()
        if self._usable(loaded) and edition == self._edition:
            self._held = {key: loaded}
            self._statements, self._checked_at = statements, loaded.loaded_at
        return loaded

    async def _refresh(self, key: str, held: Any, load: Callable[[], Awaitable[Any]]) -> None:
        statements = await self._count()  # before the read: a change during it is seen next time
        unchanged = statements is not None and statements == self._statements
        if unchanged and time.monotonic() - held.loaded_at < LONGEST_AGE_S:
            self._checked_at = time.monotonic()
            return
        await self._read(key, load, statements)

    async def get(self, key: str, load: Callable[[], Awaitable[Any]]) -> Any:
        """The kept copy, or a fresh one when none is held."""
        held = self._held.get(key)
        if held is None:
            # The start and the first question each read the building, at the same time: 30 s for
            # what one of them reads in ten (BUG-2380). Shielded, for a turn that is given up
            # must not take the reading from those who wait for it too.
            which = (key, self._edition)
            reading = self._first.get(which)
            if reading is None or reading.done():
                reading = asyncio.ensure_future(self._read(key, load))
                reading.add_done_callback(lambda t: t.cancelled() or t.exception())
                self._first = {which: reading}
            return await asyncio.shield(reading)
        if time.monotonic() - self._checked_at >= MAX_AGE_S:
            running = self._busy.get(key)
            if running is None or running.done():
                task = asyncio.ensure_future(self._refresh(key, held, load))
                task.add_done_callback(self._settled)
                self._busy[key] = task
        return held

    def _settled(self, task: "asyncio.Task[Any]") -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.warning(
                f"[agent.{self._name}] refresh failed, keeping the last copy: "
                f"{task.exception()}"
            )

    def held(self, key: str) -> Any:
        """The copy already in memory, or None. Never reads."""
        return self._held.get(key)

    def forget(self) -> None:
        """Drop the copy, after the graph was changed."""
        self._held.clear()
        self._edition += 1


_KEPT = Kept("catalogue", lambda c: bool(c.places))


async def current(run: RunQuery, namespace: str) -> Catalogue:
    """The active building's map."""
    return await _KEPT.get(namespace, lambda: Catalogue.load(run, namespace))


def numbered(namespace: str) -> Set[str]:
    """The numbers in the names of the places already read ("3.08"), or none before a map is."""
    book = _KEPT.held(namespace)
    if book is None:
        return set()
    return {n for p in book.places.values() for n in re.findall(r"\d{1,2}\.\d{1,2}", p.local)}


def is_a_place(namespace: str, token: str) -> bool:
    """Whether a place on the map is called exactly this ("RM149", "149"); False before it is read."""
    book = _KEPT.held(namespace)
    asked = str(token or "").strip().lower()
    if book is None or not asked:
        return False
    for place in book.places.values():
        said = place.said.lower()
        code = said.rsplit(" ", 1)[-1]
        # "Room 149" is RM149; the air handler AHU-149 is not "149".
        bare = re.sub(r"^[a-z]+[-_]?(?=\d)", "", code) if place.kind == "room" else code
        if asked in (place.local.lower(), said, code, bare):
            return True
    return False


def rooms_like(namespace: str, token: str, most: int = 5) -> Tuple[List[str], bool]:
    """The rooms whose numbers are nearest to one nobody has here, and whether any is near.

    With none near, a few rooms from different floors show how rooms are named here. Nothing
    before a map is read.
    """
    book = _KEPT.held(namespace)
    rooms = [p for p in book.places.values() if p.kind == "room"] if book else []
    numbered_as: Dict[str, str] = {}
    for place in sorted(rooms, key=lambda p: (p.floor is None, p.floor or 0, p.said)):
        number = re.search(r"\d[\d.]*[a-z]?$", place.said.lower())
        if number:
            numbered_as.setdefault(number.group(0), place.said)
    asked = re.search(r"\d[\d.]*[a-z]?$", str(token or "").lower())
    if not numbered_as or not asked:
        return [], False
    near = difflib.get_close_matches(asked.group(0), list(numbered_as), n=most, cutoff=0.7)
    if near:
        return [numbered_as[n] for n in near], True
    names = list(numbered_as.values())
    return names[:: max(1, len(names) // 3)][:3], False


def invalidate() -> None:
    """Forget the map, after the graph was changed."""
    _KEPT.forget()
