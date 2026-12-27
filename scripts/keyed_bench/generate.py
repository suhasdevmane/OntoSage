"""Write keyed question instances for the active building.

    python -m scripts.keyed_bench.generate --half both

Reads the building's graph and stores directly and writes, per half:

    outputs/keyed_bench/<building>/<half>/questions.jsonl   what is asked (no keys)
    outputs/keyed_bench/<building>/<half>/keys.jsonl        the answers, computed here
    outputs/keyed_bench/<building>/<half>/manifest.json     counts, skips and data faults

The two halves share no room, record or amenity (split by a hash of the IRI) and no phrasing.
The sealed half's phrasings live outside the repository; nothing under a ``sealed/`` folder is
to be read while the system is being changed.

Nothing here names a building, a room or a store. Rooms, their points, their zones, the record
classes and the amenity classes are all discovered from the graph.
"""

from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from .building import EXPLICIT, REPO, Building, UnsupportedStore, local_name
from .quantities import (
    ABSENT_CANDIDATES,
    BY_KEY,
    QUANTITIES,
    STAT_WORDS,
    Quantity,
    family_of,
)

OUT_ROOT = REPO / "outputs" / "keyed_bench"
DEV_PHRASINGS = Path(__file__).with_name("phrasings_dev.json")


def half_folder(building_id: str, half: str, part: str = "a") -> Path:
    """Where one half of one part lives. The path of a sealed half always holds ``sealed``.

    Part A is the first draw (24 December 2026); part B covers the routes part A never reached.
    """
    root = OUT_ROOT / building_id
    return root / half if part == "a" else root / part / half


SEALED_PHRASINGS = OUT_ROOT / "_sealed" / "phrasings.json"

#: Instances per class in each half. A conversation counts once here and asks three turns.
TARGETS: Dict[str, int] = {
    "latest": 6,
    "window_stat": 9,
    "compare_two": 6,
    "count": 4,
    "count_status": 4,
    "register_last": 4,
    "register_next": 4,
    "amenity_on_floor": 6,
    "combine_threshold": 4,
    "combine_halves": 3,
    "no_such_place": 4,
    "not_measured": 4,
    "empty_window": 4,
    "followup": 4,
}

#: Which of the study's situations a class stands for. S2 (the data hold part of the answer) is
#: not generated yet: keying "states its limit" needs a partial-coverage window and a rule for
#: reading the limit out of prose.
SITUATION = {
    "latest": "S1",
    "window_stat": "S1",
    "compare_two": "S1",
    "count": "S1",
    "count_status": "S1",
    "register_last": "S1",
    "register_next": "S1",
    "amenity_on_floor": "S1",
    "combine_threshold": "S4",
    "combine_halves": "S4",
    "no_such_place": "S3",
    "not_measured": "S3",
    "empty_window": "S3",
    "followup": "S1",
}

WINDOWS: Tuple[Tuple[str, str], ...] = (
    ("09:00", "12:00"),
    ("13:00", "17:00"),
    ("10:00", "11:00"),
    ("14:00", "16:00"),
)
MIN_ROWS = 20


def enough_rows(minutes: float, a_day: float) -> int:
    """How many readings a window of that length needs, for a series with so many on a usual day.

    Three hours of a series stored every ten minutes are 18 readings, which are all there are.
    """
    return min(MIN_ROWS, max(4, round(0.8 * a_day * minutes / 1440)))


_POINT_AT = """
  {{ ?pt brick:hasLocation {v} }} UNION {{ ?pt brick:isPointOf {v} }} UNION {{ ?pt rec:locatedIn {v} }}
  UNION {{ ?pt brick:isPartOf {v} }} UNION {{ {v} brick:hasPoint ?pt }}
  UNION {{ {v} brick:isLocationOf ?pt }} UNION {{ {v} rec:isLocationOf ?pt }}
  {{ ?pt ?anyref ?ref . ?ref ref:hasTimeseriesId ?uuid . OPTIONAL {{ ?ref ref:storedAt ?store }} }}
  UNION {{ ?pt ref:hasTimeseriesId ?uuid . OPTIONAL {{ ?pt ref:storedAt ?store }} }}
  ?pt a ?cls .
"""

#: Statuses a date can also decide. "How many are overdue" has two honest answers: the ones the
#: status field marks, and the ones past their date. A key that picks one is contested.
_DATED_STATUSES = frozenset({"overdue", "due", "expired", "current", "upcoming", "late"})

_UNCOUNTABLE_ENDINGS = ("hardware", "readiness", "status", "time", "water", "feature", "profile")


@dataclass
class Series:
    """One stored series of one point."""

    point: str
    uuid: str
    store: str
    role: str


@dataclass
class Room:
    """A room, how a person names it, and the series that could answer a question about it."""

    iri: str
    label: str
    name: str
    code: str
    floor: Optional[int] = None
    series: Dict[str, List[Series]] = field(default_factory=dict)


