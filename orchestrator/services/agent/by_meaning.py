# -*- coding: utf-8 -*-
"""Everything the building holds, searched by meaning before the model is asked anything.

On five sets of plain questions nobody had prepared for, about half of the wrong answers had one
cause: the building held the answer and the model opened another source, or none. "Where do I hand
in something I found?" was not recorded, beside a topic called Lost property. "How often has the
main lift broken down?" was looked for among work orders, alarms and asset states, and never in
the log of outages. Naming one more source for one more wording mended that wording only.

So the question is put to all of it at once: the topics and facilities, every row of every
register, the registers themselves, and what the live logs are about. Each is found by its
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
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

logger = get_logger(__name__)

Embed = Callable[[List[str]], Awaitable[List[List[float]]]]

#: What the words shared with the question add to the likeness in meaning, at most.
_WORDS_COUNT = 0.35
#: Less alike than this, an entry is about something else. Read off spent questions with bge-large-en-v1.5; another model needs its own look.
_LIKE_ENOUGH = 0.66
#: And one this much less alike than the best is not what was asked.
_MUCH_LESS = 0.18
_SHOWN = 8
#: Of one register, so that forty alike rows do not hide the one topic that answers.
_OF_ONE_SOURCE = 3
#: Sections of the building's documents, beside the entries above and not in place of them.
_OF_DOCUMENTS = 3
#: Longer texts are cut by the embedding model; what a thing is stands in its first words.
_TEXT = 420
#: The logs grow, and the newest row of each asset is shown.
_KEPT_S = 900.0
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

    def nearest(self, asked: Sequence[float], question: str) -> List[Tuple[Entry, float]]:
        """Every entry with how near it is to the question, best first."""
        if not self.entries:
            return []
        one = np.asarray(asked, dtype=np.float32)
        one = one / (float(np.linalg.norm(one)) or 1.0)
        alike = np.full(len(self.entries), -1.0, dtype=np.float32)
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


def of_registers(book: reg.Registers, about: Dict[str, str]) -> List[Entry]:
    """The registers and every row of them. ``about``: a register -> what the ontology says it is."""
    out = []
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
                [what, f"{title}: {said}"[:_TEXT]],
                {"register": title, "rows": len(rows), "fields": said},
                more,
            )
        )
        for row in rows:
            texts = [_row_text(title, row)]
            if row.fields.get("note"):
                texts.append(f"{row.label or title}. {row.fields['note']}"[:_TEXT])
            shown = {k: str(v)[:300] for k, v in row.shown().items() if k != "register"}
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


def of_logs(tables: Dict[str, List[Dict[str, Any]]]) -> List[Entry]:
    """The live logs (kind -> rows), and each asset or trade that stands in one."""
    out = []
    for kind, what in _LOGS.items():
        if kind not in tables:
            continue
        rows = tables[kind]
        more = f"query_events with kind '{kind}'; query_tables for an average or a count by group"
        begun = min((str(r["started"]) for r in rows if r.get("started")), default="")[:10]
        out.append(
            Entry(
                f"log:{kind}",
                f"log of {kind}s",
                [f"log of {what}"],
                {
                    "live_log": f"{kind}s",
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
                            "live_log": f"{kind}s",
                            column: name,
                            **({"place": place} if place and column == "asset" else {}),
                            "rows": len(some),
                            "newest": {
                                k: str(v)
                                for k, v in newest.items()
                                if v not in (None, "") and k not in (column, "place", "id")
                            },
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
    for gone in set(_VECTORS) - set(texts):
        del _VECTORS[gone]
    if new:
        await loop.run_in_executor(None, _save_vectors, list(texts))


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
    return Shelf(entries, matrix, owner, words, weight)


async def shelved(entries: List[Entry], embed: Embed) -> Shelf:
    """The entries as they are searched."""
    await _with_vectors(list(dict.fromkeys(t for e in entries for t in e.texts)), embed)
    return await asyncio.get_running_loop().run_in_executor(None, _made, entries)


def chosen(ranked: Sequence[Tuple[Entry, float]], most: int = _SHOWN) -> List[Tuple[Entry, float]]:
    """The nearest entries worth showing, not more than a few of one source."""
    if not ranked:
        return []
    written = [(e, s) for e, s in ranked if e.source == DOCUMENT]
    if written and len(written) < len(ranked):
        # Added to what was shown before there were any: no row gives way to a paragraph.
        kept = chosen([(e, s) for e, s in ranked if e.source != DOCUMENT], most)
        near = max(_LIKE_ENOUGH, ranked[0][1] - _MUCH_LESS)
        kept += [(e, s) for e, s in written[:_OF_DOCUMENTS] if s >= near]
        return sorted(kept, key=lambda found: -found[1])
    least = max(_LIKE_ENOUGH, ranked[0][1] - _MUCH_LESS)
    out: List[Tuple[Entry, float]] = []
    of: Counter = Counter()
    have: Set[Tuple[str, str]] = set()
    for entry, score in ranked:
        if score < least or len(out) >= most:
            break
        if (entry.source, entry.name) in have:  # the same alarm, raised again
            continue
        have.add((entry.source, entry.name))
        if of[entry.source] < (most if entry.source == "topic" else _OF_ONE_SOURCE):
            of[entry.source] += 1
            out.append((entry, score))
    return out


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


async def everything(tools: Any) -> List[Entry]:
    """The entries of this building, from what the other lookups read."""
    from orchestrator.services.capability_graph_resolver import (
        _to_fact,
        get_capability_graph_resolver,
    )

    book, classes = await tools._book()
    about = {c.local_name: ", ".join(getattr(c, "terms", ()) or ()) for c in classes}
    entries = of_registers(book, about)
    try:
        amenities = await get_capability_graph_resolver()._amenities()
        entries += of_topics(_to_fact(a) for a in amenities)
    except Exception as exc:
        logger.warning(f"[agent.by_meaning] without topics: {type(exc).__name__}: {exc}")
    try:
        from . import catalogue as cat

        ns = re.sub(r'[\\"\s<>{}]', "", tools.namespace)
        comments = cat.bindings(
            await tools._sparql(
                "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
                f'SELECT ?s ?c WHERE {{ ?s rdfs:comment ?c . FILTER(STRSTARTS(STR(?s), "{ns}")) }}'
                " LIMIT 20000"
            )
        )
        entries += of_places((await tools._map()).places, comments)
    except Exception as exc:
        logger.warning(f"[agent.by_meaning] without places: {type(exc).__name__}: {exc}")
    try:
        loop = asyncio.get_running_loop()
        building = str(getattr(tools, "building_id", "") or "")
        entries += of_documents(await loop.run_in_executor(None, passages.of_building, building))
    except Exception as exc:
        logger.warning(f"[agent.by_meaning] without documents: {type(exc).__name__}: {exc}")
    try:
        entries += of_logs(await _logs(tools))
    except Exception as exc:
        logger.warning(f"[agent.by_meaning] without logs: {type(exc).__name__}: {exc}")
    return entries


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
        _KEPT.update(shelf=await shelved(entries, embed), at=time.monotonic())
        logger.info(f"[agent.by_meaning] {len(entries)} entries in {time.monotonic() - began:.1f}s")
    except Exception as exc:  # the lookups the model makes itself are as they were
        logger.warning(f"[agent.by_meaning] no index: {type(exc).__name__}: {exc}")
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


async def nearest(tools: Any, text: str, least: float = 0.0) -> List[Tuple[Entry, float]]:
    """What the building holds that is nearest to a text, or [] when nothing is near."""
    embed = getattr(tools, "embed_many", None)
    held = ready(tools, embed)
    if held is None or embed is None or not stems(text):
        return []
    [asked] = await embed([" ".join(str(text).split())])
    return [(e, s) for e, s in chosen(held.nearest(asked, text)) if s >= least]


async def in_documents(tools: Any, text: str, most: int = 4) -> List[Dict[str, Any]]:
    """The sections of the building's documents nearest to a text, or [] before there is an index."""
    embed = getattr(tools, "embed_many", None)
    held = ready(tools, embed)
    if held is None or embed is None or not stems(text):
        return []
    [asked] = await embed([" ".join(str(text).split())])
    near = [(e, s) for e, s in held.nearest(asked, text) if e.source == DOCUMENT]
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
    held = _KEPT.get("shelf") if getattr(tools, "embed_many", None) else None
    if held is None or not held.weight:
        return []
    out: List[Tuple[str, str]] = []
    # What records, facilities and rooms here are called.
    called = {w for e in held.entries if e.source != DOCUMENT for w in stems(e.name)}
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
