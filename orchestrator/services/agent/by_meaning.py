# -*- coding: utf-8 -*-
"""Everything the building holds, searched by meaning before the model is asked anything.

On five sets of plain questions nobody had prepared for, about half of the wrong answers had one
cause: the building held the answer and the model opened another source, or none. "Where do I hand
in something I found?" was not recorded, beside a topic called Lost property. "How often has the
main lift broken down?" was looked for among work orders, alarms and asset states, and never in
the log of outages. Naming one more source for one more wording mended that wording only.

So the question is put to all of it at once: the topics and facilities, every row of every
register, the registers themselves, what the live logs are about, and what the other lookups hold
(``other_lookups``: the building's own facts, its readings, the assistant). Each is found by its
meaning (the embedding the rest of the system uses) and by the words it shares with the question,
the rare ones counting most. The nearest are handed to the model as a lookup already made, each
with the lookup that reads more of its kind.

Nothing here names a building, a register or a topic. The index is made from what the other
lookups read, once, and again when that has changed.
"""

from __future__ import annotations

import asyncio
import difflib
import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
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

import numpy as np

from shared.utils import get_logger

from . import passages
from . import registers as reg
from .supposed import side_by_side

logger = get_logger(__name__)

Embed = Callable[[List[str]], Awaitable[List[List[float]]]]

#: What the words shared with the question add to the likeness in meaning, at most.
_WORDS_COUNT = 0.35
#: Less alike than this, an entry is about something else. Read off spent questions with bge-large-en-v1.5; another model needs its own look.
_LIKE_ENOUGH = 0.66
#: And one this much less alike than the best is not what was asked.
_MUCH_LESS = 0.18
_SHOWN = 8
#: Where fewer entries than this are as near as that, the next ones are shown too, to this much
#: less alike. "Is the building accessible for people with mobility needs in an emergency?" was
#: shown one group of people and none of the evacuation provisions right behind it. The entry
#: that answers was shown as often as before, and two or fewer entries half as often.
_AT_LEAST = 6
_LESS_STILL = 0.25
#: How alike two spellings of one word are ("eneergy" and "energy": 0.92).
_SPELLED_ALIKE = 0.85
#: Words that ask for a favour or say who is asking, beside those of ``_ASKING``.
_POLITE = frozenset(
    "help please guide show tell find want wondering wonder possible able allow allowed idea "
    "somebody someone something hi hello hey thanks actually currently curious explain".split()
)
#: Of one register, so that forty alike rows do not hide the one topic that answers.
_OF_ONE_SOURCE = 3
#: Of the topics that differ from one shown in their floor or room only, how many are named.
_OTHERS_NAMED = 12
#: Sections of the building's documents, beside the entries above and not in place of them.
_OF_DOCUMENTS = 3
#: Longer texts are cut by the embedding model; what a thing is stands in its first words.
_TEXT = 420
#: The logs grow, and the newest row of each asset is shown.
_KEPT_S = 900.0
#: After a renewal that could not read all of it, the next one comes sooner.
_AGAIN_S = 120.0
_AT_ONCE = 64


DOCUMENT = "document"


@dataclass
class Entry:
    """One thing the building holds, as it is searched and as it is shown."""

    source: str  # "topic", a register's name, or a log's name
    name: str
    texts: List[str]  # what it is searched by; the nearest of them counts
    shown: Dict[str, Any] = field(default_factory=dict)
    more: str = ""  # the lookup that reads more of this kind


@dataclass
class Shelf:
    """The entries with their vectors and their words."""

    entries: List[Entry]
    vectors: np.ndarray  # one row for each text, of length one
    owner: np.ndarray  # which entry each text belongs to
    words: List[Set[str]]
    weight: Dict[str, float]  # a rare word's weight is high
    spelled: FrozenSet[str] = frozenset()  # the longer words of the texts, as they are written
    beside: FrozenSet[Tuple[str, str]] = frozenset()  # every two words that stand side by side

    def nearest(
        self, asked: Sequence[float], question: str, *others: Sequence[float]
    ) -> List[Tuple[Entry, float]]:
        """Every entry with how near it is to the question, best first.

        ``others``: the question said in other words; the nearest of them counts.
        """
        if not self.entries:
            return []
        alike = np.full(len(self.entries), -1.0, dtype=np.float32)
        for said_so in (asked, *others):
            one = np.asarray(said_so, dtype=np.float32)
            one = one / (float(np.linalg.norm(one)) or 1.0)
            np.maximum.at(alike, self.owner, self.vectors @ one)
        said = stems(question)
        # A word that stands nowhere here is the rarest of all. Left out of the sum, the one
        # word that was shared ("degrees") made a kitchen the answer about warm rooms.
        rarest = max(self.weight.values(), default=1.0)
        whole = sum(self.weight.get(w, rarest) for w in said) or 1.0
        shared = np.array(
            [sum(self.weight.get(w, 0.0) for w in said & held) / whole for held in self.words],
            dtype=np.float32,
        )
        score = alike + _WORDS_COUNT * shared
        order = np.argsort(-score, kind="stable")
        return [(self.entries[i], round(float(score[i]), 3)) for i in order]


_ASKING = frozenset(
    "a about after all also am an and any anyone anything are as at be been before being best but "
    "by can come could did do does doing done each ever every for from get give good has have here "
    "how i if in into is it its just keep know last like look made make many me more most much my "
    "need new next no not now of off on one only or our out over please right see should show so "
    "some still such take tell than that the their them then there these they thing this those to "
    "too under up us use used using very want was way we were what when where which while who whose "
    "why will with would yet you your today yesterday tomorrow week month year building "
    # When, and not what: "what about September?" was answered with the waste of September.
    "january february march april may june july august september october november december "
    "monday tuesday wednesday thursday friday saturday sunday".split()
)


