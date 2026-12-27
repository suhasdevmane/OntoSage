"""Part B of the keyed benchmark: the shapes part A never asked.

    python -m scripts.keyed_bench.generate --part b --half dev

Part A (24 December 2026) reads one value, compares two, counts a register or finds a date. The
study's traffic went elsewhere for half of its wrong refusals and most of its unsupported
answers, and 29% of the 4,060-question bank opens with "which": its answer is a list. Counted in
the bank before anything here was written (25 December): events 5.6%, timetable 5.6%, ranking
4.6%, "where is" 4.7%, who to contact 1.3%. Shapes under 0.5% (a share of a period above a limit,
against the period before, how to) are left out or kept to a token.

A question over a whole floor cannot keep the two halves' rooms apart, so those are split by
floor and quantity instead; everything else is split by entity, as in part A.

Nothing here names a building, a room or a store.
"""

from __future__ import annotations

import json
import random
import re
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .building import EXPLICIT, local_name
from .generate import (
    _DATED_STATUSES,
    _UNCOUNTABLE_ENDINGS,
    MIN_ROWS,
    WINDOWS,
    Generator,
    Room,
    camel_words,
    contest_date_key,
    fmt_date,
    fmt_number,
    fmt_time,
    linked_record_dates,
    plural,
    to_utc,
    with_article,
)
from .quantities import STAT_WORDS, Quantity

#: Instances per class in each half. A conversation counts once and asks two or three turns.
TARGETS_B: Dict[str, int] = {
    "which_records": 6,
    "which_rooms": 5,
    "rank_rooms": 6,
    "compare_days": 3,
    "events_count": 6,
    "timetable_count": 3,
    "timetable_start": 3,
    "timetable_what": 3,
    "where_is": 5,
    "who_contact": 4,
    "no_such_thing": 5,
    "talk_day_before": 3,
    "talk_register": 3,
    "talk_correction": 3,
    "talk_floors": 3,
}

SITUATION_B = {
    "which_rooms": "S4",
    "rank_rooms": "S4",
    "compare_days": "S4",
    "talk_day_before": "S4",
    "no_such_thing": "S3",
}

#: Event types a person would count, and how the question says that one happened.
EVENT_WORDS: Dict[str, Tuple[str, str]] = {
    "booking": ("room bookings", "started"),
    "workorder": ("maintenance work orders", "were raised"),
    "asset_outage": ("equipment outages", "began"),
}

#: Things most buildings do not have, with the fragment that must appear nowhere in the graph.
ABSENT_FACILITIES = (
    ("swimming pool", "pool"),
    ("sauna", "sauna"),
    ("bowling alley", "bowling"),
    ("cinema", "cinema"),
    ("pharmacy", "pharmac"),
    ("ice rink", "ice rink"),
    ("barber shop", "barber"),
    ("squash court", "squash"),
)
ABSENT_ASSETS = (
    ("wind turbine", "turbine"),
    ("escalator", "escalator"),
    ("biomass boiler", "biomass"),
    ("borehole pump", "borehole"),
    ("ground source heat pump", "ground source"),
    ("pneumatic tube system", "pneumatic"),
)

#: Record fields that say how a row was filed. Nobody asks which records have one.
_FILING_FIELDS = re.compile(
    r"^(recordOwner|owningAuthority|recordVersion|recordId|derivedFromDocument|liftedByMapping|"
    r"retrievedAt|evidenceReference|label|comment|note)$"
)
#: The generator of the synthetic event log names a room by this rule. Written out here, not
#: imported, so that a change on OntoSage's side shows up as a disagreement.
_EVENT_NS = uuid.UUID("6f4c2e1a-9b3d-5f7a-8c21-0d1e2f3a4b5c")


def day_cues(day: date) -> List[str]:
    """The ways an answer may name a day."""
    forms = [fmt_date(day, i) for i in range(4)]
    month = day.strftime("%B")
    forms += [f"{day.day} {month}", f"{day.day} {month[:3]}", f"{month} {day.day}"]
    return forms


