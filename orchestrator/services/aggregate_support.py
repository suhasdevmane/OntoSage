# -*- coding: utf-8 -*-
"""Small, pure helpers the aggregate lane leans on (row 2D-10, wave 2).

Kept apart from `aggregate_lane` so each can be tested without a store: which unit a sensor really
reports, whether a set of sensors is a headcount, and which floors an answer left out.

WHY THE UNIT NEEDS ITS OWN RULE
-------------------------------
The pipeline builds a sensor's unit from the class the SPARQL row carried, and a floor-scoped row
carries no class, only the sensor's IRI. So a sensor called "Floor3 water_flow_rate [L/s]" arrived
with NO unit, and, when the class was known, with the unit of the class's modality entry: "L", a
volume, for a series that is a flow RATE. A lane that trusts the metadata then either never
recognises the series as a flow (the wave-1 live run: the question fell through to the analytics
lane, which multiplied a mean by 86,400 seconds and said nothing about it) or converts it as though
it were litres. The sensor's own label is the more specific statement, so a unit written in square
brackets at the end of the label, when it is one the unit contract knows, outranks a class-level
guess of a different kind. Two DIFFERENT units of the SAME kind (L/min against L/s) are a genuine
conflict and are reported, not resolved: nothing here can tell which is right.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

_BRACKET_UNIT = re.compile(r"\[([^\[\]]{1,16})\]\s*$")
_ROUND_UNIT = re.compile(r"\(([^()]{1,16})\)\s*$")
_STATUS_WORDS = re.compile(
    r"(?<![a-z])(?:status|state|flag|detected|presence)(?![a-z])", re.IGNORECASE
)


def unit_from_label(label: str) -> str:
    """The unit a label declares in trailing square brackets, only if the unit contract knows it."""
    from orchestrator.services.units import _KIND, normalise

    m = _BRACKET_UNIT.search(label or "")
    if not m:
        return ""
    unit = normalise(m.group(1).strip())
    return unit if unit in _KIND else ""


def unit_in_round_brackets(label: str, usual: str = "") -> str:
    """The unit a label ends with in round brackets, as in "Lift 1 power (kW)", or "".

    Weaker than square brackets, which nothing else is written in: "Meeting room 2 (A)" is no
    current. A single letter is therefore a unit only where it is of the same kind as ``usual``,
    the unit the sensor would otherwise be taken to read in.
    """
    from orchestrator.services.units import _KIND, normalise, quantity_kind

    m = _ROUND_UNIT.search(label or "")
    said = m.group(1).strip() if m else ""
    unit = normalise(said)
    if unit not in _KIND:
        return ""
    if len(said) == 1 and said.isalpha():
        return unit if usual and quantity_kind(usual) == _KIND[unit] else ""
    return unit


def resolve_unit(meta_unit: str, label: str) -> Tuple[str, str]:
    """(unit to use, the label's unit when it CONFLICTS with the recorded one, else "").

    A label unit of a different kind than the recorded unit wins (the recorded one is a class-level
    guess); the same kind with a different symbol is a conflict and the recorded unit is kept.
    """
    from orchestrator.services.units import _KIND, normalise

    recorded = normalise(meta_unit)
    declared = unit_from_label(label)
    if declared and recorded and declared != recorded:
        if _KIND.get(declared) == _KIND.get(recorded):
            return recorded, declared
        return declared, ""
    return declared or recorded or unit_in_round_brackets(label), ""


#: The Brick class (local name, lowercased) that declares a point a STATUS flag, never a count,
#: however its label reads -- `occupancy_status` in `config/saturation_modalities.yaml`. A status
#: point reports presence, not how many people; counting it inflates a headcount (BUG-954's shape).
_STATUS_CLASS = "occupancy_status"

#: The Brick class that unambiguously counts people -- `Occupancy_Count_Sensor` in the same file.
#: `Occupancy_Sensor` and `Motion_Sensor` are NOT here: both populations share those classes with
#: status/motion points (CAVEAT-207), so a label is still the only signal for them.
_COUNT_CLASS = "occupancy_count_sensor"


def _class_local(brick_class: str) -> str:
    """The local name of a Brick class however it was written: prefixed, IRI or bare."""
    s = (brick_class or "").strip()
    for sep in ("#", "/", ":"):
        s = s.rsplit(sep, 1)[-1]
    return s.lower()


def counts_people(label: str, kind: str = "", brick_class: str = "") -> bool:
    """Does THIS series count people, rather than report whether a space is occupied?

    A 0/1 occupancy status and a percentage of capacity both answer "is anyone there" and neither
    is a headcount; summing them gives a number that looks like one. Judged per series, because
    the store holds both: 256 counting series and 243 status series share one table, and a
    question about people binds a mixture of the two.

    THE GRAPH'S OWN CLASS DECIDES WHEN IT IS DECISIVE (owner rule, 2026-10-07). A sensor's label
    is read only when its Brick class is absent or is one BOTH populations carry
    (`Occupancy_Sensor`, `Motion_Sensor`) -- the genuine ambiguity CAVEAT-207 already names.
    `Occupancy_Status` is never a headcount, however its label reads; `Occupancy_Count_Sensor`
    always is, unless the unit itself says it is a ratio.
    """
    cls = _class_local(brick_class)
    if cls == _STATUS_CLASS:
        return False
    if cls == _COUNT_CLASS:
        return kind != "ratio"
    return not _STATUS_WORDS.search(str(label or "")) and kind != "ratio"


def is_headcount(
    measurand: Optional[str],
    labels: Iterable[str],
    kinds: Iterable[str],
    classes: Iterable[str] = (),
) -> bool:
    """True when the bound sensors include series that count people.

    ANY, NOT ALL (the defect this wording fixes). This asked whether NO label anywhere carried a
    status word, so a single status series among two hundred counters made the whole question
    "not a headcount": the live per-floor question fell through to a lane that summed room
    readings and reported 114 people on one floor while the floor counter read 29. The caller
    narrows the set to the counting series with `counts_people`; here the question is only
    whether any exist.

    `classes` is each series' Brick class, read in the same order as `labels` (owner rule); it may
    be shorter than `labels` or omitted, in which case every series falls back to its label alone.
    """
    if measurand != "occupancy":
        return False
    seen = {k for k in kinds if k}
    if seen and seen <= {"ratio"}:
        return False  # every series is a percentage of capacity: not people
    label_list = list(labels)
    class_list = list(classes)
    class_list += [""] * (len(label_list) - len(class_list))
    return any(counts_people(label, brick_class=cls) for label, cls in zip(label_list, class_list))


#: A period a question names. "Which floor has the most people?" names none, and for a headcount
#: that means now — a floor's headcount over an unstated period is not a quantity anyone means.
_NAMES_PERIOD = re.compile(
    r"\b(?:this|last|past|previous|next)\s+\w+|\byesterday\b|\btoday\b|\bover the\b|\bsince\b|"
    r"\bbetween\b|\btrend\b|\bhistor\w*\b|\bevery (?:day|week|hour)\b|\bweekend\b|\bovernight\b",
    re.IGNORECASE,
)


def names_a_period(question: str) -> bool:
    """Does the question name a period other than the present moment?"""
    return bool(_NAMES_PERIOD.search(question or ""))


#: A SPECIFIC place the question names. The noun must follow a spatial preposition, so "which
#: zones show elevated CO2" (a grouping) is not read as naming one, while "in the atrium" is.
_NAMED_PLACE = re.compile(
    r"\b(?:floor|level|storey)\s*\d+\b" r"|\b(?:room|zone|space)\s*\d+(?:\.\d+)?\b"
    # A room named by its KIND and id (BUG-1565): "is lab 4.20 stuffy right now?" read as a
    # building question, so the lane summarised the building over one lab's sensor and the
    # relevance gate rightly deleted the answer. 1 of 4,060 bank questions moves.
    r"|\b(?:lab|laboratory|office|classroom|studio|suite|rm)\s*\d+(?:\.\d+)?\b"
    # PLURAL NOUNS AND BARE ROOM IDS (2026-11-07, BUG-1678's shape). "Compare the temperature in
    # rooms 2.01 and 3.01 this morning" named no place to this pattern, so the lane summarised
    # the two rooms as "Across the building" with a per-floor table. A bare dotted id needs two
    # or three digits after the dot, so "PM2.5" and "1.5 degrees" stay out. Measured over the
    # 4,060 bank: 8 newly match, every one a room ("the fault in 4.09", "around 2.15").
    r"|\b(?:rooms|zones|spaces|labs|laboratories|offices)\s+\d{1,2}\.\d{2,3}\b"
    r"|(?<![\d.])\d{1,2}\.\d{2,3}(?![\d.])"
    r"|\b(?:in|at|on|inside|within|near|outside)\s+(?:the\s+|my\s+|a\s+)?"
    r"(?:atrium|lobby|foyer|reception|corridor|kitchen|toilet|washroom|canteen|cafe|"
    r"library|auditorium|theatre|gym|plant\s*room|server\s*room|lift|stairwell|"
    r"room|zone|floor|level|storey|lab|laboratory|office|studio|workshop)\b"
    # A specific place named with a bare article and no preposition ("when is the atrium busiest").
    # Only nouns that are unmistakably ONE place: "the room" is not here, because it is as likely
    # to mean "each room" as one.
    r"|\b(?:the|my|our)\s+(?:atrium|lobby|foyer|reception|canteen|cafe|library|auditorium|"
    r"theatre|gym|plant\s*room|server\s*room|stairwell)\b"
    # A DEICTIC place: "this room's usual pre-class levels", "the same across the space". The
    # speaker means one particular space the question cannot name, and a building-wide summary
    # answers another. "the room" alone is left out (it can mean "each room"); "this", "that",
    # "my", "our" cannot.
    r"|\b(?:this|that)\s+(?:room|space|zone|area|office|classroom|class|"
    r"lab|laboratory|studio|desk)(?:'s|’s)?\b"
    r"|\bthe\s+space\b|\bacross\s+the\s+(?:room|space)\b",
    re.IGNORECASE,
)

#: A request for the readings THEMSELVES, sensor by sensor. This is the one shape the breadth
#: refusal is still right for: no summary answers "show me every sensor's readings".
_PER_SENSOR = re.compile(
    r"\b(?:every|each|all)\s+(?:the\s+)?(?:sensor|reading|value|measurement|point|series|device)s?\b"
    r"|\b(?:sensor|reading|value|measurement)s?\s+(?:for|from)\s+(?:every|each|all)\b"
    r"|\blist\s+(?:all|every|the)\b|\bper[- ]sensor\b|\bsensor[- ]by[- ]sensor\b"
    r"|\braw\s+(?:data|readings|values)\b|\bdump\b|\bexport\s+(?:all|every)\b",
    re.IGNORECASE,
)

#: A question about what the building PROVIDES, or about how a technique works in general.
#: Neither is answered by this building's readings, and both were answered with a breadth refusal
#: in the fresh read. They belong to the capability, register and knowledge lanes, so this lane
#: must decline to claim them rather than answer them badly.
#:
#: Deliberately narrow. "How does the building prevent overheating in sun-exposed areas?" is NOT
#: in it: it asks about this building, and what its temperatures actually do is a real part of the
#: answer. The generic-method pattern therefore requires an indefinite subject ("a system", "a
#: sensor", "an algorithm"), never "the building".
_NOT_READINGS = re.compile(
    r"\bhow\s+(?:can|do|does|would|should)\s+(?:a|an|any|one)\s+"
    r"(?:system|sensor|device|algorithm|model|meter|detector|computer|program)\b"
    r"|\bhow\s+(?:do|does)\s+(?:sensors|systems|algorithms|detectors)\s+work\b"
    r"|\bwhat\s+(?:official\s+)?(?:support|help|assistance|provision|facilities|amenities)\b"
    r"|\b(?:is|are)\s+(?:there\s+)?(?:any\s+)?\w*\s*(?:available|provided|offered)\b"
    r"|\b(?:medication|medicine|first[- ]aid|well-?being|wellbeing|prayer|nursing|"
    r"breastfeeding|quiet\s+room)\b"
    r"|\b(?:policy|policies|procedure|guidance|regulation|entitled|allowed|permitted)\b"
    # Where can I WAIT / WORK / RELAX: a question about which spaces exist and suit, which the
    # workspace register answers. Live readings may inform it; they are not the answer.
    r"|\bwhere\s+(?:can|could|should|do|would)\s+(?:i|we|you)\s+(?:go\s+to\s+)?"
    r"(?:wait|work|study|sit|relax|rest|meet|eat|park|charge|pray|nap|hang\s+out|find)\b"
    r"|\b(?:appointment|nearby|near\s+me|close\s+to\s+me)\b"
    # CAPACITY is a property of a space, not a reading: how many people it can HOLD.
    r"|\bhow\s+many\s+(?:people|persons|students|occupants|visitors|staff)\s+"
    r"(?:can|could|does|do|will|would)\b[^?]*\b(?:hold|fit|accommodate|seat|contain|take)\b"
    r"|\b(?:capacity|maximum\s+occupancy|max\s+occupancy|fire\s+(?:limit|capacity)|seating)\b"
    # HOW ONE QUANTITY AFFECTS ANOTHER, or what would happen IF: causal and hypothetical questions
    # ("can temperature or humidity affect the CO2 sensor?", "what happens if temperature
    # spikes?"). They are answered from knowledge of the physics, not from a building-wide table.
    r"|\b(?:can|could|does|do|will|would)\s+\w+(?:\s+or\s+\w+)?\s+(?:affect|influence|impact|"
    r"cause|change)\b"
    r"|\bwhat\s+(?:happens|would\s+happen|will\s+happen)\s+if\b"
    r"|\bhow\s+(?:can|could|would|does|do)\s+(?:\w+\s+){0,2}(?:sensors?|systems?|monitoring|"
    r"meters?)\s+(?:lead|help|improve|reduce|save|contribute|support)\b"
    # A REQUIREMENT or a design target ("what lux level is maintained for reading tasks"), which
    # the standards and documents answer; and a FORECAST, which nothing here predicts.
    r"|\b(?:maintained|required|recommended|specified|targeted)\s+(?:for|by|in)\b"
    r"|\b(?:tomorrow|forecast|predict\w*)\b|\bnext\s+(?:hour|day|week|month)\b"
    r"|\bwill\s+(?:have|be|reach|exceed)\s+the\s+(?:highest|lowest|most|least)\b"
    # An ANALYTICAL or register question about zones over a period, not a look at the readings.
    r"|\b(?:incident|defensible|setback|warm-?up|cool-?down|stabili[sz]\w*|recover\w*|"
    r"clock\s+drift)\b"
    r"|\bbalance\s+of\b|\bbest\s+supported\s+balance\b",
    re.IGNORECASE,
)

#: WHEN does a quantity do something: a time-of-day question, answered by the hourly profile. It
#: is neither a forecast (nothing here predicts) nor a "how is it now" summary.
_TIME_PATTERN = re.compile(
    r"\bbest\s+(?:remaining\s+)?(?:time|hour|period)\b|\bremaining\s+time\b"
    r"|\b(?:quietest|busiest|calmest|warmest|coolest)\s+(?:time|hour|period)\b"
    r"|\bwhen\b[^?]*\b(?:busiest|quietest|busy|crowded|emptiest|worsen|worse|peak|peaks|highest|"
    r"lowest|hottest|coldest|stuffiest|"
    r"noisiest|likely|get|gets|become|becomes|rise|rises|climb|climbs|drop|drops|start|starts|"
    r"begin|exceed|exceeds)\b"
    r"|\bwhat\s+time\b|\btime\s+of\s+day\b|\bwhich\s+hours?\b|\bat\s+what\s+(?:time|hour)s?\b"
    r"|\bduring\s+the\s+day\b|\bthroughout\s+the\s+day\b",
    re.IGNORECASE,
)


#: "MY office", "OUR class": the speaker's own space. It is not a place the lane can resolve, so it
#: cannot be answered locally, but it is not a reason to refuse either: the building's figures are
#: the nearest honest answer, provided the reply says they are the building's and not the office's.
_POSSESSIVE_PLACE = re.compile(
    r"\b(?:my|our)\s+(?:shared\s+)?(?:room|space|zone|area|office|classroom|class|lab|"
    r"laboratory|studio|desk|team|department)\b",
    re.IGNORECASE,
)

WHOLE_BUILDING_NOTE = (
    "These figures are for the whole building; I can't tell which of its spaces is yours, so name "
    "a room if you want its own readings."
)


def names_a_possessive_place(question: str) -> bool:
    """Does the question speak of the reader's own space ("my shared office")?"""
    return bool(_POSSESSIVE_PLACE.search(question or ""))


def names_a_place(question: str) -> bool:
    """Does the question name a SPECIFIC place, so a building-wide summary would answer another?"""
    return bool(_NAMED_PLACE.search(question or ""))


_FLOOR_NUMBER_RE = re.compile(r"\b(?:floor|level|storey)\s*(\d+)\b", re.IGNORECASE)


def names_only_floors(question: str) -> Optional[Set[str]]:
    """The floor numbers a question names, when FLOORS are the only places it names, else None.

    "How much water did floor 2 use this week?" names one floor and nothing narrower, so a figure
    over sensors that are all on floor 2 answers it (BUG-1571). A question that also names a room,
    or names no floor at all, gets None and keeps the place veto.
    """
    q = question or ""
    floors = set(_FLOOR_NUMBER_RE.findall(q))
    if not floors:
        return None
    if _NAMED_PLACE.search(_FLOOR_NUMBER_RE.sub(" ", q)):
        return None
    return floors


#: A question whose HEAD is "which <place or route>" ("which exit", "which student-accessible study
#: area", "which room"), or which asks about routes, exits and bookings. The quantity in such a
#: question is a CONSTRAINT ("after dark", "without worse CO2"), and a building-wide summary of it
#: answers a different question. "Which FLOOR" is deliberately absent: a floor ranking is what the
#: lane exists to answer.
_WHICH_PLACE = re.compile(
    r"\bwhich\s+(?:[\w'-]+\s+){0,3}?(?:exit|route|path|entrance|door|stairs|stairwell|"
    r"lift|study\s+area|area|room|space|desk|seat|spot|location|zone|"
    r"office|classroom|lab|building|place)\b"
    r"|\b(?:onward|evacuation|escape)\s+route\b|\b(?:book|booking|reserve|reservation)\w*\b",
    re.IGNORECASE,
)


def asks_which_place(question: str) -> bool:
    """Does the question ask WHICH place or route to use (the quantity is only a constraint)?"""
    return bool(_WHICH_PLACE.search(question or ""))


def asks_for_time_pattern(question: str) -> bool:
    """Does the question ask WHEN a quantity does something (a daily-pattern question)?"""
    return bool(_TIME_PATTERN.search(question or ""))


def asks_for_per_sensor_detail(question: str) -> bool:
    """Is this a request for the readings sensor by sensor, which no summary can stand in for?"""
    return bool(_PER_SENSOR.search(question or ""))


def is_readings_question(question: str) -> bool:
    """Would this building's own readings be part of an honest answer?

    False for a question about what the building PROVIDES (a well-being break, a visitor space)
    and for a question about how a technique works in general (telling background hum from a noise
    event). Both were answered with "that covers all N sensors at once" in the fresh read, and
    both belong to another lane: this one declines so they can reach it.
    """
    return not _NOT_READINGS.search(question or "")


def build_floors_query() -> str:
    """SPARQL: every floor the building declares, as its number where it has one."""
    return (
        "PREFIX brick: <https://brickschema.org/schema/Brick#>\n"
        "SELECT DISTINCT ?floorNum WHERE {\n"
        "  ?f a brick:Floor .\n"
        '  BIND(REPLACE(STR(?f), "^.*[Ff]loor", "") AS ?floorNum)\n'
        "} ORDER BY ?floorNum"
    )


def parse_floors(result: Dict[str, Any]) -> List[str]:
    """The NUMBERED floors from a floors query. A rooftop or a car-park level has no number and
    is not a floor whose absence from a ranking needs explaining."""
    out: List[str] = []
    for b in ((result or {}).get("results") or {}).get("bindings") or []:
        value = str((b.get("floorNum") or {}).get("value") or "")
        if re.fullmatch(r"-?\d+", value) and value not in out:
            out.append(value)
    return sorted(out, key=lambda v: (int(v), v))


def build_floors_with_class_query(classes: Sequence[str]) -> str:
    """SPARQL: the floors (by number) that hold at least one point of any of ``classes``.

    The point's floor is the fact the building STATES -- point -> space -> floor -- the same
    path `scripts/floor_modality_matrix.py` reads. Class names are matched by local name, so
    `CO2_Level_Sensor` finds the class whatever prefix the building's TTL gives it.
    """
    safe = [c for c in classes if re.fullmatch(r"[A-Za-z0-9_.\-]{1,80}", str(c or ""))]
    values = " ".join(f'"{c}"' for c in safe) or '""'
    return (
        "PREFIX brick: <https://brickschema.org/schema/Brick#>\n"
        "PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>\n"
        "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
        "SELECT DISTINCT ?floorNum WHERE {\n"
        f"  VALUES ?local {{ {values} }}\n"
        "  ?p rdf:type/rdfs:subClassOf* ?cls .\n"
        '  FILTER(STRENDS(STR(?cls), CONCAT("#", ?local)) || '
        'STRENDS(STR(?cls), CONCAT("/", ?local)))\n'
        "  ?p brick:hasLocation|brick:isPointOf|brick:isPartOf ?space .\n"
        "  ?space brick:isPartOf* ?f .\n"
        "  ?f a brick:Floor .\n"
        '  BIND(REPLACE(STR(?f), "^.*[Ff]loor", "") AS ?floorNum)\n'
        "} ORDER BY ?floorNum"
    )


def _join_floors(floors: Sequence[str]) -> str:
    names = [f"Floor {f}" for f in floors]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"


def missing_floors_note(
    all_floors: Sequence[str],
    present: Iterable[str],
    noun: str,
    floors_with_sensor: Optional[Sequence[str]] = None,
) -> str:
    """One sentence per kind of gap, or "" when every floor has a figure.

    MEASURED 2026-10-02: "Are the CO2 levels normal?" was answered over 8 CO2 sensors fetched
    through a 40-candidate template, and the lane wrote "the other 5 floors have no sensor of
    this kind" -- while the graph holds 280 CO2 points across the floors. A floor's ABSENCE of a
    sensor is a fact only the graph can state, so it is said only for floors
    ``floors_with_sensor`` does not list; a floor that has sensors the fetch did not include is
    said to have been NOT READ. With no graph answer at all (None), nothing is claimed about
    sensors, only about figures.
    """
    have = set(present)
    missing = [f for f in all_floors if f not in have]
    if not missing:
        return ""
    if floors_with_sensor is None:
        return f"No figure for {_join_floors(missing)} from this read."
    with_sensor = set(floors_with_sensor)
    none_there = [f for f in missing if f not in with_sensor]
    not_read = [f for f in missing if f in with_sensor]
    parts: List[str] = []
    if none_there:
        parts.append(f"The building records no {noun} sensor on {_join_floors(none_there)}.")
    if not_read:
        parts.append(
            f"{_join_floors(not_read)} also record{'s' if len(not_read) == 1 else ''} {noun}, "
            "but those sensors were not in this read."
        )
    return " ".join(parts)


# ─────────────────────────────────────────────────────────────────────────────
# Is anyone there: a COUNT OF PLACES, not a statistic over readings (BUG-954)
# ─────────────────────────────────────────────────────────────────────────────

#: The frame that asks for a SET of spaces: "which rooms…", "how many zones…". A question about
#: ONE named space ("is room 1.25 occupied?") is a lookup and is deliberately not matched — this
#: shape exists to produce a count over a stated denominator, and one room has no denominator.
_ASK_SPACES = re.compile(
    r"\b(?:which|what|how\s+many|list|name|show\s+me|tell\s+me)\b(?:\W+\w+){0,4}?\W+"
    r"(?:rooms?|spaces?|zones?|areas?|offices?|labs?|laboratories)\b",
    re.IGNORECASE,
)

#: NOBODY IS THERE. "unoccupied" is matched here and not by `_OCCUPIED`, which is why this is
#: tested first and why `_OCCUPIED` carries a negative lookbehind as well.
#: "free" and "available" are deliberately absent: "which rooms are free at 2pm" is a booking
#: question about a calendar, not a question about what the occupancy sensors read.
_EMPTY_STATE = re.compile(
    r"\b(?:empty|unoccupied|vacant|unused|nobody\s+in|no\s?[- ]one\s+in)\b", re.IGNORECASE
)

#: SOMEONE IS THERE.
_OCCUPIED_STATE = re.compile(
    r"(?<!un)\boccupied\b|\bin\s+use\b|\bbeing\s+used\b"
    r"|\b(?:has|have|with)\s+(?:anyone|someone|people|occupants)\s+in\b",
    re.IGNORECASE,
)


def presence_question(question: str) -> Optional[str]:
    """ "occupied", "empty", or None: is this a question about WHICH SPACES have anyone in them?

    A presence question asks for a COUNT OF PLACES over a stated denominator, which is a different
    shape from every statistic this lane computes — it has no maximum, no mean and no ranking, and
    `parse_intent` therefore returns None for it. That decline is what left BUG-954's count to the
    narrator, which named the five rooms it could list beside its own statistics saying 103.

    Returns None for a question that names another quantity: "which zones show sustained elevated
    CO2 during an approved occupied period?" holds both the frame and the word, and is an
    exceedance question about CO2. The caller enforces that with the question's own measurands;
    here the shape alone is decided.
    """
    q = question or ""
    if not _ASK_SPACES.search(q):
        return None
    if names_a_period(q):
        # "Which rooms were occupied YESTERDAY?" is not this shape. A presence count is over each
        # series' NEWEST reading, so answering a question that names a past period from it would
        # be BUG-480's defect in a new place: a figure about now, captioned with another day.
        # What "occupied yesterday" even means -- at any moment, or most of the day -- is a
        # second question the records do not settle, so this declines and leaves the lane as it
        # was rather than choosing one.
        return None
    if _EMPTY_STATE.search(q):
        return "empty"
    if _OCCUPIED_STATE.search(q):
        return "occupied"
    return None