def stems(text: Any) -> Set[str]:
    """The telling words of a text, without their endings."""
    out = set()
    # "3.06" is a room, and the rarest word of its question.
    for word in re.findall(r"[a-z][a-z0-9]+|\d+\.\d+[a-z]?\b", str(text or "").lower()):
        if word in _ASKING:
            continue
        out.add(re.sub(r"(?:ings?|ies|ied|y|ers?|ed|es|s|e)$", "", word) if len(word) > 4 else word)
    return out


#: What a request for a reading is made of, beside the quantity, the place and the time.
_OF_A_READING = frozenset(
    "level reading value figure number amount total sum rate average mean typical usual normal "
    "current live real-time realtime recent high higher highest low lower lowest maximum minimum "
    "max min peak top bottom least most trend graph chart plot compare compared comparison versus "
    "difference change changed list sensor sensors data measure measured measurement record "
    "recorded log logged history historical read monitor report check floor room zone area space "
    "place office lab laboratory corridor building side north south east west ground first second "
    "third fourth fifth upstairs downstairs inside indoor indoors outside outdoor hour hours "
    "minute day days night morning afternoon evening weekend weekday date period past previous "
    "moment present time hot hotter hottest warm warmer warmest cold colder coldest cool cooler "
    "coolest humid damp dry loud louder loudest noisy noisier noisiest quiet quieter quietest "
    "bright brighter brightest dark busy busier busiest empty full stuffy fresh using used usage "
    "consumed consumption consume degrees celsius kwh kw watts litres ppm db lux percent co2 "
    "co pm2 pm10 people person exact exactly overall entire whole across between within "
    "which each per".split()
)


def beyond_a_reading(question: str, quantities: Iterable[str]) -> Set[str]:
    """The telling words of a question that a reading of these quantities does not answer.

    "How humid is Room 2.01?" is answered by its reading. "Are the fans using more power than the
    air flow needs?" says power and air flow, and is about the fans and what is needed of them.
    """
    known = {w for q in quantities for w in stems(_spaced(q))} | stems(" ".join(_OF_A_READING))
    out = set()
    for word in stems(question):
        if re.search(r"\d", word) or word in known or word in _OF_A_READING:
            continue
        if not any(len(k) > 3 and (word.startswith(k[:5]) or k.startswith(word)) for k in known):
            out.add(word)
    return out