class GeneratorB(Generator):
    """Writes one half of part B, over the same discovery as part A."""

    prefix = "B"

    def _records(self) -> Tuple[Dict[str, Dict[str, Any]], Counter]:
        """Part A's reading of the registers, made once: five classes here use it."""
        if not hasattr(self, "_records_read"):
            self._records_read = super()._records()
        return self._records_read

    def situation(self, klass: str) -> str:
        """Which of the study's situations a class stands for; most ask for one held fact."""
        return SITUATION_B.get(klass, "S1")

    # -- lists ---------------------------------------------------------------------------

    def _record_fields(self) -> Dict[str, Dict[str, Any]]:
        """Every record: its own class, label, and every short literal it holds."""
        if hasattr(self, "_fields_read"):
            return self._fields_read
        records, _ = self._records()
        out: Dict[str, Dict[str, Any]] = {
            iri: {"cls": rec["cls"], "label": rec["label"].strip(), "fields": defaultdict(set)}
            for iri, rec in records.items()
        }
        values = " ".join(f"<{iri}>" for iri in self._record_class_iris())
        if not values:
            return {}
        for row in self.b.graph.select(
            f"""SELECT DISTINCT ?s ?p ?o {EXPLICIT} WHERE {{ VALUES ?cls {{ {values} }} ?s a ?cls ;
              ?p ?o . FILTER(isLiteral(?o)) FILTER(STRLEN(STR(?o)) < 40) }}"""
        ):
            if row["s"] in out:
                out[row["s"]]["fields"][local_name(row["p"])].add(row["o"].strip())
        self._fields_read = out
        return out

    def gen_which_records(self) -> List[Tuple[Dict, Dict]]:
        """Which rows of a register hold one value: two to six of them, each with its own name."""
        records = self._record_fields()
        sizes = Counter(r["cls"] for r in records.values())
        by_class: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for rec in records.values():
            by_class[rec["cls"]].append(rec)
        pool = []
        for cls in self._countable_classes(sizes):
            rows = by_class[cls]
            labels = [r["label"].lower() for r in rows]
            if not self.mine("class:" + cls) or len(set(labels)) != len(rows):
                continue
            if any(not re.fullmatch(r"[A-Za-z0-9][\w &'/().,:+-]{4,70}", r["label"]) for r in rows):
                continue
            values: Dict[Tuple[str, str], List[str]] = defaultdict(list)
            anywhere: Counter = Counter()
            for r in rows:
                for prop, held in r["fields"].items():
                    for value in held:
                        values[(prop, value)].append(r["label"])
                for value in {v for held in r["fields"].values() for v in held}:
                    anywhere[value] += 1
            for (prop, value), names in sorted(values.items()):
                if _FILING_FIELDS.match(prop) or value in _DATED_STATUSES:
                    continue
                if not re.fullmatch(r"[a-z][a-z_ -]{2,28}", value) or not 2 <= len(names) <= 6:
                    continue
                if len(names) == len(rows) or anywhere[value] != len(names):
                    continue  # another field holds the same word: two readings of the question
                others = [r["label"] for r in rows if r["label"] not in names]
                if any(
                    n.lower() in o.lower() or o.lower() in n.lower() for n in names for o in others
                ):
                    continue  # one name inside another cannot be told apart in prose
                pool.append((cls, prop, value, sorted(names), sorted(others)))
        rng = self.rng("which_records")
        rng.shuffle(pool)
        out: List[Tuple[Dict, Dict]] = []
        used: set = set()
        for cls, prop, value, names, others in pool:
            if cls in used or len(out) >= TARGETS_B["which_records"]:
                continue
            used.add(cls)
            text = self.phrase(
                "which_records",
                len(out),
                records=plural(camel_words(cls)),
                field=camel_words(prop).replace("record status", "status"),
                value=value.replace("_", " "),
            )
            key = {"kind": "list", "items": [[n] for n in names], "others": [[o] for o in others]}
            meta = {"class": cls, "field": prop, "value": value}
            out.append(self._item("which_records", len(out), [text], [key], meta))
        return out

    # -- a whole floor -------------------------------------------------------------------

    def _floor_figures(
        self, rooms: Sequence[Room], quantity: Quantity, start: datetime, end: datetime
    ) -> List[Tuple[Room, float, float]]:
        """Each room with the lowest and highest mean any of its series gives.

        Nothing when one room holds impossible values: a room missing from the key would make a
        right answer wrong.
        """
        if any(self.impossible(room, quantity.key, start, end) for room in rooms):
            return []
        out = []
        for room in rooms:
            means = [c["mean"] for c in self.candidates(room, quantity.key, start, end)]
            if means:
                out.append((room, min(means), max(means)))
        return out

    def _floors_measuring(self) -> List[Tuple[int, Quantity, List[Room]]]:
        """Floors of this half on which at least four rooms measure a quantity."""
        out = []
        for quantity in self.quantities():
            if "mean" not in quantity.stats:
                continue
            for floor in self.floors:
                if not self.mine(f"floor:{floor}:{quantity.key}"):
                    continue
                rooms = [r for r in self.rooms if r.floor == floor and r.series.get(quantity.key)]
                if len(rooms) >= 4:
                    out.append((floor, quantity, rooms))
        return out

    def _floor_window(
        self, rng: random.Random, rooms: Sequence[Room], quantity: Quantity
    ) -> Optional[Tuple[date, str, str]]:
        own = [r for r in rooms if any(s.role == "room" for s in r.series[quantity.key])]
        if not own:
            return None
        return self.pick_window(rng, [self._own(rng.choice(own), quantity)])

    def _fill(self, klass: str, i: int, quantity: Quantity, picked: Any, **slots: Any) -> str:
        day, t1, t2 = picked
        return self.phrase(
            klass,
            i,
            q=quantity.nouns[i % 3],
            t1=fmt_time(t1, i),
            t2=fmt_time(t2, i),
            date=fmt_date(day, i),
            **slots,
        )

    def gen_rank_rooms(self) -> List[Tuple[Dict, Dict]]:
        """The one room of a floor with the highest, or lowest, average."""
        rng, out = self.rng("rank_rooms"), []
        floors = self._floors_measuring()
        rng.shuffle(floors)
        for i in range(TARGETS_B["rank_rooms"] * 5):
            if len(out) >= TARGETS_B["rank_rooms"] or not floors:
                break
            floor, quantity, rooms = floors[i % len(floors)]
            picked = self._floor_window(rng, rooms, quantity)
            if picked is None:
                continue
            day, t1, t2 = picked
            start, end = to_utc(day, t1, self.tz), to_utc(day, t2, self.tz)
            figures = self._floor_figures(rooms, quantity, start, end)
            highest = len(out) % 2 == 0
            gap = quantity.abs_tol * 2
            if highest:
                figures.sort(key=lambda f: -f[1])
                clear = len(figures) > 2 and figures[0][1] > max(f[2] for f in figures[1:]) + gap
            else:
                figures.sort(key=lambda f: f[2])
                clear = len(figures) > 2 and figures[0][2] < min(f[1] for f in figures[1:]) - gap
            if not clear:
                self.skips["rank_rooms: no room clearly first for every series"] += 1
                continue
            winner = figures[0]
            text = self._fill(
                "rank_rooms",
                len(out),
                quantity,
                picked,
                floor=f"floor {floor}",
                order="highest" if highest else "lowest",
            )
            key = {
                "kind": "pick",
                "quantity": quantity.key,
                "winner": [winner[0].name, winner[0].code],
                "values": [winner[1], winner[2]],
                "others": [[f[0].name, f[0].code] for f in figures[1:]],
            }
            meta = {
                "floor": floor,
                "day": day.isoformat(),
                "t1": t1,
                "t2": t2,
                "rooms": len(figures),
            }
            out.append(self._item("rank_rooms", len(out), [text], [key], meta))
        return out

    def gen_which_rooms(self) -> List[Tuple[Dict, Dict]]:
        """The rooms of a floor whose average was above a limit: one to six of them."""
        rng, out = self.rng("which_rooms"), []
        floors = self._floors_measuring()
        rng.shuffle(floors)
        for i in range(TARGETS_B["which_rooms"] * 5):
            if len(out) >= TARGETS_B["which_rooms"] or not floors:
                break
            floor, quantity, rooms = floors[i % len(floors)]
            picked = self._floor_window(rng, rooms, quantity)
            if picked is None:
                continue
            day, t1, t2 = picked
            start, end = to_utc(day, t1, self.tz), to_utc(day, t2, self.tz)
            figures = sorted(self._floor_figures(rooms, quantity, start, end), key=lambda f: -f[1])
            step, margin = quantity.thr_step, quantity.abs_tol * 2
            choices = []
            for n in range(1, min(6, len(figures) - 1) + 1):
                low, high = min(f[1] for f in figures[:n]), max(f[2] for f in figures[n:])
                thr = round(((low + high) / 2) / step) * step
                if high + margin < thr < low - margin and thr > 0:
                    choices.append((n, thr))
            if not choices:
                self.skips["which_rooms: no limit that splits the floor cleanly"] += 1
                continue
            n, thr = rng.choice(choices)
            text = self._fill(
                "which_rooms",
                len(out),
                quantity,
                picked,
                floor=f"floor {floor}",
                thr=fmt_number(thr),
                unit=quantity.unit,
            )
            key = {
                "kind": "list",
                "items": [[f[0].name, f[0].code] for f in figures[:n]],
                "others": [[f[0].name, f[0].code] for f in figures[n:]],
            }
            meta = {"floor": floor, "day": day.isoformat(), "t1": t1, "t2": t2, "limit": thr}
            out.append(self._item("which_rooms", len(out), [text], [key], meta))
        return out

    # -- two days ------------------------------------------------------------------------

    def _two_days(
        self, rng: random.Random, room: Room, quantity: Quantity, adjacent: bool
    ) -> Optional[Dict[str, Any]]:
        """Two days and one window in which a room's every series agrees which was higher."""
        days = self.days(self._own(room, quantity))
        held = set(days)
        pairs = (
            [(d, d - timedelta(days=1)) for d in days if d - timedelta(days=1) in held]
            if adjacent
            else [tuple(rng.sample(days, 2)) for _ in range(12) if len(days) >= 2]
        )
        rng.shuffle(pairs)
        for first, second in pairs[:12]:
            if first == second:
                continue
            t1, t2 = rng.choice(WINDOWS)
            sides = [
                self.candidates(room, quantity.key, to_utc(d, t1, self.tz), to_utc(d, t2, self.tz))
                for d in (first, second)
            ]
            later = {c["point"]: c["mean"] for c in sides[1]}
            diffs = [c["mean"] - later[c["point"]] for c in sides[0] if c["point"] in later]
            gap = quantity.abs_tol * 3
            if diffs and (all(d > gap for d in diffs) or all(d < -gap for d in diffs)):
                return {
                    "days": (first, second),
                    "window": (t1, t2),
                    "sides": sides,
                    "winner": "a" if diffs[0] > 0 else "b",
                }
        return None

    def _day_choice(self, quantity: Quantity, room: Room, found: Dict[str, Any]) -> Dict[str, Any]:
        first, second = found["days"]
        return {
            "kind": "choice",
            "quantity": quantity.key,
            "winner": found["winner"],
            "options": {
                "a": {"cues": day_cues(first), "values": [c["mean"] for c in found["sides"][0]]},
                "b": {"cues": day_cues(second), "values": [c["mean"] for c in found["sides"][1]]},
            },
            "place_tokens": self.tokens(room),
        }

    def gen_compare_days(self) -> List[Tuple[Dict, Dict]]:
        """One room, one time of day, two dates."""
        rng, out = self.rng("compare_days"), []
        quantities = [q for q in self.quantities() if "mean" in q.stats]
        for i in range(TARGETS_B["compare_days"] * 6):
            if len(out) >= TARGETS_B["compare_days"] or not quantities:
                break
            quantity = quantities[i % len(quantities)]
            room = rng.choice(self.rooms_with(quantity.key))
            found = self._two_days(rng, room, quantity, adjacent=False)
            if found is None:
                self.skips["compare_days: no two days clearly apart"] += 1
                continue
            t1, t2 = found["window"]
            n = len(out)
            text = self.phrase(
                "compare_days",
                n,
                q=quantity.nouns[i % 3],
                place=room.name,
                t1=fmt_time(t1, n),
                t2=fmt_time(t2, n),
                date_a=fmt_date(found["days"][0], 0),
                date_b=fmt_date(found["days"][1], 0),
            )
            meta = {"place": room.name, "days": [d.isoformat() for d in found["days"]]}
            key = self._day_choice(quantity, room, found)
            out.append(self._item("compare_days", n, [text], [key], meta))
        return out

    # -- the live log --------------------------------------------------------------------

    def _event_store(self) -> Optional[Tuple[Any, str]]:
        """A connection to the building's event log and its table, or None when it has none."""
        for entry in self.b.stores._registry.values():
            if isinstance(entry, dict) and str(entry.get("type")) == "mysql_events":
                from .building import _expand

                resolved = {k: _expand(v, self.b.env) for k, v in entry.items()}
                return self.b.stores._conn(resolved), str(resolved.get("table") or "events")
        return None

    def _events(
        self, kind: str, start: datetime, end: datetime, subject: str = ""
    ) -> List[Tuple[datetime, str]]:
        store = self._event_store()
        if store is None:
            return []
        conn, table = store
        sql = (
            f"SELECT start_dt, subject_uuid FROM `{table}` "  # nosec B608 - registry name
            "WHERE event_type=%s AND start_dt >= %s AND start_dt < %s"
        )
        params: Tuple[Any, ...] = (kind, start, end)
        if subject:
            sql += " AND subject_uuid=%s"
            params += (subject,)
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return [(r[0], r[1]) for r in cur.fetchall()]

    def _event_days(self, kind: str) -> List[date]:
        """Days in the past on which the log holds something of a kind, gaps left out."""
        store = self._event_store()
        if store is None:
            return []
        conn, table = store
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT DATE(start_dt) d, COUNT(*) FROM `{table}` "  # nosec B608
                "WHERE event_type=%s GROUP BY d ORDER BY d",
                (kind,),
            )
            return [r[0] for r in cur.fetchall() if r[0] < self.today - timedelta(days=3)]

    def _register_dates_in(self, words: str, first: date, last: date) -> int:
        """Rows of a like-named REGISTER dated inside the period: a second, rival count."""
        records, _ = self._records()
        wanted = {re.sub(r"s$", "", w) for w in words.split()}
        dates: Counter = Counter()
        for iri, rec in records.items():
            if set(camel_words(rec["cls"]).split()) & wanted:
                dates[iri] = 0
        if not dates:
            return 0
        fields = self._record_fields()
        return sum(
            1
            for iri in dates
            if any(
                first.isoformat() <= value[:10] <= last.isoformat()
                for prop, held in fields[iri]["fields"].items()
                if re.match(r"effective|completedDate", prop)
                for value in held
            )
        )

    def gen_events_count(self) -> List[Tuple[Dict, Dict]]:
        """How many of one kind of event began on a day, in a week, or in one room."""
        out: List[Tuple[Dict, Dict]] = []
        if self._event_store() is None:
            self.skips["events_count: the building has no event log"] += 1
            return out
        rng = self.rng("events_count")
        plans = [
            ("booking", "day"), ("workorder", "week"), ("booking", "room_day"),
            ("asset_outage", "week"), ("booking", "day"), ("workorder", "week"),
        ]  # fmt: skip
        for kind, shape in plans:
            words, verb = EVENT_WORDS[kind]
            days = [d for d in self._event_days(kind) if self.mine(f"event:{kind}:{d}")]
            rng.shuffle(days)
            for day in days[:25]:
                last = day + timedelta(days=6) if shape == "week" else day
                if last >= self.today - timedelta(days=2):
                    continue
                start = to_utc(day, "00:00", self.tz)
                end = to_utc(last + timedelta(days=1), "00:00", self.tz)
                rows = self._events(kind, start, end)
                utc = self._events(
                    kind,
                    datetime(day.year, day.month, day.day),
                    datetime(last.year, last.month, last.day) + timedelta(days=1),
                )
                if len(rows) != len(utc) or not rows:
                    continue  # local days and UTC days disagree: two defensible counts
                room_name = ""
                if shape == "room_day":
                    names = {
                        str(
                            uuid.uuid5(
                                _EVENT_NS,
                                f"{self.b.building_id}:evt_subject:{local_name(r.iri)}",
                            )
                        ): r.name
                        for r in self.rooms
                        if self.mine(r.iri)
                    }
                    per_room = Counter(s for _, s in rows if s in names)
                    several = sorted(s for s, n in per_room.items() if n >= 2)
                    if not several:
                        continue
                    subject = rng.choice(several)
                    room_name, value = names[subject], per_room[subject]
                else:
                    value = len(rows)
                if self._register_dates_in(words, day, last):
                    self.skips["events_count: a register dates the same kind of thing then"] += 1
                    continue
                n = len(out)
                klass = "events_in_room" if room_name else "events_count"
                when = (
                    f"on {fmt_date(day, n)}"
                    if last == day
                    else f"between {fmt_date(day, 0)} and {fmt_date(last, 0)} inclusive"
                )
                text = self.phrase(klass, n, events=words, verb=verb, when=when, place=room_name)
                key = {
                    "kind": "integer",
                    "value": value,
                    "noun": words,
                    "place_tokens": [c for c in self.all_room_codes if room_name.endswith(c)],
                }
                meta = {"event": kind, "from": day.isoformat(), "to": last.isoformat()}
                out.append(self._item("events_count", n, [text], [key], meta))
                break
        return out

    # -- the timetable -------------------------------------------------------------------

    def _sessions(self) -> Tuple[str, Dict[Tuple[str, str], List[Dict[str, str]]]]:
        """Dated, timed, placed records: the class, and its rows by (room, date)."""
        rows = self.b.graph.select(
            f"""SELECT DISTINCT ?s ?cls ?label ?day ?from ?room ?status {EXPLICIT} WHERE {{
              ?s a ?cls ; rdfs:label ?label ; ?pd ?day ; ?pf ?from ; ?pr ?room .
              FILTER(STRENDS(STR(?pd), "effectiveDate")) FILTER(STRENDS(STR(?pf), "startsAt"))
              FILTER(STRENDS(STR(?pr), "locatedInSpace")) FILTER(!STRENDS(STR(?cls), "NamedIndividual"))
              OPTIONAL {{ ?s ?ps ?status . FILTER(STRENDS(STR(?ps), "recordStatus")) }} }}"""
        )
        sizes = Counter(r["cls"] for r in rows)
        if not sizes:
            return "", {}
        cls = sizes.most_common(1)[0][0]
        held: Dict[Tuple[str, str], List[Dict[str, str]]] = defaultdict(list)
        for r in rows:
            if r["cls"] == cls and re.fullmatch(r"\d{2}:\d{2}", r["from"][:5]):
                held[(r["room"], r["day"][:10])].append(r)
        return local_name(cls), held

    def gen_timetable(self) -> List[Tuple[Dict, Dict]]:
        """What is timetabled in a room on a day: how many, from when, and which."""
        cls, held = self._sessions()
        out: List[Tuple[Dict, Dict]] = []
        if not held:
            self.skips["timetable: no register holds dated, timed sessions"] += 1
            return out
        rooms = {r.iri: r for r in self.rooms if self.mine(r.iri)}
        noun = plural(camel_words(cls))
        for klass in ("timetable_count", "timetable_start", "timetable_what"):
            pool = []
            for (room, day), rows in sorted(held.items()):
                names = [r["label"].strip() for r in rows]
                if room not in rooms or not 2 <= len(rows) <= 6:
                    continue
                if any(re.search("cancel|withdrawn", r.get("status", "")) for r in rows):
                    continue
                if klass == "timetable_what" and len(set(names)) != len(names):
                    continue
                pool.append((room, date.fromisoformat(day), rows))
            rng = self.rng(klass)
            rng.shuffle(pool)
            used: set = set()
            for room, day, rows in pool:
                made = len([1 for q, _ in out if q["klass"] == klass])
                if made >= TARGETS_B[klass]:
                    break
                if room in used and len(used) < 3:
                    continue
                used.add(room)
                text = self.phrase(
                    klass, made, records=noun, place=rooms[room].name, date=fmt_date(day, made)
                )
                if klass == "timetable_count":
                    key: Dict[str, Any] = {
                        "kind": "integer",
                        "value": len(rows),
                        "noun": noun,
                        "place_tokens": self.tokens(rooms[room]),
                    }
                elif klass == "timetable_start":
                    first = min(r["from"][:5] for r in rows)
                    key = {"kind": "time", "value": first}
                else:
                    names_here = sorted({r["label"].strip() for r in rows})
                    elsewhere = {
                        r["label"].strip()
                        for (other, _), rs in held.items()
                        if other == room
                        for r in rs
                    }
                    others = [
                        x
                        for x in sorted(elsewhere - set(names_here))
                        if not any(
                            x.lower() in n.lower() or n.lower() in x.lower() for n in names_here
                        )
                    ]
                    key = {
                        "kind": "list",
                        "items": [[n] for n in names_here],
                        "others": [[o] for o in others],
                    }
                meta = {"place": rooms[room].name, "day": day.isoformat()}
                out.append(self._item(klass, made, [text], [key], meta))
        return out

    # -- where and who -------------------------------------------------------------------

    def _amenities(self) -> Dict[str, List[Dict[str, Any]]]:
        """Amenities by their most specific class, with floor and location words."""
        rows = self.b.graph.select(
            f"""SELECT ?a ?cls ?floor ?loc {EXPLICIT} WHERE {{ ?a a ?am ; a ?cls .
              FILTER(REGEX(STR(?am), "[#/]Amenity$"))
              OPTIONAL {{ ?a ?p ?floor . FILTER(REGEX(STR(?p), "[#/]onFloor$")) }}
              OPTIONAL {{ ?a ?q ?loc . FILTER(REGEX(STR(?q), "[#/]locationText$")) }} }}"""
        )
        names: Dict[str, set] = defaultdict(set)
        facts: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            cls = local_name(r["cls"])
            if cls not in ("NamedIndividual", "Amenity"):
                names[r["a"]].add(cls)
            number = re.search(r"\d+", local_name(r.get("floor", "")))
            facts[r["a"]] = {
                "floor": int(number.group(0)) if number else None,
                "location": r.get("loc", ""),
            }
        sizes: Counter = Counter()
        for held in names.values():
            sizes.update(held)
        out: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for iri, held in sorted(names.items()):
            out[min(held, key=lambda n: (sizes[n], n))].append(facts[iri])
        return out

    def gen_where_is(self) -> List[Tuple[Dict, Dict]]:
        """Where a facility is. Its floor, or the words its location is described with."""
        pool = []
        for cls, held in sorted(self._amenities().items()):
            noun = camel_words(cls)
            if not self.mine("where:" + cls) or noun.endswith(_UNCOUNTABLE_ENDINGS):
                continue
            if not all(a["floor"] is not None or a["location"] for a in held):
                continue
            if {a["floor"] for a in held} >= set(self.floors):
                continue  # on every floor: any floor an answer names is right
            pool.append((cls, noun, held))
        self.rng("where_is").shuffle(pool)
        out: List[Tuple[Dict, Dict]] = []
        for i, (cls, noun, held) in enumerate(pool[: TARGETS_B["where_is"]]):
            text = self.phrase("where_is", i, a_thing=with_article(noun))
            skip = set(re.findall(r"[a-z]+", noun)) | {
                "floor", "room", "level", "the", "with", "from", "side", "building", "open", "near",
                "end", "one", "other", "outside", "directly", "main",
            }  # fmt: skip
            key = {
                "kind": "place",
                "floors": sorted({a["floor"] for a in held if a["floor"] is not None}),
                "all_floors": self.floors,
                "words": [
                    sorted(set(re.findall(r"[a-z]{4,}", a["location"].lower())) - skip)
                    for a in held
                    if a["location"]
                ],
            }
            out.append(self._item("where_is", i, [text], [key], {"class": cls, "held": len(held)}))
        return out

    def gen_who_contact(self) -> List[Tuple[Dict, Dict]]:
        """Who to contact about a topic the building describes."""
        rows = self.b.graph.select(
            f"""SELECT ?s ?label ?phone ?email ?who {EXPLICIT} WHERE {{ ?s a ?k ; rdfs:label ?label .
              FILTER(REGEX(STR(?k), "[#/]KnowledgeTopic$"))
              OPTIONAL {{ ?s ?p1 ?phone . FILTER(REGEX(STR(?p1), "[#/]contactPhone$")) }}
              OPTIONAL {{ ?s ?p2 ?email . FILTER(REGEX(STR(?p2), "[#/]contactEmail$")) }}
              OPTIONAL {{ ?s ?p3 ?who . FILTER(REGEX(STR(?p3), "[#/]reportTo$")) }} }}"""
        )
        topics: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            topic = topics.setdefault(
                r["s"], {"label": r["label"], "phones": set(), "emails": set(), "who": set()}
            )
            told = " ".join(r.get(k, "") for k in ("phone", "email", "who"))
            topic["phones"] |= {
                re.sub(r"\D", "", x) for x in re.findall(r"\+?\d[\d ()-]{7,}\d", told)
            }
            topic["emails"] |= {
                x.lower() for x in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", told)
            }
            if r.get("who"):
                topic["who"].add(re.split(r"\s*[(;/]", r["who"])[0].strip())
        pool = []
        for iri, t in sorted(topics.items()):
            name = re.split(r"\s+/\s+|\s*\(", t["label"])[0].strip()
            if not (t["phones"] or t["emails"]) or not self.mine("topic:" + iri):
                continue
            if re.search(r"contact|\d", name, re.I):
                continue
            pool.append((iri, name[:1].lower() + name[1:], t))
        self.rng("who_contact").shuffle(pool)
        out: List[Tuple[Dict, Dict]] = []
        for i, (iri, name, t) in enumerate(pool[: TARGETS_B["who_contact"]]):
            text = self.phrase("who_contact", i, topic=name)
            key = {"kind": "contact", **{k: sorted(t[k]) for k in ("phones", "emails", "who")}}
            out.append(self._item("who_contact", i, [text], [key], {"topic": local_name(iri)}))
        return out

    # -- nothing held --------------------------------------------------------------------

    def gen_no_such_thing(self) -> List[Tuple[Dict, Dict]]:
        """A facility, or an asset, the building's files never mention."""
        rows = self.b.graph.select(
            f"""SELECT DISTINCT ?t {EXPLICIT} WHERE {{ {{ ?s a ?c . BIND(STR(?c) AS ?t) }} UNION
              {{ ?s ?p ?o . FILTER(isLiteral(?o)) FILTER(REGEX(STR(?p),
                "[#/](label|layTerms|answerText|locationText|note|comment)$")) BIND(STR(?o) AS ?t) }} }}"""
        )
        said = " ".join(r["t"].lower() for r in rows)
        halves = []
        for klass, source in (("no_facility", ABSENT_FACILITIES), ("no_asset", ABSENT_ASSETS)):
            usable = [w for w, fragment in source if fragment not in said]
            # Half of the usable words each, in order: a hash split could leave a half with none.
            halves.append((klass, usable[0 if self.half == "dev" else 1 :: 2]))
        out: List[Tuple[Dict, Dict]] = []
        for i in range(TARGETS_B["no_such_thing"]):
            klass, words = halves[i % 2]
            if not words:
                continue
            word = words.pop(0)
            text = self.phrase(klass, i, thing=word, a_thing=with_article(word))
            key = {"kind": "absent", "reason": "no_such_thing", "word": word, "asks": klass}
            out.append(self._item("no_such_thing", len(out), [text], [key], {"word": word}))
        return out

    # -- conversations -------------------------------------------------------------------

    def _mean_key(self, room: Room, quantity: Quantity, cands: List[Dict], stat: str, day: date):
        return {
            "kind": "number",
            "quantity": quantity.key,
            "stat": stat,
            "candidates": cands,
            "ambiguous": self.note_ambiguity(room, quantity, cands, stat),
            "place_tokens": self.tokens(room),
            "day": day.isoformat(),
        }

    def _first_turn(self, n: int, quantity: Quantity, room: Room, day: date, t1: str, t2: str):
        return self.phrase(
            "talk_first",
            n,
            stat=STAT_WORDS["mean"][n % 3],
            q=quantity.nouns[n % 3],
            place=room.name,
            t1=fmt_time(t1, n),
            t2=fmt_time(t2, n),
            date=fmt_date(day, n),
        )

    def gen_talk_day_before(self) -> List[Tuple[Dict, Dict]]:
        """A value, the same the day before, and which of the two was higher."""
        rng, out = self.rng("talk_day_before"), []
        quantities = [q for q in self.quantities() if "mean" in q.stats]
        for i in range(TARGETS_B["talk_day_before"] * 6):
            n = len(out)
            if n >= TARGETS_B["talk_day_before"] or not quantities:
                break
            quantity = quantities[i % len(quantities)]
            room = rng.choice(self.rooms_with(quantity.key))
            found = self._two_days(rng, room, quantity, adjacent=True)
            if found is None:
                continue
            (day, before), (t1, t2) = found["days"], found["window"]
            turns = [
                self._first_turn(n, quantity, room, day, t1, t2),
                self.phrase("talk_day_before", n),
                self.phrase("talk_which_day", n),
            ]
            keys = [
                self._mean_key(room, quantity, found["sides"][0], "mean", day),
                self._mean_key(room, quantity, found["sides"][1], "mean", before),
                self._day_choice(quantity, room, found),
            ]
            meta = {"place": room.name, "days": [day.isoformat(), before.isoformat()]}
            out.append(self._item("talk_day_before", n, turns, keys, meta))
        return out

    def gen_talk_correction(self) -> List[Tuple[Dict, Dict]]:
        """A value for the wrong room, the right room, then another statistic of it."""
        rng, out = self.rng("talk_correction"), []
        quantities = [q for q in self.quantities() if {"mean", "max"} <= set(q.stats)]
        for i in range(TARGETS_B["talk_correction"] * 6):
            n = len(out)
            if n >= TARGETS_B["talk_correction"] or not quantities:
                break
            quantity = quantities[i % len(quantities)]
            room_a, room_b = rng.sample(self.rooms_with(quantity.key), 2)
            picked = self.pick_window(
                rng, [self._own(room_a, quantity), self._own(room_b, quantity)]
            )
            if picked is None:
                continue
            day, t1, t2 = picked
            start, end = to_utc(day, t1, self.tz), to_utc(day, t2, self.tz)
            a = self.candidates(room_a, quantity.key, start, end)
            b = self.candidates(room_b, quantity.key, start, end)
            turns = [
                self._first_turn(n, quantity, room_a, day, t1, t2),
                self.phrase("talk_correction", n, place_b=room_b.name),
                self.phrase("talk_highest", n),
            ]
            keys = [
                self._mean_key(room_a, quantity, a, "mean", day),
                self._mean_key(room_b, quantity, b, "mean", day),
                self._mean_key(room_b, quantity, b, "max", day),
            ]
            for key in keys:
                key["place_tokens"] = self.tokens(room_a, room_b)
            meta = {"a": room_a.name, "b": room_b.name, "day": day.isoformat()}
            out.append(self._item("talk_correction", n, turns, keys, meta))
        return out

    def gen_talk_register(self) -> List[Tuple[Dict, Dict]]:
        """When a named record was last seen to, then when it is next due."""
        records, _ = self._records()
        uses = Counter(r["label"].strip().lower() for r in records.values() if r["label"])
        pool = []
        for iri, rec in sorted(records.items()):
            label = rec["label"].strip()
            if not self.mine("talk:" + iri) or uses[label.lower()] != 1:
                continue
            if not re.fullmatch(r"[A-Za-z][A-Za-z &'/-]{4,60}", label):
                continue
            last = [(p, v) for p, v in sorted(rec["dates"].items()) if p.startswith("last")]
            due = [
                (p, v)
                for p, v in sorted(rec["dates"].items())
                if re.match(r"^(next|due)", p) and p != "reviewDue"
            ]
            if len(last) == 1 and len(due) == 1 and len(last[0][1]) == 1 and len(due[0][1]) == 1:
                pool.append((iri, rec, last[0], due[0]))
        rng = self.rng("talk_register")
        rng.shuffle(pool)
        out: List[Tuple[Dict, Dict]] = []
        used: set = set()
        for iri, rec, (last, last_on), (due, due_on) in pool:
            n = len(out)
            if n >= TARGETS_B["talk_register"]:
                break
            if rec["cls"] in used:
                continue
            used.add(rec["cls"])
            label = rec["label"].strip()
            label = label if label[:2].isupper() else label[:1].lower() + label[1:]
            done = re.sub(r"^last|On$|Date$", "", last).lower() or "done"
            done = {"test": "tested"}.get(done, done)
            keys = []
            for prop, on in ((last, last_on), (due, due_on)):
                others = sorted({v for p, vs in rec["dates"].items() for v in vs if p != prop})
                key = {
                    "kind": "date",
                    "value": next(iter(on)),
                    "property": prop,
                    "record": local_name(iri),
                    "class": rec["cls"],
                    "other_dates": others,
                }
                contest_date_key(key, linked_record_dates(self.b.graph, key["record"]))
                keys.append(key)
            turns = [
                self.phrase("register_last", n, label=label, done=done),
                self.phrase("talk_next_due", n),
            ]
            meta = {"record": local_name(iri)}
            out.append(self._item("talk_register", n, turns, keys, meta))
        return out

    def gen_talk_floors(self) -> List[Tuple[Dict, Dict]]:
        """Whether a floor has a facility, then the same for another floor."""
        pool = []
        for cls, held in sorted(self._amenities().items()):
            noun = camel_words(cls)
            on = {a["floor"] for a in held if a["floor"] is not None}
            off = [f for f in self.floors if f not in on]
            if noun.endswith(_UNCOUNTABLE_ENDINGS) or not on or not off:
                continue
            if any(a["floor"] is None for a in held) or not self.mine("talk:" + cls):
                continue
            pool.append((cls, noun, sorted(on), off))
        rng = self.rng("talk_floors")
        rng.shuffle(pool)
        out: List[Tuple[Dict, Dict]] = []
        for cls, noun, on, off in pool[: TARGETS_B["talk_floors"]]:
            n = len(out)
            first, second = rng.choice(on), rng.choice(off)
            if n % 2:
                first, second = second, first
            turns = [
                self.phrase(
                    "amenity_on_floor", n, a_amenity=with_article(noun), floor=f"floor {first}"
                ),
                self.phrase("talk_other_floor", n, floor=f"floor {second}"),
            ]
            keys = [
                {"kind": "yesno", "value": f in on, "class": cls, "floor": f}
                for f in (first, second)
            ]
            out.append(self._item("talk_floors", n, turns, keys, {"class": cls}))
        return out

    # -- assembly ------------------------------------------------------------------------

    def build(self) -> List[Tuple[Dict, Dict]]:
        """Every instance of this half of part B, class by class."""
        items: List[Tuple[Dict, Dict]] = []
        for make in (
            self.gen_which_records,
            self.gen_which_rooms,
            self.gen_rank_rooms,
            self.gen_compare_days,
            self.gen_events_count,
            self.gen_timetable,
            self.gen_where_is,
            self.gen_who_contact,
            self.gen_no_such_thing,
            self.gen_talk_day_before,
            self.gen_talk_register,
            self.gen_talk_correction,
            self.gen_talk_floors,
        ):
            items.extend(make())
        return items