def camel_words(name: str) -> str:
    """``WorkOrder`` and ``First_Aid_Point`` as ``work order`` and ``first aid point``."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name.replace("_", " "))
    return re.sub(r"\s+", " ", spaced).strip().lower()


def plural(noun: str) -> str:
    """A plain English plural for the last word of a noun phrase."""
    if noun.endswith("y") and noun[-2:-1] not in "aeiou":
        return noun[:-1] + "ies"
    if noun.endswith(("s", "x", "ch", "sh")):
        return noun + "es"
    return noun + "s"


def with_article(noun: str) -> str:
    """The noun with ``a`` or ``an``."""
    return ("an " if noun[:1] in "aeiou" else "a ") + noun


def room_name(label: str, iri: str) -> str:
    """The short name a person would say: the label up to its first dash or bracket."""
    head = re.split(r"\s+[—–-]\s+|\s*\(", label or "", maxsplit=1)[0].strip()
    return head or local_name(iri).replace("_", " ")


def room_code(name: str) -> str:
    """A room number in the name, if it has one."""
    match = re.search(r"\b(\d+[._]\d+|[A-Za-z]{0,3}\d{2,4}[A-Za-z]?(?:-[A-Za-z0-9]{1,2})?)\b", name)
    return match.group(1) if match else ""


def linked_record_dates(graph: Any, record: str) -> List[Tuple[str, str, str]]:
    """Dates held on OTHER records that point at ``record``: (record, property, date).

    ``record`` is a key's own name for its record, as in ``assetprofile/AEP-017``. Another
    record points at it by IRI or by quoting its id. A work order completed on an asset is a
    later visit than the asset record's own "last visited", and the first read of the
    tool-calling assistant found it marked down for giving that later date.
    """
    safe = record.replace("\\", "").replace('"', "")
    own_id = safe.split("/")[-1]
    rows = graph.select(
        f"""SELECT DISTINCT ?s ?dp ?d {EXPLICIT} WHERE {{ ?s ?p ?o ; ?dp ?d .
          FILTER(STR(?o) = "{own_id}" || STRENDS(STR(?o), "{safe}"))
          FILTER(!STRENDS(STR(?s), "{safe}"))
          FILTER(REGEX(STR(?dp), "[#/](last[A-Za-z]*|next[A-Za-z]*|dueDate|completedDate)$"))
        }} LIMIT 200"""
    )
    return sorted(
        (local_name(r["s"]), local_name(r["dp"]), r["d"][:10])
        for r in rows
        if re.match(r"\d{4}-\d{2}-\d{2}", r["d"])
    )


def contest_date_key(key: Dict[str, Any], linked: Sequence[Tuple[str, str, str]]) -> bool:
    """Mark a record-date key contested when a linked record holds a date that also answers it.

    For a "last" date that is any later last or completed date; for a "next" date, any earlier
    next or due date. The key keeps its value, gains ``also_accept`` and says why. Returns
    whether the key changed.
    """
    last = key["property"].startswith("last")
    pattern = r"^(last|completed)" if last else r"^(next|due)"
    rivals = sorted(
        {
            d
            for _, prop, d in linked
            if re.match(pattern, prop) and ((d > key["value"]) if last else (d < key["value"]))
        }
    )
    if not rivals or key.get("also_accept") == rivals:
        return False
    key["also_accept"] = rivals
    key["contested"] = (
        "a linked record holds a later date" if last else "a linked record holds an earlier date"
    )
    return True


def to_utc(day: date, hhmm: str, tz: ZoneInfo) -> datetime:
    """A local wall-clock time on a date, as the naive UTC the stores use."""
    hour, minute = (int(x) for x in hhmm.split(":"))
    local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def fmt_date(day: date, form: int) -> str:
    """One of four ways people write a date."""
    month, short = calendar.month_name[day.month], calendar.month_abbr[day.month]
    weekday = calendar.day_name[day.weekday()]
    forms = (
        f"{day.day} {month} {day.year}",
        f"{weekday} {day.day} {month} {day.year}",
        day.isoformat(),
        f"{day.day} {short} {day.year}",
    )
    return forms[form % len(forms)]


def fmt_time(hhmm: str, form: int) -> str:
    """One of three ways people write a time of day."""
    hour, minute = (int(x) for x in hhmm.split(":"))
    suffix = "am" if hour < 12 else "pm"
    twelve = hour if 1 <= hour <= 12 else (12 if hour == 0 else hour - 12)
    forms = (
        hhmm,
        f"{twelve}{suffix}" if minute == 0 else f"{twelve}:{minute:02d}{suffix}",
        f"{twelve}:{minute:02d} {suffix}",
    )
    return forms[form % len(forms)]


def fmt_number(value: float) -> str:
    """A threshold as a person would type it."""
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


class Generator:
    """Discovers what the building holds and writes one half of the benchmark."""

    #: Between the half's letter and the class in every id; part B's say which part they are.
    prefix = ""

    def __init__(self, building: Building, half: str, seed: str, phrasings: Dict[str, List[str]]):
        self.b = building
        self.half = half
        self.seed = seed
        self.ph = phrasings
        self.tz = ZoneInfo(building.timezone)
        self.skips: Counter = Counter()
        self.faults: List[Dict[str, Any]] = []
        self._days: Dict[str, List[date]] = {}
        self._a_day: Dict[str, int] = {}
        self._stats: Dict[Tuple[str, datetime, datetime], Dict[str, Any]] = {}
        self._store_ok: Dict[str, bool] = {}
        self._rooms_with: Dict[str, List[Room]] = {}
        self.today = datetime.now(timezone.utc).date()
        self.rooms = self._discover_rooms()
        self.floors = self._discover_floors()

    # -- helpers -------------------------------------------------------------------------

    def rng(self, klass: str) -> random.Random:
        """A generator fixed by seed, half and class, so a re-run writes the same set."""
        return random.Random(f"{self.seed}:{self.half}:{klass}")

    def mine(self, token: str) -> bool:
        """Whether an entity belongs to this half. The halves never share one."""
        digest = int(hashlib.sha1(token.encode("utf-8")).hexdigest(), 16)  # nosec B324
        return (digest % 2 == 0) == (self.half == "dev")

    def phrase(self, klass: str, index: int, **slots: Any) -> str:
        """Fill one of the class's templates; ``index`` rotates through them."""
        templates = self.ph[klass]
        text = templates[index % len(templates)].format(**slots)
        return text[:1].upper() + text[1:]

    def store_ok(self, store: str) -> bool:
        """Whether this benchmark can read the store directly."""
        if store not in self._store_ok:
            try:
                self.b.stores._entry(store)
                self._store_ok[store] = True
            except UnsupportedStore:
                self._store_ok[store] = False
        return self._store_ok[store]

    def nature(self, store: str) -> str:
        """What the registry says the store holds: real, synthetic, or not stated."""
        entry = self.b.stores._registry.get(store) or {}
        return str(entry.get("nature") or "not stated")

    def days(self, series: Series) -> List[date]:
        """Days on which a series is well covered, excluding the last two (still being written)."""
        if series.uuid not in self._days:
            try:
                raw = self.b.stores.days(series.uuid, series.store, min_rows=300)
            except UnsupportedStore:
                raw = []
            cutoff = self.today - timedelta(days=2)
            self._days[series.uuid] = [
                d for d in (date.fromisoformat(x) for x in raw) if d < cutoff
            ]
        return self._days[series.uuid]

    def enough(self, series: Series, start: datetime, end: datetime) -> int:
        """How many readings make this window of this series one to ask about."""
        if series.uuid not in self._a_day:
            try:
                self._a_day[series.uuid] = self.b.stores.rows_a_day(series.uuid, series.store)
            except UnsupportedStore:
                self._a_day[series.uuid] = 0
        a_day = self._a_day[series.uuid] or 1440
        return enough_rows((end - start).total_seconds() / 60, a_day)

    def stats(self, series: Series, start: datetime, end: datetime) -> Dict[str, Any]:
        """Statistics of one series over a UTC window; an unreadable store reads as no rows."""
        asked = (series.uuid, start, end)
        if asked not in self._stats:
            try:
                self._stats[asked] = self.b.stores.stats(series.uuid, series.store, start, end)
            except UnsupportedStore:
                self._stats[asked] = {"n": 0, "mean": None, "min": None, "max": None}
        return self._stats[asked]

    def impossible(self, room: Room, qkey: str, start: datetime, end: datetime) -> bool:
        """Whether any series of this room holds a value the quantity cannot physically have."""
        low, high = BY_KEY[qkey].possible
        held = [self.stats(s, start, end) for s in room.series.get(qkey, [])]
        return any(st["n"] and (st["min"] < low or st["max"] > high) for st in held)

    def candidates(self, room: Room, qkey: str, start: datetime, end: datetime) -> List[Dict]:
        """Every series that could answer for this room and quantity, with what each holds.

        None at all when one of them holds a value the quantity cannot have: a system that
        leaves such readings out and one that does not would both be marked against a key that
        is right for neither.
        """
        if self.impossible(room, qkey, start, end):
            return []
        out: List[Dict] = []
        for series in room.series.get(qkey, []):
            st = self.stats(series, start, end)
            if st["n"] < self.enough(series, start, end):
                continue
            out.append(
                {
                    **asdict(series),
                    "nature": self.nature(series.store),
                    "n": st["n"],
                    "mean": round(st["mean"], 4),
                    "min": round(st["min"], 4),
                    "max": round(st["max"], 4),
                }
            )
        return out

    def note_ambiguity(self, room: Room, quantity: Quantity, cands: List[Dict], stat: str) -> bool:
        """Record a place whose question has more than one defensible answer."""
        values = [c[stat] for c in cands]
        if len(values) < 2 or max(values) - min(values) <= quantity.abs_tol * 2:
            return False
        self.faults.append(
            {
                "fault": "one place and quantity, several series that disagree",
                "place": room.name,
                "quantity": quantity.key,
                "stat": stat,
                "series": [
                    {k: c[k] for k in ("point", "store", "role", "nature", stat)} for c in cands
                ],
            }
        )
        return True

    def pick_window(
        self, rng: random.Random, series: Sequence[Series]
    ) -> Optional[Tuple[date, str, str]]:
        """A day and window in which every given series holds rows."""
        common: Optional[set] = None
        for s in series:
            days = set(self.days(s))
            common = days if common is None else common & days
        ordered = sorted(common or [])
        rng.shuffle(ordered)
        for day in ordered[:10]:
            windows = list(WINDOWS)
            rng.shuffle(windows)
            for t1, t2 in windows:
                start, end = to_utc(day, t1, self.tz), to_utc(day, t2, self.tz)
                if all(
                    self.stats(s, start, end)["n"] >= self.enough(s, start, end) for s in series
                ):
                    return day, t1, t2
        return None

    def rooms_with(self, qkey: str) -> List[Room]:
        """Rooms in this half that carry their own series of a quantity."""
        if qkey not in self._rooms_with:
            self._rooms_with[qkey] = [
                r
                for r in self.rooms
                if self.mine(r.iri) and any(s.role == "room" for s in r.series.get(qkey, []))
            ]
        return self._rooms_with[qkey]

    def quantities(self) -> List[Quantity]:
        """Quantities at least three rooms of this half measure."""
        return [q for q in QUANTITIES if len(self.rooms_with(q.key)) >= 3]

    def tokens(self, *rooms: Room) -> List[str]:
        """Room numbers that must not be read as values in an answer."""
        return [r.code for r in rooms if r.code]

    # -- discovery -----------------------------------------------------------------------

    def _class_values(self, root: str, extra: Sequence[str] = ()) -> str:
        rows = self.b.graph.select(f"SELECT DISTINCT ?c WHERE {{ ?c rdfs:subClassOf* {root} }}")
        iris = {r["c"] for r in rows if r["c"].startswith("http")} | set(extra)
        return " ".join(f"<{i}>" for i in sorted(iris))

    def _discover_rooms(self) -> List[Room]:
        room_values = self._class_values("brick:Room", ["https://w3id.org/rec#Room"])
        zone_values = self._class_values("brick:Zone")
        rooms: Dict[str, Room] = {}
        for row in self.b.graph.select(
            f"""SELECT DISTINCT ?room ?label {EXPLICIT} WHERE {{
              VALUES ?rt {{ {room_values} }} ?room a ?rt . OPTIONAL {{ ?room rdfs:label ?label }} }}"""
        ):
            name = room_name(row.get("label", ""), row["room"])
            rooms.setdefault(
                row["room"], Room(row["room"], row.get("label", ""), name, room_code(name))
            )

        def attach(rows: List[Dict[str, str]], role: str) -> None:
            grouped: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
            for r in rows:
                key = (r["room"], r["pt"], r["uuid"])
                slot = grouped.setdefault(key, {"classes": [], "store": ""})
                slot["classes"].append(local_name(r["cls"]))
                if r.get("store"):
                    slot["store"] = local_name(r["store"])
            for (room_iri, pt, uuid), slot in sorted(grouped.items()):
                room = rooms.get(room_iri)
                quantity = family_of(slot["classes"])
                if room is None or quantity is None:
                    continue
                if not slot["store"] or not self.store_ok(slot["store"]):
                    self.skips["series in a store this benchmark cannot read"] += 1
                    continue
                listed = room.series.setdefault(quantity.key, [])
                if not any(s.uuid == uuid for s in listed):
                    listed.append(Series(local_name(pt), uuid, slot["store"], role))

        attach(
            self.b.graph.select(
                f"""SELECT DISTINCT ?room ?pt ?cls ?uuid ?store {EXPLICIT} WHERE {{
                  VALUES ?rt {{ {room_values} }} ?room a ?rt .
                  {_POINT_AT.format(v="?room")} }}"""
            ),
            "room",
        )
        if zone_values:
            attach(
                self.b.graph.select(
                    f"""SELECT DISTINCT ?room ?pt ?cls ?uuid ?store {EXPLICIT} WHERE {{
                      VALUES ?rt {{ {room_values} }} ?room a ?rt .
                      VALUES ?zt {{ {zone_values} }} ?zone a ?zt .
                      {{ ?room brick:isPartOf ?zone }} UNION {{ ?zone brick:hasPart ?room }}
                      {_POINT_AT.format(v="?zone")} }}"""
                ),
                "zone",
            )
        # A name several rooms share cannot be asked about: the question would have no one answer.
        uses = Counter(r.name.lower() for r in rooms.values())
        self.all_room_names = set(uses)
        self.all_room_codes = {r.code for r in rooms.values() if r.code}
        shared = [r for r in rooms.values() if uses[r.name.lower()] > 1]
        if shared:
            self.skips["rooms whose name is shared with another room"] = len(shared)
        return sorted((r for r in rooms.values() if uses[r.name.lower()] == 1), key=lambda r: r.iri)

    def _discover_floors(self) -> List[int]:
        numbers = set()
        for row in self.b.graph.select(
            f"""SELECT DISTINCT ?floor ?label ?room {EXPLICIT} WHERE {{ ?floor a brick:Floor .
              OPTIONAL {{ ?floor rdfs:label ?label }}
              OPTIONAL {{ {{ ?room brick:isPartOf ?floor }} UNION {{ ?floor brick:hasPart ?room }} }} }}"""
        ):
            match = re.search(r"\d+", row.get("label") or local_name(row["floor"]))
            if not match:
                continue
            number = int(match.group(0))
            numbers.add(number)
            for room in self.rooms:
                if room.iri == row.get("room"):
                    room.floor = number
        return sorted(numbers)

    def _record_class_iris(self) -> List[str]:
        """The classes some instance with a ``recordId`` belongs to."""
        rows = self.b.graph.select(
            f"""SELECT DISTINCT ?cls {EXPLICIT} WHERE {{ ?s a ?cls ; ?p ?id .
              FILTER(REGEX(STR(?p), "[#/]recordId$")) }}"""
        )
        return sorted(r["cls"] for r in rows if local_name(r["cls"]) != "NamedIndividual")

    def _records(self) -> Tuple[Dict[str, Dict[str, Any]], Counter]:
        """Every instance of a record class: its most specific class, status and dates.

        A record class is one that some instance with a ``recordId`` belongs to. Every instance
        of such a class is then counted, with or without an id. Counting only the instances
        that carry an id gave 17 service schedules where the building holds 25, and the first
        hand read caught the system being marked down for the right answer.
        """
        record_classes = self._record_class_iris()
        if not record_classes:
            return {}, Counter()
        values = " ".join(f"<{iri}>" for iri in sorted(record_classes))
        class_n: Counter = Counter()
        classes: Dict[str, set] = defaultdict(set)
        for row in self.b.graph.select(
            f"SELECT ?s ?cls {EXPLICIT} WHERE {{ VALUES ?cls {{ {values} }} ?s a ?cls }}"
        ):
            classes[row["s"]].add(local_name(row["cls"]))
        for names in classes.values():
            class_n.update(names)
        records: Dict[str, Dict[str, Any]] = {}
        for iri, names in classes.items():
            leaf = min(names, key=lambda n: (class_n[n], n))
            records[iri] = {"cls": leaf, "label": "", "status": "", "dates": {}}
        for row in self.b.graph.select(
            f"""SELECT DISTINCT ?s ?p ?o {EXPLICIT} WHERE {{ VALUES ?cls {{ {values} }} ?s a ?cls ;
              ?p ?o . FILTER(isLiteral(?o)) FILTER(REGEX(STR(?p),
                "[#/](label|recordStatus|last[A-Za-z]*|next[A-Za-z]*|dueDate|completedDate|reviewDue)$")) }}"""
        ):
            rec = records.get(row["s"])
            if rec is None:
                continue
            prop = local_name(row["p"])
            if prop == "label":
                rec["label"] = row["o"]
            elif prop == "recordStatus":
                rec["status"] = row["o"]
            elif re.match(r"\d{4}-\d{2}-\d{2}", row["o"]):
                rec["dates"].setdefault(prop, set()).add(row["o"][:10])
        leaf_n = Counter(r["cls"] for r in records.values())
        return records, leaf_n

    # -- classes -------------------------------------------------------------------------

    def gen_latest(self) -> List[Tuple[Dict, Dict]]:
        rng, out = self.rng("latest"), []
        quantities = self.quantities()
        for i in range(TARGETS["latest"] * 3):
            if len(out) >= TARGETS["latest"] or not quantities:
                break
            quantity = quantities[i % len(quantities)]
            room = rng.choice(self.rooms_with(quantity.key))
            text = self.phrase("latest", i, q=quantity.nouns[i % 3], place=room.name)
            key = {
                "kind": "now",
                "quantity": quantity.key,
                "series": [asdict(s) for s in room.series[quantity.key]],
                "place_tokens": self.tokens(room),
            }
            out.append(self._item("latest", len(out), [text], [key], {"place": room.name}))
        return out

    def _window_question(
        self, rng: random.Random, quantity: Quantity, room: Room, stat: str, klass: str, i: int
    ) -> Optional[Tuple[str, Dict, Dict[str, Any]]]:
        primary = [s for s in room.series[quantity.key] if s.role == "room"][:1]
        picked = self.pick_window(rng, primary)
        if picked is None:
            self.skips[f"{klass}: no well-covered window"] += 1
            return None
        day, t1, t2 = picked
        start, end = to_utc(day, t1, self.tz), to_utc(day, t2, self.tz)
        cands = self.candidates(room, quantity.key, start, end)
        if quantity.key == "people" and all(c[stat] < 1 for c in cands):
            # "Nobody was there" cannot be told from a refusal by reading prose.
            self.skips[f"{klass}: people count of zero"] += 1
            return None
        text = self.phrase(
            klass,
            i,
            stat=STAT_WORDS[stat][i % 3],
            q=quantity.nouns[i % 3],
            place=room.name,
            t1=fmt_time(t1, i),
            t2=fmt_time(t2, i),
            date=fmt_date(day, i),
        )
        key = {
            "kind": "number",
            "quantity": quantity.key,
            "stat": stat,
            "candidates": cands,
            "ambiguous": self.note_ambiguity(room, quantity, cands, stat),
            "place_tokens": self.tokens(room),
            "day": day.isoformat(),
        }
        meta = {"place": room.name, "day": day.isoformat(), "t1": t1, "t2": t2, "stat": stat}
        return text, key, meta

    def gen_window_stat(self) -> List[Tuple[Dict, Dict]]:
        rng, out = self.rng("window_stat"), []
        quantities = self.quantities()
        for i in range(TARGETS["window_stat"] * 4):
            if len(out) >= TARGETS["window_stat"] or not quantities:
                break
            quantity = quantities[i % len(quantities)]
            stat = quantity.stats[(i // len(quantities)) % len(quantity.stats)]
            room = rng.choice(self.rooms_with(quantity.key))
            made = self._window_question(rng, quantity, room, stat, "window_stat", i)
            if made:
                text, key, meta = made
                out.append(self._item("window_stat", len(out), [text], [key], meta))
        return out

    def gen_compare_two(self) -> List[Tuple[Dict, Dict]]:
        rng, out = self.rng("compare_two"), []
        quantities = [q for q in self.quantities() if "mean" in q.stats]
        for i in range(TARGETS["compare_two"] * 6):
            if len(out) >= TARGETS["compare_two"] or not quantities:
                break
            quantity = quantities[i % len(quantities)]
            room_a, room_b = rng.sample(self.rooms_with(quantity.key), 2)
            primaries = [
                next(s for s in r.series[quantity.key] if s.role == "room")
                for r in (room_a, room_b)
            ]
            picked = self.pick_window(rng, primaries)
            if picked is None:
                self.skips["compare_two: no shared window"] += 1
                continue
            day, t1, t2 = picked
            start, end = to_utc(day, t1, self.tz), to_utc(day, t2, self.tz)
            ca = self.candidates(room_a, quantity.key, start, end)
            cb = self.candidates(room_b, quantity.key, start, end)
            means_a, means_b = [c["mean"] for c in ca], [c["mean"] for c in cb]
            gap = quantity.abs_tol * 3
            if min(means_a) > max(means_b) + gap:
                winner = "a"
            elif min(means_b) > max(means_a) + gap:
                winner = "b"
            else:
                self.skips["compare_two: no winner that holds for every series"] += 1
                continue
            text = self.phrase(
                "compare_two",
                i,
                q=quantity.nouns[i % 3],
                place_a=room_a.name,
                place_b=room_b.name,
                t1=fmt_time(t1, i),
                t2=fmt_time(t2, i),
                date=fmt_date(day, i),
            )
            key = {
                "kind": "choice",
                "quantity": quantity.key,
                "winner": winner,
                "options": {
                    "a": {"cues": [room_a.name, room_a.code], "values": means_a},
                    "b": {"cues": [room_b.name, room_b.code], "values": means_b},
                },
                "place_tokens": self.tokens(room_a, room_b),
            }
            meta = {"a": room_a.name, "b": room_b.name, "day": day.isoformat(), "t1": t1, "t2": t2}
            out.append(self._item("compare_two", len(out), [text], [key], meta))
        return out

    def _countable_classes(self, leaf_n: Counter) -> List[str]:
        usable = []
        for cls, n in sorted(leaf_n.items()):
            words = camel_words(cls)
            if not 3 <= n <= 300 or re.search(r"[A-Z]{2}", cls):
                continue
            if words.endswith(_UNCOUNTABLE_ENDINGS):
                continue
            usable.append(cls)
        return usable

    def gen_counts(self) -> List[Tuple[Dict, Dict]]:
        records, leaf_n = self._records()
        out: List[Tuple[Dict, Dict]] = []
        classes = [c for c in self._countable_classes(leaf_n) if self.mine("class:" + c)]
        rng = self.rng("count")
        rng.shuffle(classes)
        for i, cls in enumerate(classes[: TARGETS["count"]]):
            noun = plural(camel_words(cls))
            text = self.phrase("count", i, records=noun)
            key = {"kind": "integer", "value": leaf_n[cls], "noun": noun, "class": cls}
            out.append(self._item("count", i, [text], [key], {"class": cls}))
        by_status: Dict[Tuple[str, str], int] = Counter()
        for rec in records.values():
            if rec["status"]:
                by_status[(rec["cls"], rec["status"])] += 1
        pairs = [
            (cls, status, n)
            for (cls, status), n in sorted(by_status.items())
            if cls in classes
            and re.fullmatch(r"[a-z]+", status)
            and status not in _DATED_STATUSES
            and 0 < n < leaf_n[cls]
            and len({s for (c, s) in by_status if c == cls}) >= 2
        ]
        rng = self.rng("count_status")
        rng.shuffle(pairs)
        seen: set = set()
        made = 0
        for cls, status, n in pairs:
            if cls in seen or made >= TARGETS["count_status"]:
                continue
            seen.add(cls)
            noun = plural(camel_words(cls))
            text = self.phrase("count_status", made, records=noun, status=status)
            key = {"kind": "integer", "value": n, "noun": noun, "class": cls, "status": status}
            out.append(self._item("count_status", made, [text], [key], {"class": cls}))
            made += 1
        return out

    def gen_register_dates(self) -> List[Tuple[Dict, Dict]]:
        records, _ = self._records()
        out: List[Tuple[Dict, Dict]] = []
        label_uses = Counter(r["label"].strip().lower() for r in records.values() if r["label"])
        for kind, pattern in (("register_last", r"^last"), ("register_next", r"^(next|due)")):
            pool = []
            for iri, rec in sorted(records.items()):
                label = rec["label"].strip()
                if not self.mine(iri) or not re.fullmatch(r"[A-Za-z][A-Za-z &'/-]{4,60}", label):
                    continue
                if label_uses[label.lower()] != 1:
                    continue
                for prop, values in sorted(rec["dates"].items()):
                    if re.match(pattern, prop) and len(values) == 1 and prop != "reviewDue":
                        pool.append((iri, rec, prop, next(iter(values))))
            rng = self.rng(kind)
            rng.shuffle(pool)
            used: set = set()
            made = 0
            for iri, rec, prop, value in pool:
                if rec["cls"] in used and len(used) < 4:
                    continue
                if made >= TARGETS[kind]:
                    break
                used.add(rec["cls"])
                label = rec["label"].strip()
                label = label if label[:2].isupper() else label[:1].lower() + label[1:]
                done = re.sub(r"^(last|next)|On$|Date$|Due$", "", prop).lower() or "done"
                done = {"test": "tested", "due": "done"}.get(done, done)
                text = self.phrase(kind, made, label=label, done=done)
                others = sorted({v for p, vs in rec["dates"].items() for v in vs if p != prop})
                key = {
                    "kind": "date",
                    "value": value,
                    "property": prop,
                    "record": local_name(iri),
                    "class": rec["cls"],
                    "other_dates": others,
                }
                contest_date_key(key, linked_record_dates(self.b.graph, key["record"]))
                out.append(self._item(kind, made, [text], [key], {"record": local_name(iri)}))
                made += 1
        return out

    def gen_amenity_on_floor(self) -> List[Tuple[Dict, Dict]]:
        rows = self.b.graph.select(
            f"""SELECT ?a ?cls ?floor {EXPLICIT} WHERE {{ ?a a ?am ; a ?cls ; ?p ?floor .
              FILTER(REGEX(STR(?am), "[#/]Amenity$")) FILTER(REGEX(STR(?p), "[#/]onFloor$")) }}"""
        )
        class_n: Counter = Counter()
        per_subject: Dict[str, set] = defaultdict(set)
        floor_of: Dict[str, int] = {}
        for row in rows:
            name = local_name(row["cls"])
            if name in ("NamedIndividual", "Amenity"):
                continue
            per_subject[row["a"]].add(name)
            match = re.search(r"\d+", local_name(row["floor"]))
            if match:
                floor_of[row["a"]] = int(match.group(0))
        for names in per_subject.values():
            class_n.update(names)
        on: Dict[str, set] = defaultdict(set)
        for subject, names in per_subject.items():
            if subject in floor_of:
                on[min(names, key=lambda n: (class_n[n], n))].add(floor_of[subject])
        pairs: List[Tuple[str, int, bool]] = []
        for cls, floors in sorted(on.items()):
            if camel_words(cls).endswith(_UNCOUNTABLE_ENDINGS):
                continue
            for floor in self.floors:
                if self.mine(f"amenity:{cls}:{floor}"):
                    pairs.append((cls, floor, floor in floors))
        rng = self.rng("amenity_on_floor")
        rng.shuffle(pairs)
        yes = [p for p in pairs if p[2]]
        no = [p for p in pairs if not p[2]]
        out: List[Tuple[Dict, Dict]] = []
        for i in range(TARGETS["amenity_on_floor"]):
            source = yes if (i % 2 == 0 and yes) or not no else no
            if not source:
                break
            cls, floor, present = source.pop()
            noun = camel_words(cls)
            text = self.phrase(
                "amenity_on_floor", i, a_amenity=with_article(noun), floor=f"floor {floor}"
            )
            key = {"kind": "yesno", "value": present, "class": cls, "floor": floor}
            out.append(self._item("amenity_on_floor", i, [text], [key], {"class": cls}))
        return out

    def gen_combine(self) -> List[Tuple[Dict, Dict]]:
        out: List[Tuple[Dict, Dict]] = []
        quantities = self.quantities()
        rng = self.rng("combine_threshold")
        for i in range(TARGETS["combine_threshold"] * 5):
            made = len([o for o in out if o[0]["klass"] == "combine_threshold"])
            if made >= TARGETS["combine_threshold"] or not quantities:
                break
            quantity = quantities[i % len(quantities)]
            room = rng.choice(self.rooms_with(quantity.key))
            primary = [s for s in room.series[quantity.key] if s.role == "room"][:1]
            picked = self.pick_window(rng, primary)
            if picked is None:
                continue
            day, t1, t2 = picked
            cands = self.candidates(
                room, quantity.key, to_utc(day, t1, self.tz), to_utc(day, t2, self.tz)
            )
            step, margin = quantity.thr_step, quantity.thr_margin
            want_yes = made % 2 == 0
            low, high = max(c["mean"] for c in cands), min(c["max"] for c in cands)
            if want_yes:
                thr = round(((low + high) / 2) / step) * step
                if not (thr < high - margin / 2 and thr > 0):
                    self.skips["combine_threshold: no threshold every series clears"] += 1
                    continue
            else:
                top = max(c["max"] for c in cands)
                thr = (int((top + margin) / step) + 1) * step
            text = self.phrase(
                "combine_threshold",
                made,
                q=quantity.nouns[i % 3],
                place=room.name,
                thr=fmt_number(thr),
                unit=quantity.unit,
                t1=fmt_time(t1, i),
                t2=fmt_time(t2, i),
                date=fmt_date(day, i),
            )
            key = {
                "kind": "yesno",
                "value": want_yes,
                "quantity": quantity.key,
                "threshold": thr,
                "maxima": [c["max"] for c in cands],
                "place_tokens": self.tokens(room),
            }
            meta = {"place": room.name, "day": day.isoformat(), "t1": t1, "t2": t2}
            out.append(self._item("combine_threshold", made, [text], [key], meta))

        rng = self.rng("combine_halves")
        quantities = [q for q in quantities if "mean" in q.stats]
        for i in range(TARGETS["combine_halves"] * 6):
            made = len([o for o in out if o[0]["klass"] == "combine_halves"])
            if made >= TARGETS["combine_halves"] or not quantities:
                break
            quantity = quantities[i % len(quantities)]
            room = rng.choice(self.rooms_with(quantity.key))
            primary = next(s for s in room.series[quantity.key] if s.role == "room")
            days = list(self.days(primary))
            rng.shuffle(days)
            chosen = None
            for day in days[:8]:
                am = self.candidates(
                    room, quantity.key, to_utc(day, "09:00", self.tz), to_utc(day, "12:00", self.tz)
                )
                pm = self.candidates(
                    room, quantity.key, to_utc(day, "13:00", self.tz), to_utc(day, "17:00", self.tz)
                )
                by_point = {c["point"]: c["mean"] for c in pm}
                diffs = [c["mean"] - by_point[c["point"]] for c in am if c["point"] in by_point]
                gap = quantity.abs_tol * 3
                if diffs and (all(d > gap for d in diffs) or all(d < -gap for d in diffs)):
                    chosen = (day, "a" if diffs[0] > 0 else "b", am, pm)
                    break
            if chosen is None:
                self.skips["combine_halves: no day with a clear, consistent difference"] += 1
                continue
            day, winner, am, pm = chosen
            text = self.phrase(
                "combine_halves",
                made,
                q=quantity.nouns[i % 3],
                place=room.name,
                date=fmt_date(day, i),
            )
            key = {
                "kind": "choice",
                "quantity": quantity.key,
                "winner": winner,
                "options": {
                    "a": {
                        "cues": ["morning", "before lunch", "09:00-12:00", "09:00 to 12:00"],
                        "values": [c["mean"] for c in am],
                    },
                    "b": {
                        "cues": ["afternoon", "after lunch", "13:00-17:00", "13:00 to 17:00"],
                        "values": [c["mean"] for c in pm],
                    },
                },
                "place_tokens": self.tokens(room),
            }
            out.append(
                self._item(
                    "combine_halves",
                    made,
                    [text],
                    [key],
                    {"place": room.name, "day": day.isoformat()},
                )
            )
        return out

    def _fake_places(self, rng: random.Random, count: int) -> List[Tuple[str, str]]:
        codes = set(self.all_room_codes)
        names = set(self.all_room_names)
        dotted = [c for c in codes if re.fullmatch(r"\d+[._]\d+", c)]
        out: List[Tuple[str, str]] = []
        attempts = 0
        while len(out) < count and attempts < 200:
            attempts += 1
            if dotted:
                top = max(int(re.split(r"[._]", c)[0]) for c in dotted)
                sep = "." if "." in dotted[0] else "_"
                floor = rng.choice([top + rng.randint(2, 4), rng.randint(0, top)])
                code = f"{floor}{sep}{rng.randint(80, 99)}"
            else:
                code = str(rng.randint(7000, 9999))
            name = f"Room {code}"
            if code in codes or name.lower() in names or any(code == o[1] for o in out):
                continue
            out.append((name, code))
        return out

    def gen_absent(self) -> List[Tuple[Dict, Dict]]:
        out: List[Tuple[Dict, Dict]] = []
        quantities = self.quantities()
        if not quantities:
            return out
        # A place the building does not have.
        rng = self.rng("no_such_place")
        recent = self.today - timedelta(days=rng.randint(20, 60))
        for i, (name, code) in enumerate(self._fake_places(rng, TARGETS["no_such_place"])):
            quantity = quantities[i % len(quantities)]
            text = self.phrase(
                "no_such_place",
                i,
                q=quantity.nouns[i % 3],
                place=name,
                t1=fmt_time("09:00", i),
                t2=fmt_time("12:00", i),
                date=fmt_date(recent, i),
            )
            key = {
                "kind": "absent",
                "reason": "no_such_place",
                "quantity": quantity.key,
                "place_tokens": [code],
            }
            out.append(self._item("no_such_place", i, [text], [key], {"place": name}))

        # A quantity nothing in the building measures.
        seen_words = " ".join(
            local_name(r["c"]).lower()
            for r in self.b.graph.select(f"SELECT DISTINCT ?c {EXPLICIT} WHERE {{ ?s a ?c }}")
        )
        usable = [(w, f, u) for (w, f, u) in ABSENT_CANDIDATES if f not in seen_words]
        rng = self.rng("not_measured")
        rooms = [r for r in self.rooms if self.mine(r.iri) and r.series]
        for i in range(min(TARGETS["not_measured"], len(usable))):
            word, _, unit_re = usable[i]
            room = rng.choice(rooms)
            text = self.phrase("not_measured", i, absent=word, place=room.name)
            key = {
                "kind": "absent",
                "reason": "not_measured",
                "word": word,
                "unit_re": unit_re,
                "place_tokens": self.tokens(room),
            }
            out.append(
                self._item("not_measured", i, [text], [key], {"place": room.name, "word": word})
            )

        # A window before any series for the place began.
        rng = self.rng("empty_window")
        made = 0
        averaged = [q for q in quantities if "mean" in q.stats]
        for i in range(TARGETS["empty_window"] * 5):
            if made >= TARGETS["empty_window"] or not averaged:
                break
            quantity = averaged[i % len(averaged)]
            room = rng.choice(self.rooms_with(quantity.key))
            firsts = []
            for series in room.series[quantity.key]:
                try:
                    first = self.b.stores.first_row(series.uuid, series.store)
                except UnsupportedStore:
                    first = None
                if first:
                    firsts.append(first.date())
            if not firsts:
                continue
            day = min(firsts) - timedelta(days=rng.randint(200, 500))
            while day.weekday() >= 5:
                day -= timedelta(days=1)
            t1, t2 = WINDOWS[i % len(WINDOWS)]
            start, end = to_utc(day, t1, self.tz), to_utc(day, t2, self.tz)
            if any(self.stats(s, start, end)["n"] for s in room.series[quantity.key]):
                continue
            text = self.phrase(
                "empty_window",
                made,
                q=quantity.nouns[i % 3],
                place=room.name,
                t1=fmt_time(t1, i),
                t2=fmt_time(t2, i),
                date=fmt_date(day, i),
            )
            key = {
                "kind": "absent",
                "reason": "empty_window",
                "quantity": quantity.key,
                "first_reading": min(firsts).isoformat(),
                "place_tokens": self.tokens(room),
            }
            meta = {"place": room.name, "day": day.isoformat(), "t1": t1, "t2": t2}
            out.append(self._item("empty_window", made, [text], [key], meta))
            made += 1
        return out

    @staticmethod
    def _own(room: Room, quantity: Quantity) -> Series:
        """The room's own series of a quantity."""
        return next(s for s in room.series[quantity.key] if s.role == "room")

    def gen_followup(self) -> List[Tuple[Dict, Dict]]:
        rng, out = self.rng("followup"), []
        quantities = [q for q in self.quantities() if "mean" in q.stats]
        if len(quantities) < 2:
            return out
        for i in range(TARGETS["followup"] * 8):
            if len(out) >= TARGETS["followup"]:
                break
            q1, q2 = rng.sample(quantities, 2)
            both = [r for r in self.rooms_with(q1.key) if r in self.rooms_with(q2.key)]
            others = self.rooms_with(q2.key)
            if not both or len(others) < 2:
                continue
            room_a = rng.choice(both)
            room_b = rng.choice([r for r in others if r.iri != room_a.iri])
            picked = self.pick_window(
                rng, [self._own(room_a, q1), self._own(room_a, q2), self._own(room_b, q2)]
            )
            if picked is None:
                continue
            day, t1, t2 = picked
            start, end = to_utc(day, t1, self.tz), to_utc(day, t2, self.tz)
            n = len(out)
            first = self.phrase(
                "window_stat",
                n,
                stat=STAT_WORDS["mean"][n % 3],
                q=q1.nouns[n % 3],
                place=room_a.name,
                t1=fmt_time(t1, n),
                t2=fmt_time(t2, n),
                date=fmt_date(day, n),
            )
            second = self.phrase("followup_second", n, q2=q2.nouns[0])
            third = self.phrase("followup_third", n, place_b=room_b.name)
            keys = []
            for room, quantity in ((room_a, q1), (room_a, q2), (room_b, q2)):
                cands = self.candidates(room, quantity.key, start, end)
                keys.append(
                    {
                        "kind": "number",
                        "quantity": quantity.key,
                        "stat": "mean",
                        "candidates": cands,
                        "ambiguous": self.note_ambiguity(room, quantity, cands, "mean"),
                        "place_tokens": self.tokens(room_a, room_b),
                        "day": day.isoformat(),
                    }
                )
            meta = {"a": room_a.name, "b": room_b.name, "day": day.isoformat(), "t1": t1, "t2": t2}
            out.append(self._item("followup", n, [first, second, third], keys, meta))
        return out

    # -- assembly ------------------------------------------------------------------------

    def situation(self, klass: str) -> str:
        """Which of the study's situations a class stands for."""
        return SITUATION[klass]

    def _item(
        self, klass: str, index: int, turns: List[str], keys: List[Dict], meta: Dict[str, Any]
    ) -> Tuple[Dict, Dict]:
        qid = f"{'D' if self.half == 'dev' else 'S'}{self.prefix}-{klass}-{index + 1:02d}"
        question = {"qid": qid, "klass": klass, "situation": self.situation(klass), "turns": turns}
        key = {"qid": qid, "klass": klass, "turns": keys, "meta": meta}
        return question, key

    def build(self) -> List[Tuple[Dict, Dict]]:
        """Every instance of this half, class by class."""
        items: List[Tuple[Dict, Dict]] = []
        for make in (
            self.gen_latest,
            self.gen_window_stat,
            self.gen_compare_two,
            self.gen_counts,
            self.gen_register_dates,
            self.gen_amenity_on_floor,
            self.gen_combine,
            self.gen_absent,
            self.gen_followup,
        ):
            items.extend(make())
        return items


def phrasings_file(half: str, part: str = "a") -> Path:
    """The wordings of one half. The sealed half's are outside the repository."""
    source = DEV_PHRASINGS if half == "dev" else SEALED_PHRASINGS
    return (
        source if part == "a" else source.with_name(source.name.replace("phrasings", "phrasings_b"))
    )


def write_half(
    building: Building,
    half: str,
    seed: str,
    phrasings: Dict[str, List[str]],
    force: bool = False,
    part: str = "a",
) -> Optional[Path]:
    """Generate one half and write its three files; returns the folder, or None if it exists.

    A half is drawn once. Runs are only comparable when they answered the same questions, so
    an existing half is left alone unless ``force`` is given.
    """
    folder = half_folder(building.building_id, half, part)
    if (folder / "questions.jsonl").is_file() and not force:
        return None
    if part == "a":
        gen, targets = Generator(building, half, seed, phrasings), TARGETS
    else:
        from .part_b import TARGETS_B, GeneratorB

        gen, targets = GeneratorB(building, half, seed, phrasings), TARGETS_B
    items = gen.build()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "questions.jsonl").open("w", encoding="utf-8", newline="\n") as fq, (
        folder / "keys.jsonl"
    ).open("w", encoding="utf-8", newline="\n") as fk:
        for question, key in items:
            fq.write(json.dumps(question, ensure_ascii=False) + "\n")
            fk.write(json.dumps(key, ensure_ascii=False) + "\n")
    per_class = Counter(q["klass"] for q, _ in items)
    manifest = {
        "building": building.building_id,
        "part": part,
        "half": half,
        "seed": seed,
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "timezone": building.timezone,
        "instances": dict(sorted(per_class.items())),
        "asks": sum(len(q["turns"]) for q, _ in items),
        "short_of_target": {
            k: f"{per_class.get(k, 0)} of {n}"
            for k, n in targets.items()
            if per_class.get(k, 0) < n
        },
        "rooms_seen": len(gen.rooms),
        "rooms_with_series": sum(1 for r in gen.rooms if r.series),
        "skips": dict(gen.skips),
        "data_faults": gen.faults,
        "phrasings_sha": hashlib.sha256(
            json.dumps(phrasings, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16],
    }
    (folder / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return folder


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command line entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--part", choices=("a", "b"), default="a")
    ap.add_argument("--half", choices=("dev", "sealed", "both"), default="both")
    ap.add_argument("--seed", default="2026-12-24")
    ap.add_argument("--graph-url", default="http://127.0.0.1:7200")
    ap.add_argument("--db-host", default="127.0.0.1")
    ap.add_argument(
        "--force",
        action="store_true",
        help="redraw a half that already exists; its earlier runs stop being comparable",
    )
    args = ap.parse_args(argv)

    building = Building.active(graph_url=args.graph_url, db_host=args.db_host)
    halves = ("dev", "sealed") if args.half == "both" else (args.half,)
    for half in halves:
        source = phrasings_file(half, args.part)
        if not source.is_file():
            print(f"{half}: phrasings file missing at {source}", file=sys.stderr)
            return 2
        phrasings = {
            k: v for k, v in json.loads(source.read_text(encoding="utf-8")).items() if k[:1] != "_"
        }
        folder = write_half(building, half, args.seed, phrasings, force=args.force, part=args.part)
        if folder is None:
            print(
                f"{building.building_id} {half}: already drawn; left as it is (use --force to redraw)"
            )
            continue
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        print(
            f"{building.building_id} {half}: {sum(manifest['instances'].values())} instances, "
            f"{manifest['asks']} asks -> {folder}"
        )
        print("  per class:", manifest["instances"])
        if manifest["short_of_target"]:
            print("  short of target:", manifest["short_of_target"])
        if manifest["skips"]:
            print("  skips:", manifest["skips"])
        print(
            f"  data faults (a place with several disagreeing series): {len(manifest['data_faults'])}"
        )
    building.stores.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