def _spaced(name: str) -> str:
    return " ".join(re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_", " ", str(name or "")).split()).lower()


#: A value that is a number, a date, an identifier or a yes says nothing of what a row is about.
_NOT_WORDS_RE = re.compile(r"^(?:[\d\s.,:%/+-]*|true|false|yes|no|\d{4}-\d\d.*|[A-Z]{1,5}-[\w-]+)$")


def _row_text(title: str, row: reg.Record) -> str:
    """A row as one sentence: its register, its name, and its fields that are words."""
    parts = [
        str(v)
        for k, v in row.fields.items()
        if k not in reg._FILING
        and k not in ("label", "recordId", "recordOwner", "recordStatus")
        and not _NOT_WORDS_RE.match(str(v).strip())
    ]
    name = "" if _NOT_WORDS_RE.match(row.label or "") else row.label
    seen: List[str] = []
    for part in (title, name, *sorted(parts, key=len)):
        if part and part not in seen:
            seen.append(part)
    return ". ".join(seen)[:_TEXT]


def of_registers(
    book: reg.Registers, about: Dict[str, str], described: Optional[Dict[str, List[str]]] = None
) -> List[Entry]:
    """The registers and every row of them. ``about``: a register -> what the ontology calls it.

    ``described``: a register -> what the ontology says it holds and answers, in sentences. The
    names alone are a list in the order of the alphabet, cut where a text ends, and "make the
    building greener" was near to none of them.
    """
    out = []
    said_of = described or {}
    for name, rows in book.rows.items():
        title = book.titles.get(name, name)
        more = f"query_records with register '{title}' for its other rows, a count or a condition"
        fields = Counter(
            k for r in rows for k in r.fields if k not in reg._FILING and k not in ("label",)
        )
        said = ", ".join(_spaced(k) for k, _ in fields.most_common(12))
        what = f"{title}. {about.get(name, '')}"[:_TEXT]
        out.append(
            Entry(
                name,
                title,
                [
                    what,
                    f"{title}: {said}"[:_TEXT],
                    *(piece for text in said_of.get(name, ()) for piece in _pieces(title, text)),
                ],
                {"register": title, "rows": len(rows), "fields": said},
                more,
            )
        )
        of_the_document = {"effectiveFrom"} if reg.date_of_the_document(rows) else set()
        for row in rows:
            texts = [_row_text(title, row)]
            if row.fields.get("note"):
                texts.append(f"{row.label or title}. {row.fields['note']}"[:_TEXT])
            left_out = {"register", *of_the_document}
            shown = {k: str(v)[:300] for k, v in row.shown().items() if k not in left_out}
            out.append(Entry(name, row.label or row.id, texts, {"register": title, **shown}, more))
    return out


def _pieces(label: str, text: str) -> List[str]:
    """A long text in pieces the embedding model reads whole, each beginning with its label.

    Of nine items on sustainability the first four were searched, and the green roof was not.
    """
    room, out, now = _TEXT - len(label) - 2, [], ""
    for part in re.split(r"(?<=[.;:])\s+", " ".join(text.split())):
        if now and len(now) + len(part) + 1 > room:
            out.append(now)
            now = part
        else:
            now = f"{now} {part}".strip()
    return [f"{label}. {piece}"[:_TEXT] for piece in (*out, now) if piece]


def of_places(places: Dict[str, Any], comments: Sequence[Dict[str, str]]) -> List[Entry]:
    """The places and plant that the model describes in words of their own.

    "Planted sedum/wildflower green roof area supporting biodiversity" stood beside the roof, and
    a question about biodiversity was told that nothing is recorded. A comment that many things
    share is a note of how they were made ("synthetic-saturation-v1").
    """

    def shape(text: str) -> str:
        return re.sub(r"[\d.]+", "#", text)

    shared = Counter(shape(row["c"]) for row in comments)
    out = []
    for row in comments:
        place, text = places.get(row["s"]), " ".join(row["c"].split())
        if place is None or len(text.split()) < 4 or shared[shape(row["c"])] > 2:
            continue
        shown = {"place": place.said, "kind": place.kind, "described_as": text[:600]}
        more = "find_places for its facts and what it measures"
        out.append(Entry("place", place.said, _pieces(place.said, text), shown, more))
    return out


def of_documents(found: Iterable[passages.Passage]) -> List[Entry]:
    """The sections of the building's documents, each searched by its paragraphs and items."""
    out = []
    for p in found:
        shown = {"document": p.document, "section": p.heading or p.title, "says": p.text}
        more = "search_documents for other sections"
        name = f"{p.document}: {p.heading}: {p.blocks[0][:60]}"
        out.append(Entry(DOCUMENT, name, passages.texts_of(p, _TEXT), shown, more))
    return out


_PLACING_WORDS = frozenset("each every both near next with from this that floor floors".split())


def places_it_already(says: str, where: str) -> bool:
    """Whether a text names every place its location field does, in the words around each.

    "A defibrillator is held at reception, with first-aid kits in every floor's lift lobby" stood
    beside "reception and each floor's lift lobby", and people were told of a defibrillator in
    the lift lobby of every floor.
    """
    said = {re.sub(r"s$", "", w) for w in re.findall(r"[a-z0-9]{2,}", says.lower())}
    named = [w for w in re.findall(r"[a-z]{4,}|\d+", where.lower()) if w not in _PLACING_WORDS]
    return bool(named) and all(re.sub(r"s$", "", w) in said for w in named)


def of_topics(facts: Iterable[Any]) -> List[Entry]:
    """What the building says of itself: facilities, and what to do when."""
    out = []
    for fact in facts:
        label = str(getattr(fact, "label", "") or "")
        lay = str(getattr(fact, "lay_terms", "") or "")
        answer = str(getattr(fact, "answer", "") or "")
        where = str(getattr(fact, "location", "") or "")
        if not label:
            continue
        texts = [f"{label}. {lay}"[:_TEXT]]
        texts += _pieces(label, answer or where)
        shown = {"topic": label, "says": (answer or where)[:900]}
        for key in ("location", "phone", "email", "report_to", "service_status"):
            value = getattr(fact, key, None)
            told = key == "location" and places_it_already(shown["says"], str(value or ""))
            if value and str(value) not in shown["says"] and not told:
                shown[key] = str(value)[:200]
        out.append(Entry("topic", label, texts, shown, "find_facility_or_topic"))
    return out


#: What a logged event of each kind is, in the words people use for it.
_LOGS = {
    "booking": "room bookings, reservations and meetings: who has booked a room and when",
    "work order": "maintenance jobs, repairs, tickets and faults reported: open and finished, "
    "with trade, room, priority, start and end, and how long they took",
    "arrivals": "people coming in through the entrance: arrivals and footfall by the hour",
    "outage": "equipment and services out of order: breakdowns, failures and downtime, with their "
    "reason, start and end",
}


#: Columns a log row is counted by, and no words for a person.
_OF_A_LOG_ROW = frozenset({"place", "id", "finished"})


def _how_it_stands(kind: str, newest: Dict[str, Any]) -> Dict[str, str]:
    """Whether the newest row of an asset is over, in words.

    "status: done, finished: 1" of a lift's last breakdown was told as "Lift 2 is still out of
    service"; it had run again for two months.
    """
    if "finished" not in newest:
        return {}
    since, ended = (str(newest.get(k) or "")[:16] for k in ("started", "ended"))
    if newest["finished"]:
        then = "works again" if kind == "outage" else "is done"
        return {"stands_now": f"that one is over{f' since {ended}' if ended else ''}: it {then}"}
    still = "still out of order" if kind == "outage" else "not done yet"
    return {"stands_now": f"{still}{f', since {since}' if since else ''}"}


def of_logs(tables: Dict[str, List[Dict[str, Any]]]) -> List[Entry]:
    """The live logs (kind -> rows), and each asset or trade that stands in one."""
    out = []
    for kind, what in _LOGS.items():
        if kind not in tables:
            continue
        rows = tables[kind]
        more = f"query_events with kind '{kind}'; query_tables for an average or a count by group"
        several = kind if kind.endswith("s") else f"{kind}s"  # "log of arrivalss" was told
        begun = min((str(r["started"]) for r in rows if r.get("started")), default="")[:10]
        out.append(
            Entry(
                f"log:{kind}",
                f"log of {several}",
                [f"log of {what}"],
                {
                    "live_log": several,
                    "holds": what,
                    **({"rows": len(rows), "begins": begun} if rows else {}),
                },
                more,
            )
        )
        for column in ("asset", "trade"):
            groups: Dict[str, List[Dict[str, Any]]] = {}
            for r in rows:
                if r.get(column):
                    groups.setdefault(str(r[column]), []).append(r)
            for name, some in groups.items():
                place = next((str(r["place"]) for r in some if r.get("place")), "")
                called = f"{_spaced(name)} {place if column == 'asset' else ''}".strip()
                newest = max(some, key=lambda r: str(r.get("started") or ""))
                out.append(
                    Entry(
                        f"log:{kind}",
                        name,
                        [f"{called}: {what}"[:_TEXT], called],
                        {
                            "live_log": several,
                            column: name,
                            **({"place": place} if place and column == "asset" else {}),
                            "rows": len(some),
                            "newest": {
                                k: str(v)
                                for k, v in newest.items()
                                if v not in (None, "") and k not in _OF_A_LOG_ROW and k != column
                            },
                            **_how_it_stands(kind, newest),
                        },
                        f"{more}, for {column} '{name}'",
                    )
                )
    return out


#: A text -> its vector, kept on disk between starts: four thousand texts took three minutes.
_VECTORS: Dict[str, np.ndarray] = {}
_FILES = (Path("/app/volumes/artifacts"), Path("volumes/artifacts"))


def _file() -> Optional[Path]:
    """Where this building's vectors are kept, one file for each embedding model."""
    from shared.config import settings

    folder = next((f for f in _FILES if f.is_dir()), None)
    if folder is None:
        return None
    model = re.sub(r"\W+", "-", f"{settings.EMBEDDING_PROVIDER}-{settings.embedding_model}")
    return folder / f".by_meaning_{settings.BUILDING_ID}_{model}.npz"


def _load_vectors() -> None:
    path = _file()
    if _VECTORS or path is None or not path.exists():
        return
    try:
        with np.load(path, allow_pickle=False) as held:
            _VECTORS.update(zip((str(t) for t in held["texts"]), held["vectors"]))
    except Exception as exc:  # it is worked out again
        logger.warning(f"[agent.by_meaning] vectors not read: {type(exc).__name__}: {exc}")


def _save_vectors(texts: Sequence[str]) -> None:
    path = _file()
    if path is None or not texts:
        return
    try:
        part = path.with_suffix(".part.npz")
        np.savez(part, texts=np.array(texts), vectors=np.stack([_VECTORS[t] for t in texts]))
        part.replace(path)
    except Exception as exc:
        logger.warning(f"[agent.by_meaning] vectors not kept: {type(exc).__name__}: {exc}")


async def _with_vectors(texts: Sequence[str], embed: Embed) -> None:
    """See that every text has its vector; only new ones are worked out."""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, _load_vectors)
    new = [t for t in texts if t not in _VECTORS]
    for at in range(0, len(new), _AT_ONCE):
        some = new[at : at + _AT_ONCE]
        for text, vector in zip(some, await embed(some)):
            one = np.asarray(vector, dtype=np.float32)
            _VECTORS[text] = one / (float(np.linalg.norm(one)) or 1.0)
    if not _MISSED:  # a text is gone when it was looked for, not when its source did not answer
        for gone in set(_VECTORS) - set(texts):
            del _VECTORS[gone]
    if new:
        await loop.run_in_executor(None, _save_vectors, list(texts))