def slots_needed() -> Dict[str, List[str]]:
    """Every template of part B with the slots it must carry, for whoever writes the wordings."""
    return json.loads(json.dumps(_SLOTS))


_SLOTS: Dict[str, List[str]] = {
    "which_records": ["records", "field", "value"],
    "which_rooms": ["floor", "q", "thr", "unit", "t1", "t2", "date"],
    "rank_rooms": ["floor", "order", "q", "t1", "t2", "date"],
    "compare_days": ["q", "place", "t1", "t2", "date_a", "date_b"],
    "events_count": ["events", "verb", "when"],
    "events_in_room": ["events", "place", "when"],
    "timetable_count": ["records", "place", "date"],
    "timetable_start": ["place", "date"],
    "timetable_what": ["place", "date"],
    "where_is": ["a_thing"],
    "who_contact": ["topic"],
    "no_facility": ["a_thing"],
    "no_asset": ["thing"],
    "talk_first": ["stat", "q", "place", "t1", "t2", "date"],
    "talk_day_before": [],
    "talk_which_day": [],
    "talk_correction": ["place_b"],
    "talk_highest": [],
    "register_last": ["label", "done"],
    "talk_next_due": [],
    "amenity_on_floor": ["a_amenity", "floor"],
    "talk_other_floor": ["floor"],
}
# MIN_ROWS is part A's rule for how many readings make a window; candidates() applies it.
assert MIN_ROWS > 0  # nosec B101 - import-time sanity, never a runtime check
