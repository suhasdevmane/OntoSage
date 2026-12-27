# -*- coding: utf-8 -*-
"""Which systems of record the ACTIVE building actually holds, read from the graph.

The first, load-bearing half of the answerability precheck (V7-T21). Before a lane is
chosen, one question has to be answerable: does this building hold the kind of record
being asked about, as data?

That is decidable — count the instances — and deciding it from the graph is what makes
it building-agnostic. A building with a permit register gets permit questions routed to
SPARQL; a building without one gets a decline that names what is missing. Neither needs
a line of code, and nothing here contains a building literal: the class labels come from
the ontology and the instance counts from the active namespace.

**Why this exists at all.** Lifting the permit register into 15 queryable instances
changed nothing on its own, because the capability short-circuit fired first: asking
"how many permits are open?" matched *"open"* against the Working Hours topic's lay
terms and returned the building's opening times, never reaching classification. Every
lifted register would have been swallowed the same way. A greedy lay-term match must not
outrank a class the building demonstrably holds.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from datetime import date
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Optional,
    Pattern,
    Set,
    Tuple,
)

from orchestrator.services.graph_snapshot import repository_fingerprint
from shared.utils import describe_exception, get_logger

logger = get_logger(__name__)

ONTOSAGE = "http://ontosage.org/capabilities#"

#: An async callable shaped like ``ontology_manager.run_sparql_select``:
#: ``(query, limit=...) -> {"ok": bool, "rows": [{column: value}], "error": ...}``.
RunSelect = Callable[..., Awaitable[Dict[str, Any]]]


async def _graph_select(query: str, limit: int = 100) -> Dict[str, Any]:
    """The live graph through the admin browser's SELECT, imported late.

    Late, so a test that replaces ``ontology_manager.run_sparql_select`` replaces what this
    reads, and so importing this module never imports the HTTP stack.
    """
    from orchestrator.services.ontology_manager import run_sparql_select

    return await run_sparql_select(query, limit=limit)


#: CamelCase class name -> spaced words. Compiled once: it runs for every class on every load.
_CAMEL_RE = re.compile(r"(?<!^)(?=[A-Z])")

#: One compiled word-bounded pattern per declared term (BUG-694).
#:
#: The scorer used to hand ``re`` a pattern STRING per term per question. The vocabulary is
#: about 900 terms and Python's pattern cache holds 512, so on every register lookup most
#: patterns had been evicted and were compiled again — measured, 88% of the offline harness's
#: time, and the live router pays it on every lookup, several per turn. The pattern text is
#: exactly what was built inline before, so matching is unchanged; only when it is compiled
#: moves. Filled as the vocabulary loads (``_warm_patterns``) and emptied by ``clear_cache``.
_TERM_PATTERNS: Dict[str, Pattern[str]] = {}

#: A bound, not a tuning knob: the vocabulary is ~900 terms, so reaching this means something
#: is feeding the cache terms that are not vocabulary. Dropping it costs a recompile, never a
#: wrong match.
_MAX_TERM_PATTERNS = 8192


def _term_pattern(term: str) -> Pattern[str]:
    """The compiled ``\\b<term>\\b`` pattern for one declared term."""
    pattern = _TERM_PATTERNS.get(term)
    if pattern is None:
        if len(_TERM_PATTERNS) >= _MAX_TERM_PATTERNS:
            _TERM_PATTERNS.clear()
        pattern = re.compile(rf"\b{re.escape(term)}\b")
        _TERM_PATTERNS[term] = pattern
    return pattern


def _warm_patterns(terms) -> None:
    """Compile every term of a freshly loaded vocabulary before the first question needs it."""
    for term in terms:
        _term_pattern(term)


#: Refreshed rather than pinned: a document lifted mid-session should become routable
#: without a restart, and a register that was dropped should stop being claimed.
_TTL_SECONDS = 300

_CACHE: Dict[str, Tuple[float, List["RecordClass"]]] = {}

#: The graph's statement count when the classes were read, and when that was. A graph that holds
#: as many statements as then is not read again until the longest age: reading it took 2.3 s on
#: an idle server, and the first question after any five quiet minutes waited for it (BUG-1825).
_READ_AT: Dict[str, Tuple[Optional[int], float]] = {}
_LONGEST_SECONDS = 6 * 3600

#: Every record class the ontology defines. Their LABELS are matched, so a building that
#: types its records with these classes is understood without configuring anything.
#: Fallback only. The record classes are DISCOVERED from the ontology (see
#: ``_discover_record_classes``); this list is what to fall back on when that query cannot
#: run, so a GraphDB hiccup degrades to the classes that existed when it was written rather
#: than to none at all.
#:
#: IT USED TO BE THE ONLY SOURCE, and that was a contract-2 violation with teeth: adding
#: ontosage:CleaningTask, ontosage:PublicEvent and ontosage:AccessPermission to the TBox,
#: with lay terms, with documents lifted into 62 instances, changed nothing — every question
#: about them still reached the document lane and was told the building holds no such
#: record, because a Python tuple decided what the building could be asked about. "Extend
#: the TTL before adding code" is the design rule; this made the code the gate.
_FALLBACK_RECORD_CLASSES = (
    "Permit",
    "Contract",
    "Warranty",
    "HandoverRecord",
    "ConditionSurvey",
    "CompetencyRecord",
    "RiskAssessment",
    "Tariff",
    "Booking",
    "ComplianceCheck",
    "WorkOrder",
    "TimetabledSession",
)

#: The class-tree roots the REGISTER vocabulary is discovered beneath — the set that drives
#: routing (`held_record_class`) and the by-name decline (`absent_record_class`).
#:
#: ``o:Amenity`` IS DELIBERATELY NOT HERE, AND THE REASON IS MEASURED, NOT ASSUMED (BUG-1333,
#: 2026-10-01). Adding it looks right — 71 amenities are invisible to the false-absence guard
#: without it — and over the 2,960-question stakeholder catalogue, with the live snapshot, it
#: does this:
#:
#: * **251 questions newly declined BY NAME against a class the building holds nothing of** —
#:   ``ABSENT:Service`` 222 and ``ABSENT:Facility`` 29. ``o:Service`` and ``o:Facility`` have 0
#:   instances here, so they never enter the HELD set, but widening the roots also widens
#:   ``_ALL_CLASS_TERMS``, and their class-name seeds are the bare words *service* and
#:   *facility*. The fix for one false-absence family would have created a larger one.
#: * **47 questions of unvetted register churn on the answering path** — 15 move
#:   ``WorkspaceProfile`` (28 instances, 64 declared terms) to ``StudyArea`` (6 instances), and
#:   32 newly select ``Lift`` (2 instances) where ``CirculationTime`` owns "lift wait".
#: * the gain is only **20 questions**, and every one of them moves OFF the capability lane
#:   that already answers it (``AMENITY:ToiletFacility -> ToiletFacility`` 11, and 9 more).
#:
#: So the guard gets its own graph-derived view of the amenity family instead
#: (`held_amenity_classes`), and routing is left exactly as it was. ``o:Capability`` was never a
#: candidate: it admits ``o:KnowledgeTopic`` (47 instances), ``o:InformationTopic`` (30),
#: ``o:Procedure`` (9), ``o:MaintenanceIssue`` (6), ``o:Policy`` (3) and
#: ``o:PotabilityStatement`` (1) — prose topics the capability lane answers from their own
#: ``answerText``, not holdings a register question is read from.
#:
#: Re-measure with ``python scripts/register_reach.py --snapshot`` then ``--compare <before>``
#: before changing this tuple; the snapshot query reads it, so the two cannot diverge.
_RECORD_ROOTS: Tuple[str, ...] = ("Record", "IntervalRecord")

#: Every class the ontology declares beneath a record root. A building that adds its own
#: register subclasses one of these and is found with no code change.
_DISCOVER_QUERY = """
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX o: <http://ontosage.org/capabilities#>
SELECT DISTINCT ?cls WHERE {
  VALUES ?root { %s }
  ?cls rdfs:subClassOf+ ?root .
  FILTER(STRSTARTS(STR(?cls), "http://ontosage.org/capabilities#"))
}
""" % " ".join(
    f"o:{root}" for root in _RECORD_ROOTS
)


async def _discover_record_classes(select: Optional[RunSelect] = None) -> tuple:
    """Record class local names, read from the ontology rather than restated here.

    ``select`` is the graph to ask; the live one when omitted.
    """
    try:
        result = await (select or _graph_select)(_DISCOVER_QUERY, limit=200)
        if result.get("ok"):
            names = tuple(
                sorted(
                    {
                        str(row.get("cls", "")).rsplit("#", 1)[-1]
                        for row in (result.get("rows") or [])
                        if row.get("cls")
                    }
                    # Under RDFS a class is a subclass of itself, so a graph that infers returns
                    # the root as one of its own registers. It names none, and its label is the
                    # word "record": "what peak did Room 2.67 record?" was a register question.
                    - set(_RECORD_ROOTS)
                )
            )
            if names:
                return names
    except Exception as exc:  # pragma: no cover - a graph hiccup must not empty the list
        logger.debug(f"[record_registry] class discovery failed: {describe_exception(exc)}")
    return _FALLBACK_RECORD_CLASSES


#: ``COALESCE(?lay, "")`` because a class with NO lay terms leaves ?lay unbound on every row,
#: and an engine may raise on a DISTINCT aggregate over an unbound value (rdflib does) where
#: another skips it (GraphDB does). An empty string joins to the same "no lay terms" either way.
_QUERY = """
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX o: <http://ontosage.org/capabilities#>
SELECT ?cls (SAMPLE(?lbl) AS ?label) (COUNT(DISTINCT ?i) AS ?n)
       (GROUP_CONCAT(DISTINCT COALESCE(?lay, ""); SEPARATOR="|") AS ?lays) WHERE {
  VALUES ?cls { %s }
  ?i a ?cls .
  OPTIONAL { ?cls rdfs:label ?lbl }
  OPTIONAL { ?cls o:layTerms ?lay }
} GROUP BY ?cls
"""

#: The words the TBox marks as QUALIFIERS for a class (BUG-545), read separately so a class
#: with none still appears above.
_QUALIFIER_QUERY = """
PREFIX o: <http://ontosage.org/capabilities#>
SELECT ?cls (GROUP_CONCAT(DISTINCT ?q; SEPARATOR="|") AS ?quals) WHERE {
  VALUES ?cls { %s }
  ?cls o:qualifierTerms ?q .
} GROUP BY ?cls
"""

#: Lay terms for classes the building does NOT hold, so an absent system can still be
#: named. Read once from the TBox rather than from any building's data.
_LAY_QUERY = """
PREFIX o: <http://ontosage.org/capabilities#>
SELECT ?cls (GROUP_CONCAT(DISTINCT ?lay; SEPARATOR="|") AS ?lays) WHERE {
  VALUES ?cls { %s }
  ?cls o:layTerms ?lay .
} GROUP BY ?cls
"""


@dataclass(frozen=True)
class RecordClass:
    """A record class this building holds, and the words a question would use for it."""

    local_name: str
    label: str
    instances: int
    terms: Tuple[str, ...]
    #: Terms that name this class only when USED OF IT, not when they describe something
    #: else: "is the route approved?" is an approval question, "the approved schedule" is a
    #: schedule question. Declared in the TBox as ontosage:qualifierTerms (BUG-545).
    qualifiers: Tuple[str, ...] = ()


def plural_of(word: str) -> str:
    """English plural, enough for a class name or label.

    The y->ies rule needs a CONSONANT before the y: "warranty" becomes "warranties" but "survey"
    becomes "surveys", not "surveies" — which is what a naive rule produced, so "condition surveys"
    (the form anyone would type) matched nothing.

    MODULE-LEVEL AND PUBLIC SINCE 2026-10-01 because a second caller appeared. It was a closure
    inside `_terms_for`, so `absence_wording` wrote its own ``+ "s"`` and produced *"24 toilet
    facilitys"* in a sentence whose whole purpose is to correct the reader. One rule, one place.
    """
    if word.endswith("s"):
        return word
    if word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def _terms_for(
    local_name: str, label: str, lay: str = "", include_head_words: bool = True
) -> Tuple[str, ...]:
    """The words a question would use for this class — all of them declared, none derived.

    Three sources, every one in the ontology: the class's ``ontosage:layTerms``, its
    rdfs:label and its class name. Each is taken WHOLE, with only its plural added.

    **Nothing is derived from part of a phrase.** That rule cost three separate defects
    before it was stated plainly. "roof access permit" contributed a bare *roof*, and a
    competency question was answered from the permit register. "Work Order" contributed
    *work*, and "what is the procedure for hot works?" was declined as a missing register.
    Worst of all, ontosage:Booking is labelled "Room booking", which contributed a bare
    *room* — and every question naming a room, including two wayfinding questions, was
    pulled into the register lane. In English a compound noun's head is its LAST word, so
    the first word of a phrase names a different concept nearly every time.

    Short forms are not lost by this, because they are declared: the TBox lists "permit",
    "booking", "condition" and the rest as layTerms. That is the design — the ontology
    says what a thing is called, and a building that calls it something else says so in
    its own TTL. ``include_head_words`` is kept for callers that want the older, looser
    behaviour, and nothing uses it.
    """

    _plural = plural_of

    words: set = set()

    for seed in (label.lower().strip(), _CAMEL_RE.sub(" ", local_name).lower()):
        seed = seed.strip()
        if not seed:
            continue
        # The whole phrase and its plural, and NOTHING derived from part of it.
        # "work order" and "work orders" name one thing; "work" names something else.
        parts = seed.split()
        words.add(seed)
        words.add(" ".join(parts[:-1] + [_plural(parts[-1])]))

    # Declared lay terms are ALREADY the words people use, so they are taken whole and
    # never reduced to a head word. Reducing them was measured doing real damage: the
    # permit term "roof access permit" contributed a bare "roof", and "what competency is
    # required for the roof?" was then answered from the PERMIT register instead of the
    # competency one. A head word of a phrase is a different concept, not a shorter name
    # for the same one.
    for term in (lay or "").split("|"):
        term = term.strip().lower()
        if term:
            words.add(term)

    return tuple(sorted(w for w in words if len(w) > 3))


async def _load_id_prefixes(found: List[RecordClass]) -> None:
    """Read which id prefix each held class uses, so an id in a question can select its register.

    Best effort and non-fatal: a graph that cannot answer leaves the index as it was, and
    selection falls back to the word scoring it used before.
    """
    global _ID_PREFIXES
    if not found:
        return
    try:
        from orchestrator.services.ontology_manager import run_sparql_select

        values = " ".join(f"o:{r.local_name}" for r in found)
        result = await run_sparql_select(
            _ID_PREFIX_QUERY % {"values": values}, limit=len(found) * 4 + 8
        )
        if not result.get("ok"):
            return
        index = index_id_prefixes(
            (str(row.get("cls") or "").rsplit("#", 1)[-1], str(row.get("prefix") or ""))
            for row in (result.get("rows") or [])
        )
        if index:
            _ID_PREFIXES = index
            logger.info(
                "[record_registry] id prefixes: "
                + ", ".join(f"{p}={sorted(n)[0]}" for p, n in sorted(index.items()) if len(n) == 1)[
                    :400
                ]
            )
    except Exception as exc:  # pragma: no cover - selection still works without the index
        logger.debug(f"[record_registry] id prefixes unavailable: {describe_exception(exc)}")


async def read_record_classes(select: Optional[RunSelect] = None) -> List[RecordClass]:
    """The record classes a graph holds instances of, read through ``select``.

    The reading half of `record_classes`, with no cache and no side effect on this module's
    routing state (the id-prefix index, the compiled patterns): the facet catalogue reads the
    same classes, the same way, from whichever graph it was handed, and must not rewrite what
    the live router selects by. ``select`` defaults to the live graph.

    RAISES when the instance counts cannot be read, so a caller can tell "this graph holds no
    record class" from "this graph could not be asked" -- two facts an empty list would merge.
    """
    run = select or _graph_select
    known = await _discover_record_classes(select)
    values = " ".join(f"o:{c}" for c in known)
    found: List[RecordClass] = []
    result = await run(_QUERY % values, limit=len(known) + 1)
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or "SPARQL select failed")
    for row in result.get("rows") or []:
        cls = str(row.get("cls") or "")
        try:
            count = int(str(row.get("n") or "0"))
        except ValueError:
            count = 0
        if not cls or count <= 0:
            continue
        local = cls.rsplit("#", 1)[-1]
        label = str(row.get("label") or "") or local
        lays = str(row.get("lays") or "")
        found.append(RecordClass(local, label, count, _terms_for(local, label, lays)))
    if found:
        quals = await run(_QUALIFIER_QUERY % values, limit=len(known) + 1)
        by_class = {
            str(r.get("cls") or "").rsplit("#", 1)[-1]: tuple(
                sorted(
                    {q.strip().lower() for q in str(r.get("quals") or "").split("|") if q.strip()}
                )
            )
            for r in (quals.get("rows") or [] if quals.get("ok") else [])
        }
        found = [
            replace(r, qualifiers=by_class[r.local_name]) if by_class.get(r.local_name) else r
            for r in found
        ]
    return found


async def record_classes(namespace: str = "") -> List[RecordClass]:
    """The record classes the active building holds instances of, cached briefly."""
    key = namespace or "_active"
    hit = _CACHE.get(key)
    if hit and (time.monotonic() - hit[0]) < _TTL_SECONDS:
        return hit[1]
    statements: Optional[int] = None
    if hit:
        # Whoever asks while this call looks uses the held copy, and does not read it as well.
        _CACHE[key] = (time.monotonic(), hit[1])
        statements = await repository_fingerprint()
        read_with, read_at = _READ_AT.get(key, (None, 0.0))
        unchanged = statements is not None and statements == read_with
        if unchanged and time.monotonic() - read_at < _LONGEST_SECONDS:
            return hit[1]

    try:
        found = await read_record_classes()
    except Exception as exc:
        logger.debug(f"[record_registry] could not read record classes: {exc}")
        # An unreachable graph must not make every register question route as if the
        # building held nothing — return the last known answer rather than a wrong one.
        return hit[1] if hit else []

    _CACHE[key] = (time.monotonic(), found)
    _READ_AT[key] = (statements, time.monotonic())
    await _load_id_prefixes(found)
    if _label_rule_enabled():
        await _load_record_labels(found)
    else:
        _LABEL_INDEX.clear()
    _warm_patterns(term for record in found for term in record.terms)
    logger.info(
        "[record_registry] %s",
        ", ".join(f"{r.local_name}={r.instances}" for r in found) or "no record classes held",
    )
    return found


#: The AMENITY classes this building holds instances of — the other half of "what the building
#: holds", read from the same graph by the same query and kept OUT of `_RECORD_ROOTS`.
#:
#: BUG-1333: the false-absence guard consults `record_classes` only, so *"None of the recorded
#: series refers to a toilet, restroom, or accessibility facility"* stood over a graph holding 24
#: ``o:ToiletFacility``, 18 ``o:AccessibilityFeature`` and 16 ``o:DrinkingWater``. The guard RAN —
#: ``describes_retrieval_wide()`` returns True on that text, measured — and `held_record_class`
#: could not name a class, because a toilet is reachable only from ``o:Amenity``/``o:Capability``.
#: ``o:AccessibleRoute`` IS an ``o:Record``, so a route question was protected and a toilet
#: question was not.
#:
#: This is the SECOND SOURCE rather than a third root, because the measurement in `_RECORD_ROOTS`
#: says a third root costs 251 new by-name declines and 47 register moves to gain 20 questions.
#: The classes come back as ordinary `RecordClass` objects, so every scorer in this module works on
#: them unchanged — no second matcher, which is the mistake BUG-947 recorded (a decline's pointer
#: and a register's selector using different matchers, and the pointer being the better one).
#:
#: ``FILTER(?cls != o:Amenity)`` because GraphDB's RDFS ruleset materialises
#: ``?c rdfs:subClassOf ?c``: without it the umbrella class itself is returned with 71 instances
#: and the label "Amenity", and a note naming *amenity records* tells a reader nothing.
_AMENITY_DISCOVER_QUERY = """
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX o: <http://ontosage.org/capabilities#>
SELECT DISTINCT ?cls WHERE {
  ?cls rdfs:subClassOf+ o:Amenity .
  FILTER(?cls != o:Amenity)
  FILTER(STRSTARTS(STR(?cls), "http://ontosage.org/capabilities#"))
}
"""

#: The amenity cache is keyed apart from the record cache so neither can evict the other, and
#: `clear_cache` empties both.
_AMENITY_CACHE: Dict[str, Tuple[float, List["RecordClass"]]] = {}


async def held_amenity_classes(namespace: str = "") -> List["RecordClass"]:
    """The amenity classes this building holds instances of, cached briefly.

    Same shape as `record_classes` and deliberately NOT merged into it: these classes drive the
    honesty guards, never routing. An empty list is returned when the graph cannot be read, and an
    empty list means "nothing known", never "nothing held" — a caller may withhold a correction on
    it and must never assert an absence from it.
    """
    key = namespace or "_active"
    hit = _AMENITY_CACHE.get(key)
    if hit and (time.monotonic() - hit[0]) < _TTL_SECONDS:
        return hit[1]

    found: List[RecordClass] = []
    try:
        from orchestrator.services.ontology_manager import run_sparql_select

        discovered = await run_sparql_select(_AMENITY_DISCOVER_QUERY, limit=200)
        if not discovered.get("ok"):
            raise RuntimeError(discovered.get("error") or "amenity class discovery failed")
        names = sorted(
            {
                str(row.get("cls", "")).rsplit("#", 1)[-1]
                for row in (discovered.get("rows") or [])
                if row.get("cls")
            }
        )
        if not names:
            return hit[1] if hit else []
        values = " ".join(f"o:{name}" for name in names)
        result = await run_sparql_select(_QUERY % values, limit=len(names) + 1)
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "amenity count select failed")
        for row in result.get("rows") or []:
            cls = str(row.get("cls") or "")
            try:
                count = int(str(row.get("n") or "0"))
            except ValueError:
                count = 0
            if not cls or count <= 0:
                continue
            local = cls.rsplit("#", 1)[-1]
            label = str(row.get("label") or "") or local
            found.append(
                RecordClass(
                    local, label, count, _terms_for(local, label, str(row.get("lays") or ""))
                )
            )
    except Exception as exc:
        logger.debug(f"[record_registry] could not read amenity classes: {describe_exception(exc)}")
        return hit[1] if hit else []

    _AMENITY_CACHE[key] = (time.monotonic(), found)
    _warm_patterns(term for amenity in found for term in amenity.terms)
    logger.info(
        "[record_registry] amenities %s",
        ", ".join(f"{r.local_name}={r.instances}" for r in found) or "none held",
    )
    return found


#: A term matched inside a hyphenated compound counts, but for less. "contract-fixed" is a
#: kind of SPEND, not a mention of a contract -- measured live, that one word sent
#: "what proportion of spend is planned, reactive, statutory, contract-fixed or demand-led"
#: to the Contract register instead of CostLine. DISCOUNTED rather than rejected, because
#: rejecting outright would lose real matches in a building that hyphenates compound names.
_COMPOUND_WEIGHT = 0.25


def _term_score(term: str, low: str) -> float:
    """How strongly `term` is evidence that this question is about its class.

    Longer terms are stronger: "permission group" is better evidence than "access", which
    appears in half the corpus. A multi-word term is stronger again, because two words
    landing together is far less likely to be coincidence than one common noun.
    """
    best = 0.0
    for m in _term_pattern(term).finditer(low):
        weight = float(len(term)) * (2.0 if " " in term else 1.0)
        before = low[m.start() - 1] if m.start() else " "
        after = low[m.end()] if m.end() < len(low) else " "
        if before == "-" or after == "-":
            weight *= _COMPOUND_WEIGHT
        best = max(best, weight)
    return best


#: English function words. A qualifier followed by one of these (or by nothing) is used
#: predicatively or as a verb — "is it approved?", "approved by whom", "who approved the
#: budget" — and still names its class. Followed by any other word it is describing that
#: word: "approved schedule", "confirmed fire-warden coverage", "verified alternative".
#: Grammar, not building vocabulary, so it holds for every building.
_FUNCTION_WORDS = frozenset(
    "the a an this that these those it its their his her my our your any all each every some "
    "no not by for to of in on at under with since before after until from against within as "
    "and or but so if when yet now today already still recently".split()
)

#: The word after a qualifier, skipping spaces, quotes and an opening bracket.
_FOLLOWING_WORD_RE = re.compile(r"[\s\"'(]*([a-z][a-z0-9]*)")


def _qualifier_score(term: str, low: str) -> float:
    """`_term_score` for a declared qualifier: nothing when it describes another noun (BUG-545).

    Measured on the 4,060-question stakeholder corpus: ApprovalRecord declared "approved",
    "confirmed", "verified", "authorised" and "evidenced" as lay terms, so it was the top
    register for questions that merely used them as adjectives — "which systems started late
    against today's APPROVED schedule" was answered from approvals as "APR-010 started 1 day
    late", and "which zones lack CONFIRMED fire-warden coverage" as "none of the occupied zones
    have coverage", an absence in the wrong register stated as a fact about fire safety.
    """
    best = 0.0
    for m in _term_pattern(term).finditer(low):
        following = _FOLLOWING_WORD_RE.match(low[m.end() :])
        if following and following.group(1) not in _FUNCTION_WORDS:
            continue  # attributive: it describes the next word, not this class
        best = max(best, _term_score(term, low[m.start() - 1 : m.end() + 1]))
    return best


#: The id prefixes each held class uses, read from the records themselves: {"CLN": "CleaningTask"}.
#: Refreshed with the class cache; empty until a graph read fills it, and empty for a building
#: whose records carry no identifier — in both cases selection is exactly what it was before.
_ID_PREFIXES: Dict[str, Set[str]] = {}

#: A token shaped like a record id: letters, a separator, then more of either. CLN-0010, WS-28,
#: PTW-2026-0416, CIRC-06, CMP-ROOF.
#:
#: What keeps ordinary hyphenated English out is ``_looks_like_an_id`` rather than the pattern:
#: a token qualifies when it carries a digit or is written in capitals, so "Wi-Fi", "step-free",
#: "out-of-hours" and "high-risk" never reach the index — and a register whose ids are words
#: (the competency requirements are CMP-ROOF, CMP-HV) is still reachable by them.
_RECORD_ID_RE = re.compile(r"(?<![\w-])([A-Za-z]{2,10})[-/]([A-Za-z0-9][\w-]*)")


def _looks_like_an_id(token: str) -> bool:
    """A record id is written with a digit in it, or in capitals. Ordinary words are neither."""
    return any(ch.isdigit() for ch in token) or token.upper() == token


#: The prefix of every record id a held class uses, counted by the graph. REPLACE computes the
#: prefix there, so one row comes back per (class, prefix) instead of one per record.
#:
#: A PARENT CLASS IS NOT A HOLDER OF ITS CHILDREN'S IDS. The graph infers, so every warranty is also
#: an IntervalRecord, and "?i a o:IntervalRecord" returned WTY-, INC-, PTW-, TS-, WO-, BK- and
#: thirteen more prefixes under BOTH the specific class and its parent. Nineteen prefixes read as
#: shared, "shared" decides nothing, and every register built on IntervalRecord silently lost its
#: id selection while the ones built on Record kept it (measured live 2026-09-19: "Who is the
#: recorded owner of INC-2026-011?" and "What is the asset of WTY-BMS-2024?" selected nothing,
#: "Who owns CLN-0010?" worked). The NOT EXISTS drops a class that has a held subclass.
_ID_PREFIX_QUERY = """
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX o: <http://ontosage.org/capabilities#>
SELECT ?cls ?prefix (COUNT(?i) AS ?n) WHERE {
  VALUES ?cls { %(values)s }
  FILTER NOT EXISTS { VALUES ?sub { %(values)s } ?sub rdfs:subClassOf+ ?cls . FILTER(?sub != ?cls) }
  ?i a ?cls ; o:recordId ?id .
  BIND(REPLACE(STR(?id), "^([A-Za-z]+).*$", "$1") AS ?prefix)
  FILTER(?prefix != STR(?id))
} GROUP BY ?cls ?prefix
"""


#: The record roots the ontology declares; never the register an id belongs to.
_ROOT_CLASSES = frozenset({"Record", "IntervalRecord"})


def index_id_prefixes(rows: Iterable[Tuple[str, str]]) -> Dict[str, Set[str]]:
    """{prefix: {class local names}} from (class, prefix) pairs, upper-cased."""
    index: Dict[str, Set[str]] = {}
    for local_name, prefix in rows:
        clean = str(prefix or "").strip().upper()
        if clean and local_name:
            index.setdefault(clean, set()).add(str(local_name))
    return index


def class_for_record_id(
    query: str,
    classes: List[RecordClass],
    prefixes: Optional[Dict[str, Set[str]]] = None,
) -> Optional[RecordClass]:
    """The register whose own records carry the id this question names (BUG: wave 5).

    Scored live on the register oracle: 19 of 94 answers were wrong and most named a record by
    its id. "Who owns CLN-0010?" reached the APPROVALS register — which then said, honestly and
    uselessly, that it does not record CLN-0010 — while the cleaning-task register holds that row
    with the owner "Caretaking Supervisor"; "What is the name of WS-28?" was answered "I don't
    have that specific information" over a register holding WS-28 = "Meeting room 5.18".

    An id is DATA, not vocabulary: the prefixes come from the records themselves, so a building
    that names its rows differently is served without a line of configuration. A prefix two
    registers share decides nothing and the ordinary scoring runs — as it does for CL (cost
    lines) against CLN (cleaning tasks), which are different prefixes and must stay apart.
    """
    index = _ID_PREFIXES if prefixes is None else prefixes
    if not index:
        return None
    by_name = {record.local_name: record for record in classes}
    for match in _RECORD_ID_RE.finditer(query or ""):
        if not _looks_like_an_id(match.group(0)):
            continue
        holders = {n for n in index.get(match.group(1).upper(), set()) if n in by_name}
        if len(holders) > 1:
            holders -= _ROOT_CLASSES  # a parent shares every id with its child, and names neither
        if len(holders) == 1:
            return by_name[next(iter(holders))]
    return None


#: Which register holds a record of a given NAME: {normalised label: {class local names}}.
#: Read from the records themselves, refreshed with the class cache. It stays empty while
#: ``RECORD_LABEL_SELECTS_REGISTER`` is off, and selection is then exactly what it was before.
_LABEL_INDEX: Dict[str, Set[str]] = {}

#: How often the label rule decided a register, and how often it found a name two registers
#: share and decided nothing. A rule that acts quietly needs a count of how often it acted.
_LABEL_RULE_COUNTS: Dict[str, int] = {"selected": 0, "shared": 0}

#: A label shorter than this, or of one word, is a common noun before it is a record's name
#: ("Reception", "Atrium", "Lift"). It can still be reached by the class vocabulary.
_MIN_LABEL_CHARS = 10
_MIN_LABEL_WORDS = 2

#: The label of every record of a held class. The NOT EXISTS is the one `_ID_PREFIX_QUERY`
#: carries, for the same reason: the graph infers, so without it every record's name would
#: also be listed under its parent class and every name would read as shared.
_LABEL_QUERY = """
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX o: <http://ontosage.org/capabilities#>
SELECT DISTINCT ?cls ?label WHERE {
  VALUES ?cls { %(values)s }
  FILTER NOT EXISTS { VALUES ?sub { %(values)s } ?sub rdfs:subClassOf+ ?cls . FILTER(?sub != ?cls) }
  ?i a ?cls ; rdfs:label ?label .
}
"""

#: The names of the building's physical things. A record that is named exactly as a room, a
#: piece of equipment or a point is named after the thing, and a question using that name is
#: more often about the thing ("how warm is the staff common room?") than about the record.
_PHYSICAL_LABEL_QUERY = """
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX brick: <https://brickschema.org/schema/Brick#>
SELECT DISTINCT ?label WHERE {
  VALUES ?root { brick:Location brick:Equipment brick:Point }
  ?thing a ?root ; rdfs:label ?label .
}
"""

_LABEL_NOISE_RE = re.compile(r"[^a-z0-9]+")


def normalise_label(text: str) -> str:
    """A name as it is compared: lower case, with every run of punctuation or space as one space."""
    return _LABEL_NOISE_RE.sub(" ", (text or "").lower()).strip()


#: The words that can follow a record's name when the name is the thing being asked about:
#: the end of the question, a function word, an auxiliary, or a word that asks for a date.
#: Any other following word makes the name describe that word ("fire safety ASSETS"), which
#: is the test `_qualifier_score` applies to a qualifier term.
_AFTER_A_NAME = _FUNCTION_WORDS | frozenset(
    "is are was were be been being has have had does do did will would should can could may "
    "might must need needs needed get gets got last next due again".split()
)


def index_record_labels(
    rows: Iterable[Tuple[str, str]], taken_names: Iterable[str] = ()
) -> Dict[str, Set[str]]:
    """{normalised label: {class local names}} from (class, label) pairs.

    Left out: a label of one word or under ten characters, and a label that is, or sits whole
    inside, one of ``taken_names``: the names of rooms, equipment and points, and the words
    the registers themselves are called by. Measured before this was added (4,060-question
    bank): a department labelled "Fire safety" took eight questions about fire safety assets,
    approvals and competencies away from their own registers.
    """
    taken = " | ".join(f" {normalise_label(name)} " for name in taken_names)
    index: Dict[str, Set[str]] = {}
    for local_name, label in rows:
        clean = normalise_label(label)
        if len(clean) < _MIN_LABEL_CHARS or len(clean.split()) < _MIN_LABEL_WORDS:
            continue
        if not local_name or f" {clean} " in taken:
            continue
        index.setdefault(clean, set()).add(str(local_name))
    return index


async def build_record_label_index(found: List[RecordClass]) -> Optional[Dict[str, Set[str]]]:
    """The name of every held record, by the register that holds it; None when the graph cannot say.

    RETURNED, not installed. The pipeline's selector reads the module's own index, which is
    filled only when ``RECORD_LABEL_SELECTS_REGISTER`` is on (`_load_record_labels`). A caller
    with its own switch (the second attempt's records tool) passes this to
    ``class_for_record_label(..., labels=...)`` and leaves the pipeline's selection untouched.
    """
    if not found:
        return None
    try:
        from orchestrator.services.ontology_manager import run_sparql_select

        values = " ".join(f"o:{r.local_name}" for r in found)
        total = sum(r.instances for r in found)
        result = await run_sparql_select(_LABEL_QUERY % {"values": values}, limit=total * 2 + 64)
        if not result.get("ok"):
            return None
        things = await run_sparql_select(_PHYSICAL_LABEL_QUERY, limit=50000)
        physical = [str(row.get("label") or "") for row in (things.get("rows") or [])]
        vocabulary = [term for record in found for term in record.terms]
        index = index_record_labels(
            (
                (str(row.get("cls") or "").rsplit("#", 1)[-1], str(row.get("label") or ""))
                for row in (result.get("rows") or [])
            ),
            (physical if things.get("ok") else []) + vocabulary,
        )
        logger.info(
            f"[record_registry] record names: {len(index)} usable of "
            f"{len(result.get('rows') or [])} labels; {len(physical)} physical names and "
            f"{len(vocabulary)} register words set aside"
        )
        return index
    except Exception as exc:  # pragma: no cover - selection still works without the index
        logger.debug(f"[record_registry] record names unavailable: {describe_exception(exc)}")
        return None


async def _load_record_labels(found: List[RecordClass]) -> None:
    """Read the name of every held record, so a name in a question can select its register.

    Best effort and non-fatal, like `_load_id_prefixes`: a graph that cannot answer leaves the
    index as it was.
    """
    global _LABEL_INDEX
    index = await build_record_label_index(found)
    if index is not None:
        _LABEL_INDEX = index


def _label_rule_enabled() -> bool:
    """Whether a record's name may select its register (``RECORD_LABEL_SELECTS_REGISTER``)."""
    try:
        from shared.config import settings

        return bool(getattr(settings, "RECORD_LABEL_SELECTS_REGISTER", False))
    except Exception:  # pragma: no cover - a module loaded without the settings keeps it off
        return False


def label_rule_counts() -> Dict[str, int]:
    """How often the label rule selected a register, and how often a shared name decided nothing."""
    return dict(_LABEL_RULE_COUNTS)


def _names_the_subject(label: str, low: str) -> bool:
    """Whether some occurrence of ``label`` in ``low`` is followed by nothing or by a word in
    `_AFTER_A_NAME`. Both are normalised and ``low`` is padded with one space each side."""
    needle = f" {label} "
    start = low.find(needle)
    while start != -1:
        rest = low[start + len(needle) :].split(" ", 1)[0]
        if not rest or rest in _AFTER_A_NAME:
            return True
        start = low.find(needle, start + 1)
    return False


def class_for_record_label(
    query: str,
    classes: List[RecordClass],
    labels: Optional[Dict[str, Set[str]]] = None,
) -> Optional[RecordClass]:
    """The register that holds a record the question names in full.

    Measured on the keyed benchmark (24 December 2026): of 24 questions naming a record and
    asking for one of its dates, 9 were answered. "When was the atrium amplifier last
    completed?" selected the service schedule on "last completed", which then said, truthfully
    and uselessly, that it holds no atrium amplifier, while the AV register holds a record of
    exactly that name with the date on it.

    A name is DATA, as an id is (`class_for_record_id`): it comes from the records, so a
    building that names its rows differently needs no configuration. The longest name in the
    question decides. A name two registers share decides nothing and the ordinary scoring runs.

    The name must be what is asked about, not a description of the next word: "the fire
    safety ASSETS" does not name the department called Fire safety (`_AFTER_A_NAME`).
    """
    index = _LABEL_INDEX if labels is None else labels
    if not index:
        return None
    by_name = {record.local_name: record for record in classes}
    low = f" {normalise_label(query)} "
    best_len, holders = 0, set()
    for label, names in index.items():
        if len(label) < best_len or f" {label} " not in low:
            continue
        if not _names_the_subject(label, low):
            continue
        held = {n for n in names if n in by_name}
        if not held:
            continue
        if len(label) > best_len:
            best_len, holders = len(label), set(held)
        else:
            holders |= held
    if len(holders) > 1:
        holders -= _ROOT_CLASSES  # a parent shares every name with its child, and names neither
    if len(holders) == 1:
        if labels is None:
            _LABEL_RULE_COUNTS["selected"] += 1
        return by_name[next(iter(holders))]
    if holders and labels is None:
        _LABEL_RULE_COUNTS["shared"] += 1
    return None


def held_record_class(query: str, classes: List[RecordClass]) -> Optional[RecordClass]:
    """The record class this question is about, when the building holds one.

    AN ID NAMED IN THE QUESTION WINS, before any word is scored: the register that holds
    CLN-0010 is the one that can answer a question about CLN-0010, whatever the other words
    happen to match (``class_for_record_id``).

    A RECORD'S NAME DOES THE SAME when ``RECORD_LABEL_SELECTS_REGISTER`` is on
    (``class_for_record_label``); with it off the name index is empty and nothing changes.

    SCORED, not first-match. This used to return the first class whose vocabulary matched,
    in whatever order SPARQL happened to return them -- so a question naming several
    registers went to whichever the graph listed first, and the routing was not even
    deterministic between runs. Harmless while twelve classes existed and increasingly wrong
    as registers were added: measured on live questions, "contract-fixed" reached Contract
    instead of CostLine, and a shift-handover question reached HandoverRecord instead of
    PatrolCheckpoint.

    Ties break on the class name, never on row order, so the same question routes the same
    way twice.
    """
    by_id = class_for_record_id(query, classes)
    if by_id is not None:
        return by_id
    by_label = class_for_record_label(query, classes)
    if by_label is not None:
        return by_label
    ranked = rank_record_classes(query, classes)
    return ranked[0][1] if ranked else None


#: How strongly a SECOND register must score, relative to the best, to count as genuinely
#: named by the question rather than incidentally brushed by one shared word.
#:
#: 0.5 is deliberately high. "Which transition needs the larger travel and setup time?"
#: names CirculationTime and WorkspaceProfile at comparable strength — both halves are in
#: the question. A question that merely mentions "room" while asking about permits scores
#: the second register far below this, and picking it up would undo the whole point of
#: scoring: a register lane that hands over two registers whenever any word matches is the
#: first-match behaviour this function replaced, wearing a different coat.
SECOND_REGISTER_SHARE = 0.5


def _only_modifies(term: str, low: str) -> bool:
    """True when every occurrence of `term` is the FIRST element of a hyphenated compound.

    The minimum evidence a register needs (BUG-693). In English a compound's head is its
    LAST element — the rule `_terms_for` already states for phrases — so a term that opens a
    compound is describing the word after it: "post-work test" is a test, "lecture-capture
    endpoint" is AV kit, "warranty-return parts" are parts, "permission-controlled evidence
    package" is a report. As the head it still names a kind of the thing: "clinical-waste
    points" are waste points, "student-bookable room" is a bookable room.

    The score is untouched — `_COMPOUND_WEIGHT` still counts such a hit, discounted, when
    other evidence names the same class. It just cannot select a register on its own.

    MEASURED, and the trade-off is the reason this rule is this narrow (2,960 catalogue
    questions, scripts/register_reach.py, guard set 0 violations):

    * this rule removes 21 of 1,140 selections; read, all 21: 1 right, 6 partial, 14 wrong;
    * every blunter floor removed more right answers than it was worth. A score floor of 5
      (no 4-letter bare word or compound-only hit alone) removed 80: 16 right, 24 partial,
      40 wrong. A floor relative to question length (0.055/char) removed 245, the 165 beyond
      the floor reading 8 right, 13 partial, 19 wrong of 40. Refusing any single bare word
      would remove 724 and breaks 11 guard questions; a sample of those read 19 right, 16
      partial, 24 wrong of 59.

    Bare single words are not separable by length or score: "talk", "skip" and "bins" are
    right far more often than "cost", "seat" and "post", which are the same length. That
    separation is vocabulary, and belongs in the TBox, not in a threshold here.
    """
    ends = [m.end() for m in _term_pattern(term).finditer(low)]
    return bool(ends) and all(end < len(low) and low[end] == "-" for end in ends)


def rank_record_classes(query: str, classes: List[RecordClass]) -> List[Tuple[float, RecordClass]]:
    """Every class this question scores against, strongest first.

    Ties break on class name, never on row order, so the same question ranks the same way
    twice — the property `held_record_class` was written to guarantee and which this
    function now owns for both callers.
    """
    low = f" {(query or '').lower()} "
    scored: List[Tuple[float, RecordClass]] = []
    for record in classes:
        quals = set(getattr(record, "qualifiers", ()) or ())
        total = 0
        named = False
        for term in record.terms:
            score = _qualifier_score(term, low) if term in quals else _term_score(term, low)
            total += score
            if score > 0 and not named:
                named = not _only_modifies(term, low)
        # BUG-693: a class is ranked only when at least one of its terms NAMES something in
        # the question. See `_only_modifies` for what that excludes and what it measured.
        if total > 0 and named:
            scored.append((total, record))
    # DOOR-RECORD QUESTIONS NAME THE DOOR-EVENT REGISTER (BUG-1429). "Which doors do you have
    # records for?" contains no word of any class's vocabulary -- the door-event class declares
    # "door events" and "access log", not "doors" -- so nothing was ranked, and the metadata lane
    # answered with the nearest record it could find (a refuge point). The shape is decided once,
    # in the routing contract, and the class it names is the TBox's own AccessEvent.
    from orchestrator.services.routing_contract import door_records_question  # local: no cycle

    if door_records_question(query or ""):
        scored = _door_records_to_the_event_register(scored, classes)
    scored = _compound_head_breaks_a_tie(scored, low)
    return sorted(scored, key=lambda pair: (-pair[0], pair[1].local_name))


def _term_spans(term: str, low: str) -> List[Tuple[int, int]]:
    pat = re.compile(r"(?<![\w-])" + re.escape(term.lower()) + r"s?(?![\w-])")
    return [m.span() for m in pat.finditer(low)]


def _compound_head_breaks_a_tie(
    scored: List[Tuple[float, "RecordClass"]], low: str
) -> List[Tuple[float, "RecordClass"]]:
    """In a noun compound the LAST noun is the head, so it wins a tie (2026-11-07).

    "When does the cleaning contract expire?" scored the cleaning-task and contract registers
    8.0 each, the tie broke on class name, and the cleaning-task register answered a question
    about a contract. A "cleaning contract" is a contract. Only a TIE at the top is touched, and
    only when one tied class's term DIRECTLY follows another's ("cleaning contract", not "the
    contract for cleaning"), so every ranking that is not a tie between compound halves stands.
    """
    if len(scored) < 2:
        return scored
    top = max(s for s, _ in scored)
    tied = [r for s, r in scored if s == top]
    if len(tied) < 2:
        return scored
    spans = {r.local_name: [sp for t in r.terms for sp in _term_spans(t, low)] for r in tied}
    heads = set()
    for a in tied:
        for b in tied:
            if a is b:
                continue
            if any(
                re.fullmatch(r"[\s-]", low[ea:sb]) is not None
                for _sa, ea in spans[a.local_name]
                for sb, _eb in spans[b.local_name]
                if sb > ea
            ):
                heads.add(b.local_name)
    if len(heads) != 1:
        return scored
    return [(s + 0.5 if r.local_name in heads and s == top else s, r) for s, r in scored]


#: The TBox class that holds door-event records (ontosage_schema.ttl, AccessEvent).
_DOOR_EVENT_CLASS = "AccessEvent"


def _door_records_to_the_event_register(
    scored: List[Tuple[float, "RecordClass"]], classes: List["RecordClass"]
) -> List[Tuple[float, "RecordClass"]]:
    """Rank the held door-event class first for a door-record question, when the building holds it.

    Only a HELD class can be named: `classes` is what the building holds, so an absent door-event
    register leaves the ranking as it was rather than inventing a record. Scored one point above the
    strongest other class, so it wins the top rank without rewriting any other class's score.
    """
    event = next((r for r in classes if r.local_name == _DOOR_EVENT_CLASS), None)
    if event is None:
        return scored
    top = max((s for s, _ in scored), default=0.0)
    others = [(s, r) for s, r in scored if r.local_name != _DOOR_EVENT_CLASS]
    return others + [(top + 1.0, event)]


def second_record_class(
    query: str, classes: List[RecordClass], primary: RecordClass
) -> Optional[RecordClass]:
    """A SECOND register the question names, or None (CAVEAT-432).

    A question can be about two registers at once and be unanswerable from either alone:

        "Which transition needs the larger travel and setup time?"
            travel  -> CirculationTime
            setup   -> WorkspaceProfile

    Handing over one produced a confident half-answer — "we don't have explicit travel-time
    data" — from a building that holds it in the register next door.

    Deliberately at most ONE extra, and only when it scores at least half the primary.
    Two registers is a question spanning two things; three is a question the scorer has
    failed to understand, and handing over the building's whole record layer would be the
    prompt-size failure BUG-433 already cost an empty completion.
    """
    ranked = rank_record_classes(query, classes)
    if len(ranked) < 2:
        return None
    best_score = ranked[0][0]
    low = f" {(query or '').lower()} "
    primary_terms = [t for t in primary.terms if _term_score(t, low) > 0]
    for score, record in ranked[1:]:
        if record.local_name == primary.local_name:
            continue
        if score < best_score * SECOND_REGISTER_SHARE:
            return None
        # BUG-1443: a term the question matches only INSIDE a longer phrase the primary
        # already claims is the same words, not a second register. "fire risk assessment"
        # (ComplianceCheck) contains "risk assessment" (RiskAssessment), and merging that
        # register in put non-fire assessments beside the fire reviews.
        own = [t for t in record.terms if _term_score(t, low) > 0]
        if own and all(any(t != p and t in p for p in primary_terms) for t in own):
            continue
        return record
    return None


#: Terms for every record class the ontology DEFINES, used to NAME what a building is
#: missing. Seeded from the class names and enriched from the TBox's declared layTerms on
#: first use, so adding a class to the ontology is all it takes.
#:
#: Head words are DELIBERATELY excluded here, unlike the held-class vocabulary. Matching
#: is asymmetric because the consequences are: claiming a question for a class the
#: building HOLDS sends it to data that exists and is checkable, while claiming one for an
#: ABSENT class produces a decline and costs a real answer. Measured — WorkOrder
#: contributed a bare "work", and "what is the procedure for hot works?" was declined as a
#: missing work-order register when the permit document answers it.
_ALL_CLASS_TERMS: Dict[str, Tuple[str, ...]] = {
    name: _terms_for(name, _CAMEL_RE.sub(" ", name), include_head_words=False)
    for name in _FALLBACK_RECORD_CLASSES
}
_LAY_LOADED = False

#: Record classes whose records live in a REGISTERED EVENTS STORE rather than in the graph
#: (BUG-670). Refreshed by `load_lay_terms` on every call; empty until then, and empty when
#: no events store is registered — which is exactly the old behaviour.
#:
#: The TBox says so in as many words (Module J): instances of IntervalRecord subclasses "live
#: in each building's events store, NOT as per-event triples". Counting graph instances alone
#: therefore told users "this building holds no anomaly event records" while the store held
#: ~185,600 scanner episodes, the latest dated that day. The graph was only half the question.
_EVENT_STORE_CLASSES: FrozenSet[str] = frozenset()


def _name_forms(name: str) -> Set[str]:
    """Lowercase forms a class name or an event kind is written in, for joining the two.

    The events store names its kinds in lowercase without the class suffix ("anomaly",
    "workorder", "access", "booking" — see mysql_events_adapter), and the query service names
    what it answers after them ("anomaly_summary", "bookings_list"). Both vocabularies are
    derived from the class names, so the join is on the name, never on a list kept here.
    """
    base = name.lower().split("_", 1)[0]
    forms = {base}
    if base.endswith("event") and len(base) > len("event"):
        forms.add(base[: -len("event")])
    if base.endswith("s") and not base.endswith("ss"):
        forms.add(base[:-1])
    return forms


def event_store_record_classes(class_names, event_kinds) -> FrozenSet[str]:
    """The record classes an events store's declared kinds name.

    ``event_kinds`` are the kinds the events query service can ANSWER. A class the store
    merely has rows for, but that nothing answers, stays absent: telling a user "no such
    records" is closer to the truth than routing them to a lane that cannot read the rows.
    """
    kind_forms: Set[str] = set()
    for kind in event_kinds or ():
        kind_forms |= _name_forms(str(kind))
    return frozenset(name for name in class_names or () if _name_forms(name) & kind_forms)


def events_store_registered() -> bool:
    """Whether the active building registers an events store that can be queried.

    Configuration decides it: the adapter registry is built from building.yaml's storage list
    and database_registry.yaml. A registry lookup falls back to the DEFAULT adapter for an
    unregistered key, so a store counts as registered only when the adapter it returns can build
    an events query. A lookup, never a connection: an unreachable store still counts, and the
    query that reads it is what finds out.
    """
    from orchestrator.services.adapters.registry import adapter_registry
    from orchestrator.services.event_query_service import EVENTS_STORE_KEY

    adapter = adapter_registry.get(EVENTS_STORE_KEY)
    return adapter is not None and callable(getattr(adapter, "build_overlap_window", None))


def _refresh_event_store_classes() -> None:
    """Re-read which record classes the registered events store answers (BUG-670).

    Configuration decides it (`events_store_registered`), and the kinds come from the events
    query service's own classifier.
    """
    global _EVENT_STORE_CLASSES
    try:
        from orchestrator.services.event_query_service import _KIND_RES

        registered = events_store_registered()
        _EVENT_STORE_CLASSES = (
            event_store_record_classes(tuple(_ALL_CLASS_TERMS), [kind for kind, _ in _KIND_RES])
            if registered
            else frozenset()
        )
    except Exception as exc:  # pragma: no cover - an unreadable registry keeps the old rule
        logger.debug(f"[record_registry] events store unavailable: {describe_exception(exc)}")
        _EVENT_STORE_CLASSES = frozenset()


async def load_lay_terms() -> None:
    """Fold the TBox's declared lay terms into the absent-class vocabulary, once.

    Without this an ABSENT class is matched only by its class name, so a building with no
    condition survey could not name what it was missing when asked about "expected life".

    THE CLASS LIST COMES FROM THE ONTOLOGY, not from the fallback tuple (W3-4).
    This module's own docstring names the sin and this function was still committing it:
    the vocabulary was seeded from `_FALLBACK_RECORD_CLASSES`, the query asked only about
    those names, and any class not in that Python tuple was skipped outright. So a class
    the ontology defines, gives lay terms to and that `_discover_record_classes` finds
    perfectly well could never be named as ABSENT.

    Measured on the live building: `ontosage:AlarmEvent`, `AnomalyEvent` and `AccessEvent`
    are declared, carry 8-10 lay terms each, are discovered as record classes, and hold no
    instances. "Have there been any alarms this week?" matched neither a held class nor an
    absent one, so it fell through to the document lane — and "Show me the anomaly events"
    matched **PublicEvent**, because "events" is one of its lay terms. An anomaly question
    answered from the public-event register.

    The held-class path was fixed for exactly this reason. The absent path was not.
    """
    global _LAY_LOADED
    if _LAY_LOADED:
        # The vocabulary is loaded once; whether an events store answers a kind is re-read
        # every time, because the adapter registry may still be connecting on the first turn.
        _refresh_event_store_classes()
        return
    try:
        from orchestrator.services.ontology_manager import run_sparql_select

        discovered = await _discover_record_classes()
        # Union, not replacement: discovery can degrade to the fallback on a graph hiccup,
        # and losing the vocabulary entirely would be worse than an over-broad one.
        names = tuple(sorted(set(discovered) | set(_FALLBACK_RECORD_CLASSES)))
        for _name in names:
            _ALL_CLASS_TERMS.setdefault(
                _name,
                _terms_for(
                    _name,
                    _CAMEL_RE.sub(" ", _name),
                    include_head_words=False,
                ),
            )
        values = " ".join(f"o:{c}" for c in names)
        result = await run_sparql_select(_LAY_QUERY % values, limit=len(names) + 1)
        if not result.get("ok"):
            return
        for row in result.get("rows") or []:
            local = str(row.get("cls") or "").rsplit("#", 1)[-1]
            if local not in _ALL_CLASS_TERMS:
                continue
            _ALL_CLASS_TERMS[local] = _terms_for(
                local,
                _CAMEL_RE.sub(" ", local),
                str(row.get("lays") or ""),
                include_head_words=False,
            )
        _warm_patterns(term for terms in _ALL_CLASS_TERMS.values() for term in terms)
        _LAY_LOADED = True
    except Exception as exc:
        logger.debug(f"[record_registry] lay terms unavailable: {exc}")
    _refresh_event_store_classes()


def absent_record_class(
    query: str, held: List[RecordClass], stored_elsewhere: Optional[Iterable[str]] = None
) -> Optional[str]:
    """A record class the ONTOLOGY defines and this building does NOT hold.

    This is what turns one decline into a useful one. "Which contracts expire in the next
    six months?" currently reaches the document lane, which hands back the nearest passage
    — measured: it returned the PERMIT register for a contracts question. The building
    holds no contracts, and saying so, by name, is both true and actionable.

    A class whose records a registered events store holds is NOT absent (BUG-670), and like
    a held class it outranks a shorter absent match. ``stored_elsewhere`` names those classes;
    left as None it is what `load_lay_terms` last read from configuration.

    Returns the class's local name, or None when the question is not about a record class
    at all — in which case nothing here should interfere with normal routing.
    """
    elsewhere = set(_EVENT_STORE_CLASSES if stored_elsewhere is None else stored_elsewhere)
    held_names = {r.local_name for r in held} | elsewhere
    low = f" {(query or '').lower()} "

    def _longest_hit(terms) -> int:
        """Length of the longest declared term this question contains, or 0."""
        best = 0
        for term in terms:
            if len(term) > best and _term_pattern(term).search(low):
                best = len(term)
        return best

    # THE MOST SPECIFIC MATCH WINS, and a HELD class beats an absent one on a tie.
    #
    # This used to return the first absent class whose vocabulary matched, in dict order.
    # Harmless while the vocabulary was a short hardcoded tuple; wrong the moment it came
    # from the ontology, because a SHORT term on an absent class then beats a LONG one on
    # a class the building actually holds.
    #
    # The case that forced it: `FireSafetyAsset` declares "fire alarm" and is held, with
    # 30 instances. Giving `AlarmEvent` the bare term "alarm" — which is what anyone asking
    # "have there been any alarms this week?" writes — would have let an EMPTY class claim
    # "when was the fire alarm last tested?", a question the building answers today.
    #
    # Comparing on match length is the whole of it: "fire alarm" is longer than "alarm", so
    # the held class keeps its question and the absent one keeps its own. Ties go to held,
    # because a decline costs a real answer while a held class merely routes to data that
    # exists and is checkable — the same asymmetry `_ALL_CLASS_TERMS` documents.
    best_held = max(
        [_longest_hit(r.terms) for r in held]
        + [_longest_hit(_ALL_CLASS_TERMS.get(name, ())) for name in sorted(elsewhere)],
        default=0,
    )

    best_name, best_len = None, 0
    for name, terms in _ALL_CLASS_TERMS.items():
        if name in held_names:
            continue
        hit = _longest_hit(terms)
        # Ties between two ABSENT classes break on the name, never on dict order, so the
        # same question resolves the same way twice.
        if hit > best_len or (hit and hit == best_len and name < (best_name or "￿")):
            best_name, best_len = name, hit

    if best_len and best_len > best_held:
        return best_name
    return None


#: The predicates the instances of some record classes carry, one row per (class, predicate).
#:
#: ONE schema reader, two readers of it. `schema_hint` asks for one class at the BASIC level,
#: which is the query it always sent (a predicate and one example value per predicate). The
#: facet catalogue asks for every held class at once at the DETAILED level, which adds, from
#: the same pattern: how many instances carry the predicate, how many values and distinct
#: values it has, how many of them are literals, the datatypes present, and a bounded sample of
#: the distinct values. The class filter, the pattern and the grouping are shared, so the two
#: cannot come to disagree about which predicates a class has.
_PROFILE_SELECT_BASIC = "?cls ?p (SAMPLE(?v) AS ?example)"
_PROFILE_SELECT_DETAILED = (
    _PROFILE_SELECT_BASIC
    + " (COUNT(DISTINCT ?i) AS ?carriers) (COUNT(?v) AS ?values)"
    + " (COUNT(DISTINCT ?v) AS ?distinct) (SUM(IF(isLiteral(?v), 1, 0)) AS ?literals)"
    + ' (GROUP_CONCAT(DISTINCT IF(isLiteral(?v), STR(DATATYPE(?v)), "iri"); SEPARATOR=" ")'
    + " AS ?datatypes)"
    + ' (SUBSTR(GROUP_CONCAT(DISTINCT STR(?v); SEPARATOR="\\t"), 1, %(budget)d) AS ?sample)'
)
_PROFILE_QUERY = """
PREFIX o: <http://ontosage.org/capabilities#>
SELECT %(select)s WHERE {
  VALUES ?cls { %(values)s }
  ?i a ?cls ; ?p ?v .%(scope)s
} GROUP BY ?cls ?p
"""

#: The longest stretch of one predicate's distinct values the DETAILED profile returns. A
#: free-text column of a large register would otherwise ship every value it holds.
PROFILE_SAMPLE_BUDGET = 1200


def predicate_profile_query(
    class_locals: Iterable[str], namespace: str = "", detailed: bool = False
) -> str:
    """The SPARQL that profiles the predicates on instances of ``class_locals``.

    ``namespace``, when given, keeps instances outside it out of the profile. ``detailed``
    adds the counts, datatypes and value sample the facet catalogue reads; the basic level is
    exactly what `schema_hint` reads.
    """
    values = " ".join(f"o:{c}" for c in class_locals)
    scope = ""
    if namespace:
        escaped = namespace.replace("\\", "\\\\").replace('"', '\\"')
        scope = f'\n  FILTER(STRSTARTS(STR(?i), "{escaped}"))'
    select = _PROFILE_SELECT_BASIC
    if detailed:
        select = _PROFILE_SELECT_DETAILED % {"budget": PROFILE_SAMPLE_BUDGET}
    return _PROFILE_QUERY % {"select": select, "values": values, "scope": scope}


_STATUS_QUERY = """
PREFIX o: <http://ontosage.org/capabilities#>
SELECT DISTINCT ?s WHERE { ?i a o:%s ; o:recordStatus ?s }
"""

#: The ontology's own notes on the class and the predicates its instances carry.
#:
#: These comments already state the semantics that a query has to respect — "status is
#: READ from recordStatus, never inferred from the dates", "zero or less means at or
#: beyond expected life". Measured: without them, "which assets are beyond their expected
#: life?" returned the chiller at 0.0 years and omitted the generator at -1.0, because
#: the boundary was read as `= 0`. Putting the rule in the TBox rather than in Python
#: keeps it building-agnostic: a building that models condition differently says so in
#: its own ontology and the generator reads that instead.
_COMMENT_QUERY = """
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX o: <http://ontosage.org/capabilities#>
SELECT DISTINCT ?term ?c WHERE {
  { BIND(o:%s AS ?term) ?term rdfs:comment ?c }
  UNION
  { ?i a o:%s ; ?term [] . ?term rdfs:comment ?c }
}
"""


async def schema_hint(record: "RecordClass") -> str:
    """A SPARQL-generation hint for one record class, read from its own instances.

    The RAG index is built from the ontology as it stood when it was last embedded, so a
    class lifted from a document today returns zero entities and the generator writes
    SPARQL blind — measured: a permit count question hung for two minutes and timed out.

    The predicates are read from the INSTANCES rather than from a list in code, so this
    describes whatever the building actually holds. A building whose permits carry an
    extra field gets that field in the hint, with no code change.
    """
    try:
        from orchestrator.services.ontology_manager import run_sparql_select

        result = await run_sparql_select(predicate_profile_query([record.local_name]), limit=40)
        if not result.get("ok"):
            return ""
        lines = []
        for row in result.get("rows") or []:
            predicate = str(row.get("p") or "")
            if not predicate or predicate.endswith("#type"):
                continue
            example = str(row.get("example") or "")[:60]
            lines.append(f"  ontosage:{predicate.rsplit('#', 1)[-1]}  e.g. {example!r}")
        if not lines:
            return ""

        status_result = await run_sparql_select(_STATUS_QUERY % record.local_name, limit=20)
        statuses = sorted(
            {str(r.get("s") or "") for r in (status_result.get("rows") or []) if r.get("s")}
        )

        comment_result = await run_sparql_select(
            _COMMENT_QUERY % (record.local_name, record.local_name), limit=40
        )
        notes = []
        for row in comment_result.get("rows") or []:
            term = str(row.get("term") or "").rsplit("#", 1)[-1]
            text = " ".join(str(row.get("c") or "").split())
            if term and text:
                notes.append(f"  ontosage:{term} — {text}")
    except Exception as exc:
        logger.debug(f"[record_registry] schema hint unavailable: {exc}")
        return ""

    # The status rule is not decoration. Measured on the first live run of the lifted
    # registers, BOTH answers were wrong in the same way: "is the standby generator under
    # warranty?" answered "expired" when the recorded status is VOID — cover withdrawn,
    # so the repair is chargeable whatever the term says — and "which contracts expire in
    # the next six months?" counted six including two that expired months ago. In each
    # case the model re-derived the state from the dates instead of reading it. The
    # catalogues forbid exactly that, and so do the registers themselves.
    status_rule = ""
    if statuses:
        status_rule = (
            "\nSTATUS IS READ, NEVER DERIVED. ontosage:recordStatus holds the owner's "
            f"recorded state, and the values actually present are: {', '.join(statuses)}. "
            "Filter on it. Do NOT infer status from effectiveFrom/effectiveTo — a record "
            "past its end date that was never closed is an exception worth reporting, and "
            "'void' is not 'expired'.\n"
        )

    ontology_notes = ""
    if notes:
        # The ontology's own words, verbatim. They state the semantics a query has to
        # respect, and they travel with the building rather than with the code.
        joined = "\n".join(sorted(set(notes))[:12])
        ontology_notes = (
            "\nWhat the ontology says about these terms — follow it exactly:\n" + joined + "\n"
        )

    today = date.today().isoformat()
    return (
        "=== RECORD CLASS HELD BY THIS BUILDING ===\n"
        "PREFIX ontosage: <http://ontosage.org/capabilities#>\n\n"
        f"This building holds {record.instances} instances of ontosage:{record.local_name} "
        f'("{record.label}"). Query them directly — they are ordinary triples.\n\n'
        "Predicates present on those instances:\n" + "\n".join(sorted(lines)) + "\n" + status_rule
        # BUG-1454: built above and never returned, so the ontology's own notes on these terms
        # -- the fix its comment describes -- had been inert since it was written.
        + ontology_notes
        + f"\nToday is {today}. A window such as 'in the next six months' is BOUNDED AT "
        f'BOTH ENDS — ?end >= "{today}"^^xsd:date AND ?end <= (six months later) — or '
        "records that already lapsed are counted as though they were still to come.\n"
        f"\nExample: SELECT (COUNT(?r) AS ?n) WHERE {{ ?r a ontosage:{record.local_name} }}\n"
    )


def clear_cache() -> None:
    """Drop the cache — used by tests and after a re-ingest."""
    global _LAY_LOADED
    _ID_PREFIXES.clear()
    _LABEL_INDEX.clear()
    _CACHE.clear()
    _READ_AT.clear()
    _AMENITY_CACHE.clear()
    _TERM_PATTERNS.clear()
    _LAY_LOADED = False