#: A value of up to three words and no figure: what somebody puts before the kind of a record.
_A_FEW_WORDS_RE = re.compile(r"[A-Za-z][A-Za-z-]*(?: [A-Za-z][A-Za-z-]*){0,2}")


def _called_by_its_kind(entry: Entry) -> List[str]:
    """What a record may be called by one of its fields and its register: "electricity tariff".

    The row says Electricity and the register is called Tariff, and the two words stood nowhere side
    by side. So "what is our electricity tariff?" was opened with "Nothing is recorded here under the
    name 'electricity tariff'", and then told the tariff.
    """
    if "register" not in entry.shown:
        return []
    return [
        f"{value} {_spaced(entry.source)}"
        for key, value in entry.shown.items()
        if key not in ("register", "rows", "fields")
        and _A_FEW_WORDS_RE.fullmatch(str(value))
        and not _NOT_WORDS_RE.match(str(value))
    ]


def _made(entries: List[Entry]) -> Shelf:
    """The shelf of entries whose vectors are known."""
    texts = [t for e in entries for t in e.texts]
    owner = np.array([i for i, e in enumerate(entries) for _ in e.texts], dtype=np.int64)
    matrix = np.stack([_VECTORS[t] for t in texts]) if texts else np.zeros((0, 1), np.float32)
    words = [stems(" ".join(e.texts)) for e in entries]
    # A word that stands in many sources says little, however rare it is among the rows.
    seen: Counter = Counter()
    of: Dict[str, Set[str]] = {}
    for entry, held in zip(entries, words):
        of.setdefault(entry.source, set()).update(held)
    for held in of.values():
        seen.update(held)
    stands_in = Counter(w for held in words for w in held)
    weight = {w: math.log(1 + len(entries) / n) / (1 + 0.1 * seen[w]) for w, n in stands_in.items()}
    written = Counter(w for t in texts for w in set(re.findall(r"[a-z]{5,}", t.lower())))
    spelled = frozenset(w for w, n in written.items() if n > 1)
    said = (
        x
        for e in entries
        for x in (
            e.name,
            *e.texts,
            *(f"{k} . {v}" for k, v in e.shown.items()),
            *_called_by_its_kind(e),
        )
    )
    return Shelf(entries, matrix, owner, words, weight, spelled, side_by_side(said))


async def shelved(entries: List[Entry], embed: Embed) -> Shelf:
    """The entries as they are searched."""
    await _with_vectors(list(dict.fromkeys(t for e in entries for t in e.texts)), embed)
    return await asyncio.get_running_loop().run_in_executor(None, _made, entries)


def _kind_of_name(entry: Entry) -> str:
    """A name without its numbers: the washrooms of six floors are one kind of thing."""
    name = re.sub(r"(?i)\bground\s+floor\b", "floor 0", entry.name)
    return re.sub(r"\d[\w.]*", "#", name).lower()


#: Where a thing is, said in its name: what differs between the exits of six floors.
_WHERE_IN_A_NAME_RE = re.compile(r"\b(?:floors?|levels?|storeys?|rooms?|zones?) #")


def _what_and_where(entry: Entry) -> str:
    """The kind of thing a row or a place is named as, when its name says where it is; or "".

    "Fire exit - Floor 1 North" of a register and the place "Fire Exit, Ground Floor North" are one
    kind of thing.
    """
    if entry.source == "topic" or entry.source.startswith("log:") or "_" in entry.name:
        return ""
    kind = " ".join(re.findall(r"[a-z]+|#", _kind_of_name(entry)))
    if not _WHERE_IN_A_NAME_RE.search(kind):
        return ""
    said = _WHERE_IN_A_NAME_RE.sub(" ", kind).split()
    return kind if any(len(w) > 3 for w in said) else ""


def _with_the_others_alike(
    kept: Sequence[Tuple[Entry, float]], ranked: Sequence[Tuple[Entry, float]]
) -> List[Tuple[Entry, float]]:
    """Topics that differ in their floor or room only, shown once with the names of the others.

    "Is the place wheelchair friendly?" was given the toilet of each floor, six times one
    sentence, and none of the lifts, doors and parking bays that came after them.
    """
    alike: Dict[str, List[str]] = {}
    for entry, _score in ranked:
        if entry.source == "topic":
            names = alike.setdefault(_kind_of_name(entry), [])
            if entry.name not in names:
                names.append(entry.name)
    out = []
    for entry, score in kept:
        others = alike.get(_kind_of_name(entry), [])[1:] if entry.source == "topic" else []
        if others:
            shown = {**entry.shown, "others_like_it": others[:_OTHERS_NAMED]}
            entry = replace(entry, shown=shown)
        out.append((entry, score))
    return out


def _with_the_rows_like_them(
    kept: Sequence[Tuple[Entry, float]], entries: Sequence[Entry]
) -> List[Tuple[Entry, float]]:
    """The shown rows and places, the first of each kind with the names of those not shown.

    They are not folded into one as topics are, because each has facts of its own. "Can you tell me
    the emergency exit locations?" was answered with one, the nearest of six (28 December 2026).
    """
    kinds = {_what_and_where(e) for e, _ in kept} - {""}
    if not kinds:
        return list(kept)

    def words_of(name: str) -> str:
        return " ".join(re.findall(r"[a-z]+|\d+", name.lower()))

    here = {words_of(e.name) for e, _ in kept}
    more: Dict[str, Dict[str, str]] = {}
    rows: Counter = Counter()
    for entry in entries:
        kind = _what_and_where(entry)
        if kind not in kinds:
            continue
        rows[(kind, entry.source, words_of(entry.name))] += 1
        if words_of(entry.name) not in here:
            more.setdefault(kind, {}).setdefault(words_of(entry.name), entry.name)
    # The same alarm of the same floor many times over is a list of events, not of things.
    events = {kind for (kind, _source, _name), n in rows.items() if n > 1}
    out = []
    for entry, score in kept:
        kind = _what_and_where(entry)
        others = sorted(more.pop(kind, {}).values()) if kind and kind not in events else []
        if others:
            shown = {**entry.shown, "others_like_it": others[:_OTHERS_NAMED]}
            if len(others) > _OTHERS_NAMED:
                shown["others_like_it_in_all"] = len(others)
            entry = replace(entry, shown=shown)
        out.append((entry, score))
    return out


def _nearest_that_says_something(ranked: Sequence[Tuple[Entry, float]]) -> float:
    """The likeness of the nearest entry that is more than a heading; of the first if none is.

    "How often are the air filters changed?" was as near to the heading of the service schedule as
    a question can be, and was shown the heading alone: the filter change, third of 4,000 entries,
    was "much less like it" than that (28 December 2026; one question in forty).
    """
    for entry, score in ranked:
        a_heading = entry.source == "readings" or entry.source.startswith("log:")
        if not a_heading and not {"rows", "fields"} <= set(entry.shown):
            return score
    return ranked[0][1]


def chosen(
    ranked: Sequence[Tuple[Entry, float]], most: int = _SHOWN, at_least: int = _AT_LEAST
) -> List[Tuple[Entry, float]]:
    """The nearest entries worth showing, not more than a few of one source."""
    from .other_lookups import BESIDE

    if not ranked:
        return []
    beside = {DOCUMENT: _OF_DOCUMENTS, **BESIDE}
    records = [(e, s) for e, s in ranked if e.source not in beside]
    if records and len(records) < len(ranked):
        # Added to what was shown before there were any: no row gives way to a paragraph.
        kept = chosen(records, most, at_least)
        near = max(_LIKE_ENOUGH, ranked[0][1] - _MUCH_LESS)
        for source, how_many in beside.items():
            of_it = [(e, s) for e, s in ranked if e.source == source][:how_many]
            kept += [(e, s) for e, s in of_it if s >= near]
        return sorted(kept, key=lambda found: -found[1])
    best = _nearest_that_says_something(ranked)
    least = max(_LIKE_ENOUGH, best - _MUCH_LESS)
    least_of_a_few = max(_LIKE_ENOUGH, best - _LESS_STILL)
    out: List[Tuple[Entry, float]] = []
    of: Counter = Counter()
    have: Set[Tuple[str, str]] = set()
    near = [(e, s) for e, s in ranked if s >= least_of_a_few]
    for entry, score in near:
        if len(out) >= (most if score >= least else at_least):
            break
        # The same alarm, raised again; the same facility, on another floor.
        called = _kind_of_name(entry) if entry.source == "topic" else entry.name
        if (entry.source, called) in have:
            continue
        have.add((entry.source, called))
        if of[entry.source] < (most if entry.source == "topic" else _OF_ONE_SOURCE):
            of[entry.source] += 1
            out.append((entry, score))
    return _with_the_others_alike(out, near)


#: The logs whose rows are grouped by asset or trade. The others hold tens of thousands of rows
#: that differ by room and hour only, which a question names itself.
_GROUPED = ("work order", "outage")


async def _logs(tools: Any) -> Dict[str, List[Dict[str, Any]]]:
    """Each live log this building has -> its rows, those that are grouped only."""
    from . import tables
    from .toolbox import _EVENT_KINDS

    if not getattr(tools, "_events", None):
        return {}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for kind, event in _EVENT_KINDS.items():
        rows: List[Dict[str, Any]] = []
        if kind in _GROUPED:
            rows = (await tables._of_a_log(tools, kind, event))[1]
            if not rows:
                continue
        out[kind] = rows
    return out


#: Each part of the index as it was last read, and the parts the last reading did not get.
_PARTS: Dict[str, Any] = {}
_MISSED: Set[str] = set()


async def part(name: str, read: Callable[[], Awaitable[Any]], otherwise: Any) -> Any:
    """One part of the index, or what it was when it cannot be read now.

    A store that was slow for two minutes cost the index all its topics, and four minutes of the
    whole processor to work their vectors out again at the next renewal (28 December 2026).
    """
    try:
        _PARTS[name] = await read()
        _MISSED.discard(name)
    except Exception as exc:
        _MISSED.add(name)
        kept = "as it was" if name in _PARTS else "left out"
        logger.warning(f"[agent.by_meaning] {name} {kept}: {type(exc).__name__}: {exc}")
    return _PARTS.get(name, otherwise)


async def _described(tools: Any) -> Dict[str, List[str]]:
    """What the ontology says of each register's class: its comment, and what it is asked."""
    from . import catalogue as cat

    out: Dict[str, List[str]] = {}
    rows = cat.bindings(
        await tools._sparql(
            "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
            "PREFIX skos: <http://www.w3.org/2004/02/skos/core#>\n"
            "PREFIX ontosage: <http://ontosage.org/capabilities#>\n"
            "SELECT DISTINCT ?c ?says WHERE { ?c rdfs:subClassOf* ontosage:Record . "
            "{ ?c rdfs:comment ?says } UNION { ?c skos:example ?says } } LIMIT 2000"
        )
    )
    for row in rows:
        name = re.split(r"[#/]", str(row.get("c") or ""))[-1]
        # "how much did the lights save? -> SavingMeasure; read measuredSavingPerYear"
        says = " ".join(str(row.get("says") or "").split("->")[0].split())
        if name and says and says not in out.setdefault(name, []):
            out[name].append(says)
    return out


async def everything(tools: Any) -> List[Entry]:
    """The entries of this building, from what the other lookups read."""
    from orchestrator.services.capability_graph_resolver import (
        _to_fact,
        get_capability_graph_resolver,
    )

    from . import catalogue as cat
    from . import other_lookups

    book, classes = await tools._book()
    about = {c.local_name: ", ".join(getattr(c, "terms", ()) or ()) for c in classes}
    # Without the descriptions, the names of the class are still searched.
    entries = of_registers(book, about, await part("descriptions", lambda: _described(tools), {}))

    async def _topics() -> List[Entry]:
        return of_topics(_to_fact(a) for a in await get_capability_graph_resolver()._amenities())

    async def _places() -> List[Entry]:
        ns = re.sub(r'[\\"\s<>{}]', "", tools.namespace)
        comments = cat.bindings(
            await tools._sparql(
                "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
                f'SELECT ?s ?c WHERE {{ ?s rdfs:comment ?c . FILTER(STRSTARTS(STR(?s), "{ns}")) }}'
                " LIMIT 20000"
            )
        )
        return of_places((await tools._map()).places, comments)

    async def _documents() -> List[Entry]:
        loop = asyncio.get_running_loop()
        building = str(getattr(tools, "building_id", "") or "")
        return of_documents(await loop.run_in_executor(None, passages.of_building, building))

    async def _of_logs() -> List[Entry]:
        return of_logs(await _logs(tools))

    for name, read in (
        ("topics", _topics),
        ("places", _places),
        ("documents", _documents),
        ("logs", _of_logs),
    ):
        entries += await part(name, read, [])
    return entries + await other_lookups.entries(tools, part)


_KEPT: Dict[str, Any] = {}
_TASKS: Set["asyncio.Task[None]"] = set()


async def warm(tools: Any, embed: Optional[Embed]) -> None:
    """Make the index, or make it again from what the building holds now."""
    if embed is None or _KEPT.get("making"):
        return
    _KEPT["making"] = True
    began = time.monotonic()
    try:
        entries = await everything(tools)
        _KEPT.update(
            shelf=await shelved(entries, embed),
            at=time.monotonic() - (_KEPT_S - _AGAIN_S if _MISSED else 0.0),
            is_a_word=getattr(tools, "is_a_word", None),
        )
        logger.info(f"[agent.by_meaning] {len(entries)} entries in {time.monotonic() - began:.1f}s")
    except Exception as exc:  # the lookups the model makes itself are as they were
        logger.warning(f"[agent.by_meaning] no new index: {type(exc).__name__}: {exc}")
        _KEPT["at"] = time.monotonic() - (_KEPT_S - _AGAIN_S)
    finally:
        _KEPT["making"] = False


def ready(tools: Any, embed: Optional[Embed]) -> Optional[Shelf]:
    """The index, or None while it is first being made. An old one is used while it is renewed."""
    if embed is None:
        return None
    if _KEPT.get("shelf") is None or time.monotonic() - _KEPT.get("at", 0.0) > _KEPT_S:
        if not _KEPT.get("making"):
            task = asyncio.get_running_loop().create_task(warm(tools, embed))
            _TASKS.add(task)
            task.add_done_callback(_TASKS.discard)
    return _KEPT.get("shelf")


def as_spelled_here(
    held: Shelf, text: str, is_a_word: Optional[Callable[[str], Optional[bool]]]
) -> str:
    """A text with each misspelled word put as the building's own texts write it.

    "Any quick wins to cut eneergy use?" found nothing at all: half of its likeness is in the
    words, and the one that counts was written otherwise. Only a word that is known to be none is
    put right: "lightning" is one letter from "lighting", and asks something else.
    """
    if is_a_word is None:
        return str(text)

    def _fix(m: "re.Match[str]") -> str:
        word = m.group(0).lower()
        if word in held.spelled or stems(word) & set(held.weight) or is_a_word(word) is not False:
            return m.group(0)
        near = difflib.get_close_matches(word, held.spelled, 1, _SPELLED_ALIKE)
        if not near:  # two letters changed over, which counts as two mistakes: "enregy"
            near = [w for w in sorted(held.spelled) if sorted(w) == sorted(word)][:1]
        # The first letter is seldom the wrong one.
        return near[0] if near and near[0][0] == word[0] else m.group(0)

    return re.sub(r"(?<![\w-])[A-Za-z]{5,}(?![\w-])", _fix, str(text))


def put_right(text: str) -> str:
    """``as_spelled_here`` with the index in hand, or the text itself while there is none.

    "Can you send ALARTS when it fails?" matched no shape of a question, for one wrong letter.
    """
    held = _KEPT.get("shelf")
    return as_spelled_here(held, text, _KEPT.get("is_a_word")) if held is not None else str(text)


def in_its_telling_words(text: str) -> str:
    """A question without the words that only ask, or "" when that leaves it as it is.

    "Can you guide me to the nearest washroom?" was as near to a gas leak as to the washrooms:
    most of it says how it is asked.
    """
    said = re.findall(r"[A-Za-z0-9][\w.'-]*", str(text))
    kept = [w for w in said if w.lower().strip(".'-") not in _ASKING and w.lower() not in _POLITE]
    return " ".join(kept) if kept and len(kept) < 0.7 * len(said) else ""


#: What a building does when something happens, and not what stands in it or what was measured.
_WHAT_IT_DOES_RE = re.compile(
    r"\b(?:how|does|do|did|can|could|will|would)\s+(?:(?:does|do|will|would|can|is|are)\s+)?"
    r"(?:the|this|that|your|our|its?)\b[^?.!]{0,50}?\b(?:respon(?:d|ds|se)|react\w*|adapt\w*|"
    r"adjust\w*|cope\w*|deals?|handles?|behaves?|compensat\w+|automatic\w*|by\s+itself|"
    r"on\s+its\s+own|learn(?:s|ing)?)\b"
    r"|\bwhat\s+(?:happens|(?:does|will|would)\s+(?:the|this|your|it)\b[^?.!]{0,30}?\bdo)\s+"
    r"(?:when|if|once|in\s+case)\b",
    re.IGNORECASE,
)
#: Of the functions, how many are shown to such a question, and how much less near than the first.
_FUNCTIONS, _ALMOST_AS_NEAR = 4, 0.1


def with_what_it_does(
    text: str, near: Sequence[Tuple[Entry, float]], ranked: Sequence[Tuple[Entry, float]]
) -> List[Tuple[Entry, float]]:
    """The entries chosen, and for "how does it respond to ...?" the functions nearest to it.

    "How does the system respond to high occupancy?" found the counting of people and not the
    fresh air that follows the CO2, nor that nobody is stopped at the door, and the answer had
    the fire roll-call start by itself (30 December 2026).
    """
    if not _WHAT_IT_DOES_RE.search(text or ""):
        return list(near)
    functions = [(e, s) for e, s in ranked if any(k.endswith("InPlace") for k in e.shown)]
    have = {id(e) for e, _ in near}
    more = [
        (e, s)
        for e, s in functions[:_FUNCTIONS]
        if id(e) not in have and s >= functions[0][1] - _ALMOST_AS_NEAR
    ]
    return sorted([*near, *more], key=lambda found: -found[1])


async def _ranked(tools: Any, held: Shelf, embed: Embed, text: str) -> List[Tuple[Entry, float]]:
    """Every entry by its likeness to a question, as it is spelled and by its telling words."""
    said = " ".join(as_spelled_here(held, text, getattr(tools, "is_a_word", None)).split())
    short = in_its_telling_words(said)
    vectors = await embed([said, short] if short else [said])
    return held.nearest(vectors[0], said, *vectors[1:])


async def nearest(tools: Any, text: str, least: float = 0.0) -> List[Tuple[Entry, float]]:
    """What the building holds that is nearest to a text, or [] when nothing is near."""
    embed = getattr(tools, "embed_many", None)
    held = ready(tools, embed)
    if held is None or embed is None or not stems(text):
        return []
    ranked = await _ranked(tools, held, embed, text)
    near = [(e, s) for e, s in chosen(ranked) if s >= least]
    near = with_what_it_does(text, near, ranked)
    return _with_the_rows_like_them(near, held.entries)


async def called_near(tools: Any, text: str) -> Optional[Set[str]]:
    """The ids of rows and names of topics as near to a text as one shown; None with no index."""
    embed = getattr(tools, "embed_many", None)
    held = ready(tools, embed)
    if held is None or embed is None or not stems(text):
        return None
    ranked = await _ranked(tools, held, embed, text)
    least = max(_LIKE_ENOUGH, _nearest_that_says_something(ranked) - _MUCH_LESS) if ranked else 0.0
    return {str(e.shown.get("id") or e.name) for e, s in ranked if s >= least}


async def in_documents(tools: Any, text: str, most: int = 4) -> List[Dict[str, Any]]:
    """The sections of the building's documents nearest to a text, or [] before there is an index."""
    embed = getattr(tools, "embed_many", None)
    held = ready(tools, embed)
    if held is None or embed is None or not stems(text):
        return []
    ranked = await _ranked(tools, held, embed, text)
    near = [(e, s) for e, s in ranked if e.source == DOCUMENT]
    if not near:
        return []
    least = max(_LIKE_ENOUGH - 0.06, near[0][1] - _MUCH_LESS)  # the model asked for documents
    return [{**e.shown, "score": s} for e, s in near[:most] if s >= least]


#: What the building says of itself, in words: its topics, and the places it describes.
_IN_WORDS = ("topic", "place")


_NUMBER_RE = re.compile(r"\d[\w.]*\w|\d")


def that_mention(tools: Any, name: str, most: int = 3) -> List[Dict[str, str]]:
    """The topics and described places whose words hold this name, each with the sentence.

    "The terrace" names no room, and the topic on sustainability has the green roof on it.
    """
    held, wanted = ready(tools, getattr(tools, "embed_many", None)), stems(name)
    out: List[Dict[str, str]] = []
    if held is None or not wanted:
        return out
    # "Room 8411" is spoken of where its number is, and not in every sentence with a room in it.
    numbers = [
        re.compile(rf"(?<![\w.]){re.escape(n)}(?![\w]|\.\d)") for n in _NUMBER_RE.findall(name)
    ]
    for entry in held.entries:
        if entry.source not in _IN_WORDS:
            continue
        # The texts it is searched by hold all of it; what is shown is cut.
        parts = (p for t in entry.texts for p in re.split(r"(?<=[.;:])\s+", t))
        says = next(
            (
                p
                for p in parts
                if p.rstrip(".") != entry.name
                and wanted <= stems(p)
                and all(n.search(p) for n in numbers)
            ),
            "",
        )
        if says:
            out.append({entry.source: entry.name, "says": says[:300]})
        if len(out) == most:
            break
    return out


#: Words before a thing that say when, how much or how well, and not which kind of it.
_OF_NO_KIND = frozenset(
    "actual additional alternative annual anonymous another applicable approximate "
    "authoritative automatic autumn available average candidate client concise corporate credible "
    "nighttime ordinary plausible reputational spring summer trustworthy uncertain winter "
    "backup bad basic best better big biggest broken busy certain cheap clean clear cold common "
    "comfortable complete correct critical current daily dangerous defective different dirty each "
    "early easy either empty enough entire essential every exact expensive external extra faulty few "
    "fewer final fine first five following formal four free frequent fresh full future general good "
    "great half hard healthy heavy high historic historical hourly huge human ideal immediate "
    "important indoor individual initial inside internal known large late least less light likely "
    "little live local long loud low lower main major mandatory manual maximum mean mere middle "
    "minimum minor missing monthly nearby nearest necessary normal numerical obvious occasional "
    "official older open optimal original other outdoor outside overall own particular past peak "
    "perfect permanent personal physical poor possible potential precise predicted present "
    "previous primary prior proper quarterly quick quiet rare real reasonable recent recommended "
    "regular relative relevant reliable remote representative responsible routine safe same "
    "secondary secret secure sensible separate serious several severe short significant similar "
    "simple single slow small special specific spare standard statutory strange strong sudden "
    "suitable sure temporary third three three-day tiny total true twelve twice two typical unsafe "
    "unusual upcoming updated upper urgent useful usual valid various visible warm weekly weird "
    "whole wrong yearly your".split()
)
_POINTS_TO_ONE_RE = re.compile(r"the|an?|any|our|your|this|that|its|[A-Za-z]+['\u2019]s", re.I)
_ONE_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\u2019-]*|\d[\w.]*|[^\w\s]")


def kinds_held_nowhere(tools: Any, question: str) -> List[Tuple[str, str]]:
    """(kind, thing) for each thing a question names by a kind this building holds no word of.

    "When was the biomass boiler last inspected?" was answered with the date of the gas boiler,
    called the biomass boiler's. The word "biomass" stands in no record, document or place here,
    and that is known before anything is looked up (BUG-2220).
    """
    from .other_lookups import BESIDE

    held = _KEPT.get("shelf") if getattr(tools, "embed_many", None) else None
    if held is None or not held.weight:
        return []
    out: List[Tuple[str, str]] = []
    # What records, facilities and rooms here are called.
    of_records = (e for e in held.entries if e.source != DOCUMENT and e.source not in BESIDE)
    called = {w for e in of_records for w in stems(e.name)}
    said = _ONE_WORD_RE.findall(str(question or ""))
    for first, before, thing in zip(said, said[1:], said[2:]):
        kind = before.lower()
        if not _POINTS_TO_ONE_RE.fullmatch(first):
            continue
        if not re.fullmatch(r"[a-z]{4,}", kind) or not re.fullmatch(r"[a-z-]{3,}", thing.lower()):
            continue
        if kind in _OF_NO_KIND or kind in _ASKING or re.search(r"(?:est|ing|ed|ly|en)$", kind):
            continue
        of_kind, of_thing = stems(kind), stems(thing)
        if not of_kind or not of_thing or of_kind & set(held.weight):
            continue
        if not of_thing & called:
            continue  # nothing here is called that at all, which every lookup says
        its = next(iter(of_kind))
        if difflib.get_close_matches(its, held.weight, 1, 0.82 if len(its) > 5 else 0.75):
            continue  # a word it holds, written otherwise
        out.append((kind, thing.lower()))
    return out


def beside_each_other() -> FrozenSet[Tuple[str, str]]:
    """Every two words that stand side by side in the building's texts, or none before an index."""
    held = _KEPT.get("shelf")
    return held.beside if held is not None else frozenset()


def has_name(name: str) -> Optional[bool]:
    """Whether the building's records, places and documents hold every word of a name.

    None when its words have not been read yet, which is so for the first question after a start.
    """
    held = _KEPT.get("shelf")
    if held is None or not held.weight:
        return None
    wanted = stems(name)
    return bool(wanted) and all(
        w in held.weight
        # "Where is Recepton?" is a slip of the hand. "John" is as near to "join" as that.
        or (len(w) > 5 and bool(difflib.get_close_matches(w, held.weight, 1, 0.82)))
        for w in wanted
    )


#: A field of a register that holds the name of a firm, and not of a person.
_FIRM_RE = re.compile(
    r"contractor|supplier|provider|company|vendor|manufacturer|\bfirm\b|compan(?:y|ies)",
    re.IGNORECASE,
)


def names_a_firm_or_a_thing(name: str) -> bool:
    """Whether a firm, a facility or a piece of plant here goes by this name.

    A person's name may stand in the records as well, as a contact or on a rota, and where that
    person was is no more to be looked up for it.
    """
    held, wanted = _KEPT.get("shelf"), stems(name)
    if held is None or not wanted:
        return False
    for entry in held.entries:
        if entry.source in ("topic", "place") or entry.source.startswith("log:"):
            if wanted <= stems(entry.name):
                return True
        for key, value in entry.shown.items():
            if _FIRM_RE.search(_spaced(key)) and wanted <= stems(value):
                return True
    return False


def in_order(found: Sequence[Tuple[Entry, float]]) -> List[Dict[str, Any]]:
    """The entries as the model reads them: those of one source together, best source first."""
    groups: Dict[str, Dict[str, Any]] = {}
    for entry, _score in found:
        group = groups.setdefault(entry.source, {"rows": [], "to_read_more": entry.more})
        row = dict(entry.shown)
        for key in ("register", "live_log"):
            if key in row:
                group[key] = row.pop(key)
        group["rows"].append(row)
    return [
        {**{k: v for k, v in g.items() if k != "rows"}, "nearest": g["rows"]}
        for g in groups.values()
    ]


def forget() -> None:
    """Have the index made again at the next question, after the graph was changed."""
    _KEPT["at"] = float("-inf")
