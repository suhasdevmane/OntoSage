"""Every record the building's registers hold, read once, so a record can be found by its name.

Plan of 24 December 2026, v3, step S1.

The tool loop could only open a register it had already guessed. Three of its six misses on the
benchmark were a record named in full ("the reception turnstile") whose register the model did
not know: it passed a placeholder, or read a document passage about another item and gave that
item's date (BUG-1764). Here the name comes first: ``find(name)`` looks in every register.

Two of the other misses were a filter on "status" that read one of several status-like fields
(BUG-1765). ``rows_where`` looks for the value in the field that was named and, when no row has
it there, says which other fields hold that value and uses the only one that does.

Read from the graph with the registry's own list of register classes; nothing here names a
building, a register or a field.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from shared.utils import get_logger

from .catalogue import Kept, RunQuery, bindings, local_name

logger = get_logger(__name__)

_QUERY = """PREFIX o: <http://ontosage.org/capabilities#>
SELECT ?s ?cls ?p ?v WHERE { VALUES ?cls { %s } ?s a ?cls ; ?p ?v .
  FILTER(?p != <http://www.w3.org/1999/02/22-rdf-syntax-ns#type>) }"""

#: Fields that describe how a record was filed, not what it is about. Kept off the rows a model
#: reads (they are long and never asked for) and out of the search for a value.
_FILING = frozenset(
    {
        "derivedFromDocument",
        "liftedByMapping",
        "retrievedAt",
        "recordVersion",
        "owningAuthority",
        "sameAs",
    }
)
#: Words a row is found by, that say nothing of the thing: "the function asked as 'solar panels,
#: renewable energy, PV, wind turbine'" was told to a person as a fact of the building.
_FOR_THE_SEARCH_RE = re.compile(r"AskedAs$")
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?))?")
#: A value that is a time of day and no date: a session's start, "13:00".
_CLOCK_ONLY_RE = re.compile(r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s*$")
_STOP = frozenset(
    "the a an of in on at for to and or is was were are be been its it this that when what which "
    "who how last next due again".split()
)


def plain(text: Any) -> str:
    """A value as compared: case, hyphens and underscores do not distinguish."""
    return " ".join(re.sub(r"[-_\s]+", " ", str(text or "").lower()).split())


#: "WaterPoint_Floor2_b" holds "water point".
_RUN_TOGETHER_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z][a-z])")


def _joined(text: str) -> str:
    """A compared value without its spaces: a place is "Room 3.27" to a reader and "Room3.27"
    in the graph, and the two are one place."""
    return text.replace(" ", "")


def words(text: Any) -> List[str]:
    """The words of a name that tell records apart, in order."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(text or ""))
    return [w for w in re.findall(r"[a-z0-9]+(?:\.\d+)?", plain(spaced)) if w not in _STOP]


def _base(word: str) -> str:
    """A word without its ending: "lights" and "lighting" are one name."""
    return re.sub(r"(?:ings?|s)$", "", word) if len(word) > 5 else re.sub(r"s$", "", word)


def _bases(text: Any) -> List[str]:
    return [_base(w) for w in words(text)]


#: What a register calls its rows, which says nothing of what they are about.
_A_ROW_IS_A = frozenset(_base(w) for w in "record records register log entry entries row".split())

#: Words for a date that name no field, and for a kind.
_ANY_DATE = frozenset("date dates when time day timestamp datetime month year".split())
_A_KIND = frozenset("type kind category class".split())


def any_date(name: Any) -> bool:
    """Whether a field name says only that a date is meant, and not which."""
    return plain(name).replace(" ", "") in _ANY_DATE


def _so_long(days: int) -> str:
    """A number of days in years and months, as people say an age."""
    if days < 60:
        return f"{days} days"
    months = round(days / 30.44)
    years, rest = divmod(months, 12)
    said = [f"{years} year{'s' if years > 1 else ''}"] if years else []
    said += [f"{rest} month{'s' if rest > 1 else ''}"] if rest else []
    return " and ".join(said)


def date_of_the_document(every: Sequence[Any]) -> str:
    """The one date that every row of a register takes effect on, or "".

    It is that of the document the rows came in: "the roof is watered, effective from 1 December",
    of a roof watered for years, and "it started on 1 September", of a measure only approved.
    """
    dated = {str(r.fields.get("effectiveFrom") or "") for r in every}
    return dated.pop() if len(every) > 4 and len(dated) == 1 else ""


def ages_of(row: "Record", today: str) -> Dict[str, str]:
    """How long ago each past date of a row was: a model took December 2024 for a year ago."""
    out: Dict[str, str] = {}
    now = date.fromisoformat(str(today)[:10])
    for key, value in row.fields.items():
        said = as_date(value)
        try:
            then = date.fromisoformat(said[:10]) if said else None
        except ValueError:
            continue
        if then and then < now and key not in _FILING:
            out[key] = f"{_so_long((now - then).days)} ago"
    return out


#: What a register may be called besides its name.
_CALLED = frozenset("record records register registers entry entries".split())


def as_date(value: Any) -> Optional[str]:
    """The sortable form of a date or date-time value, or None when it is neither."""
    m = _DATE_RE.match(str(value or ""))
    if not m:
        return None
    return f"{m.group(1)}T{m.group(2)}" if m.group(2) else m.group(1)


#: A field that says how a thing is. "failStateOnPowerLoss" says what a door is built to do.
_STATE_FIELD_RE = re.compile(
    r"(?:status|result|outcome|defects?)$|^status(?:value|text|code|name)?$", re.IGNORECASE
)
#: "statusOf", "assetId": the thing a row without a name of its own is about.
_ABOUT_FIELD_RE = re.compile(r"(?:Of|For|Asset|Item)$|^asset|^about")

#: "nextTestDue", "dueDate", "reviewDue": the day something is to be done by.
_DUE_FIELD_RE = re.compile(r"(?i:due|deadline)(?i:date|on|by)?$")
#: "lastCompleted", "completedDate": the day it was done.
_DONE_FIELD_RE = re.compile(r"^last[A-Z]|(?i:completed|done|closed|tested)(?i:date|on|at)?$")
#: Fields whose figures may be added up: money, hours worked, people. A rate, a price, a limit,
#: a floor number or a stock of unlike things may not.
_ADDS_UP_RE = re.compile(
    r"(?:amount|cost|spend|spent|paid|tonnes|kilograms|kwh|jobhours|labou?rhours|hoursworked|"
    r"attendees|expectedminutes|seatcount)$",
    re.IGNORECASE,
)
#: A field that holds money.
MONEY_RE = re.compile(r"amount|cost|spend|spent|budget|price|paid|fee|penalt", re.IGNORECASE)
_NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
#: The least of a thing to keep, and how much of it there is.
_LEAST_KEPT_RE = re.compile(
    r"(?:min(?:imum)?|re-?order|safety)_?(?:level|stock|quantity|qty|point)?", re.IGNORECASE
)
_HELD_RE = re.compile(
    r"(?:quantity|qty|stock|amount|number)(?:_?(?:on_?hand|held|in_?stock|left|remaining|level))?|"
    r"on_?hand|in_?stock",
    re.IGNORECASE,
)
#: A date after which the thing the row describes no longer holds.
_RUNS_OUT_RE = re.compile(
    r"expir|renew|(?:end|ends|until|validTo|effectiveTo)(?:Date|On|At)?$", re.I
)
_FINISHED_STATE_RE = re.compile(
    r"^(?:done|closed|completed?|resolved|finished|void|withdrawn|retired|superseded|cancel\w*)$",
    re.IGNORECASE,
)

#: A status that says a thing is still on.
_STILL_ON_RE = re.compile(r"^(?:active|current|valid|live|in\s+force|open|ongoing)$", re.IGNORECASE)

#: A state in which a row that has no last day does not hold: a permission suspended, a test with
#: no evidence.
_DOES_NOT_HOLD_RE = re.compile(
    r"^(?:expired|lapsed|suspended|revoked|rejected|refused|inactive|draft|planned|proposed|"
    r"missing|no[\s_-]?evidence|not[\s_-]\w+)$",
    re.IGNORECASE,
)

#: The two ends of a row that holds for a time: startedAt and endedAt, effectiveFrom and
#: effectiveTo, validFrom and validUntil. "completedDate" ends a job and not a period.
_BEGINS_FIELD_RE = re.compile(
    r"(?:start(?:s|ed)?|begins?|began|effective|valid|active)(?:At|On|From|Since|Date)?$"
)
_ENDS_FIELD_RE = re.compile(
    r"(?:end(?:s|ed)?|effective|valid|active|expires?|expiry)(?:At|On|To|Until|Till|Date)?$"
)
#: "surveyedOn", "raisedAt", "reported": the day a row tells of.
_HAPPENED_FIELD_RE = re.compile(
    r"(?i:raised|reported|occurred|surveyed|issued|recorded|assessed|measured|updated|checked|"
    r"inspected|happened)(?i:date|on|at)?$"
)
#: "inspectionIntervalDays": a number whose field says what it counts.
_INTERVAL_FIELD_RE = re.compile(
    r"^(?P<of>\w*?)(?i:interval|every|frequency|cycle)(?:In)?(?P<unit>Day|Week|Month|Year)s$"
)


def _later(start: date, many: int, unit: str) -> date:
    if unit in ("Day", "Week"):
        return start + timedelta(days=many * (7 if unit == "Week" else 1))
    months = start.month - 1 + many * (12 if unit == "Year" else 1)
    year, month = start.year + months // 12, months % 12 + 1
    for day in range(start.day, 27, -1):
        try:
            return date(year, month, day)
        except ValueError:  # 31 January and one month
            continue
    return date(year, month, min(start.day, 28))


def interval_ends(fields: Dict[str, str]) -> Dict[str, str]:
    """When an interval a record gives runs out, counted from its one "last ..." date.

    "Is the lift overdue?" needs 16 June and 180 days added up. Two runs gave 16 December and 14
    December; it is the 13th. Nothing is said when the record holds no such date, or several.
    """
    last = {k: v for k, v in fields.items() if re.match(r"last[A-Z]", k) and as_date(v)}
    out: Dict[str, str] = {}
    for key, value in fields.items():
        named = _INTERVAL_FIELD_RE.match(key)
        if not named or not re.fullmatch(r"\d{1,4}", str(value).strip()) or not int(value):
            continue
        own = [k for k in last if named["of"] and k.lower()[4:].startswith(named["of"].lower()[:6])]
        since = own[0] if len(own) == 1 else next(iter(last), "") if len(last) == 1 else ""
        if since:
            start = date.fromisoformat(str(as_date(last[since]))[:10])
            ends = _later(start, int(value), named["unit"])
            out[f"{key}_runs_out_on"] = f"{ends.isoformat()} (counted from {since})"
    return out


#: A field with the day a thing stops holding; a renewal is another matter.
_ENDS_ON_FIELD_RE = re.compile(
    r"expir\w*$|(?:end|ends|until|validTo|effectiveTo)(?:Date|On|At)?$", re.I
)


def ended_on(fields: Dict[str, str], today: str) -> str:
    """The day a row's own end went by, or ""."""
    ends = [as_date(v) for k, v in fields.items() if _ENDS_ON_FIELD_RE.search(k)]
    gone = sorted(str(day)[:10] for day in ends if day and str(day)[:10] < today)
    return gone[-1] if gone and len(gone) == len([day for day in ends if day]) else ""


def _what_it_is_of(row: "Record") -> Dict[str, str]:
    """What a row is about, for one whose only name is its number: a warranty's covered scope."""
    if row.label and plain(row.label) != plain(row.id):
        return {}
    key = next(
        (k for k in sorted(row.fields) if re.search(r"(?i:scope|subject|title|hazard|topic)$", k)),
        "",
    )
    return {"what": row.fields[key][:120]} if key else {}


@dataclass
class Record:
    """One row of one register."""

    iri: str
    register: str
    label: str = ""
    fields: Dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.fields.get("recordId") or local_name(self.iri)

    @property
    def called(self) -> str:
        """Its name as it is told: a function the building does not have begins with that."""
        return in_this_building(self.fields) + (self.label or self.id)

    def value(self, key: str) -> str:
        """A field's value. ``id`` and ``name`` are fields too: every row is shown with them."""
        if key in self.fields:
            return self.fields[key]
        return {"id": self.id, "name": self.label or self.id}.get(key, "")

    def shown(self, as_stored: bool = False) -> Dict[str, str]:
        """The row as a tool returns it: its amounts with their unit, unless asked ``as_stored``."""
        out = {"id": self.id, "register": self.register}
        if self.label and self.label != self.id:
            out["name"] = self.label if as_stored else self.called
        for key in sorted(self.fields):
            if key in _FILING or key in ("label", "recordId"):
                continue
            if as_stored or not _FOR_THE_SEARCH_RE.search(key):
                out[key] = self.fields[key]
        out = out if as_stored else _with_their_units(out)
        return {**out, **interval_ends(self.fields)}


#: What is put before the name of a function that a building does not have, or has in some places.
#: Behind the name it was passed over: "sockets switched off when nobody is there (NOT in this
#: building)" was told as how the building keeps its standby load low.
NOT_HERE = "NOT in this building: "
_NOT_ALL_OF_IT = {"no": NOT_HERE, "partly": "In a part of this building only: "}


def in_this_building(fields: Dict[str, str]) -> str:
    """What the name of a function leaves out, to be put before it, or "" for one the building has.

    "Birds, insects and other animals watched" reads as a statement, and was told as one, of a
    building whose row says further on that nothing counts them (28 December 2026).
    """
    # A result can be keyed by the hour, and a number has no end to look at.
    held = next((v for k, v in fields.items() if str(k).endswith("InPlace")), "")
    return _NOT_ALL_OF_IT.get(str(held).strip().lower(), "")


def without_that(name: Any) -> Any:
    """A name as it is stored, when it was copied out of a row that ``shown`` gave."""
    for said in _NOT_ALL_OF_IT.values():
        if isinstance(name, str) and name.startswith(said):
            return name[len(said) :]
    return name


#: A field that says what the amounts of its own row are in: measureCurrency, stockUnit.
_IN_WHAT_RE = re.compile(r"^(?P<of>[a-z]\w*?)(?P<what>Currency|Unit)$")
_PLAIN_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_NO_AMOUNT_RE = re.compile(
    r"version|years$|days$|hours$|minutes$|count|number|rate$", re.IGNORECASE
)
_AMOUNT_OF_A_THING_RE = re.compile(r"saving|quantity|level$|stock|on_?hand", re.IGNORECASE)


def _with_their_units(row: Dict[str, str]) -> Dict[str, str]:
    """The row with the unit and the currency it names written beside the figures they are of.

    "moneySavedPerYear: 7687.0" beside "measureUnit: kWh" was told as 7,687 kWh saved so far.
    """
    out = dict(row)
    for key in row:
        said = _IN_WHAT_RE.match(key)
        unit = str(row[key]).strip()
        if said is None or not unit or _PLAIN_NUMBER_RE.match(unit):
            continue
        written = False
        for other, value in row.items():
            if not _PLAIN_NUMBER_RE.match(str(value)) or _NO_AMOUNT_RE.search(other):
                continue
            money = bool(MONEY_RE.search(other) or "money" in other.lower())
            if said.group("what") == "Currency":
                its = money
            else:
                its = not money and bool(
                    other.startswith(said.group("of")) or _AMOUNT_OF_A_THING_RE.search(other)
                )
            if its:
                out[other] = f"{re.sub(r'[.]0+$', '', str(value))} {unit}"
                written = True
        if written:
            del out[key]
    return out


#: The fields that hold what a drawing or another system calls a thing: tagOnDrawings, assetTag.
_A_TAG_RE = re.compile(r"^(?:tag(?=[A-Z]|$)|[a-z]\w*Tag(?:$|[A-Z]))")


def _in_words(key: str) -> str:
    """ "tagOnDrawings" -> "tag on drawings", with an abbreviation left as it is."""
    said = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key).split()
    return " ".join(w if w.isupper() else w.lower() for w in said)


#: How a condition may compare, in the spellings models use for it.
_COMPARES = {
    "<": "<", "lt": "<", "<=": "<=", "lte": "<=", "≤": "<=", ">": ">", "gt": ">", ">=": ">=",
    "gte": ">=", "≥": ">=", "=": "=", "==": "=", "eq": "=", "!=": "!=", "<>": "!=", "ne": "!=",
    "in": "in", "nin": "not in", "contains": "contains", "like": "contains", "regex": "contains",
}  # fmt: skip
_COMPARED_RE = re.compile(r"^\s*(<=|>=|<>|!=|==|<|>|≤|≥)\s*(\S.*?)\s*$")
_A_FIGURE_RE = re.compile(r"^\s*(-?\d[\d,]*(?:\.\d+)?)(?!\S*[-:/]\d)\s*\S*\s*$")


def tests_of(value: Any) -> List[Tuple[str, Any]]:
    """The comparisons a condition's value asks for; none when it is a plain value.

    "What stock do I need to reorder?" was looked up with a comparison the filter took for a
    word, matched no row, and was answered "nothing" with five lines below their minimum. One
    that cannot be read is an error, not a filter that keeps nothing.
    """
    if isinstance(value, dict):
        out = []
        for key, operand in value.items():
            how = _COMPARES.get(str(key).strip().lstrip("$").lower())
            if how is None or isinstance(operand, dict):
                raise ValueError(
                    f"'{key}' is no way to compare: use <, <=, >, >=, != or in, with a value or "
                    "the name of another field; for anything else use query_tables"
                )
            out.append((how, operand))
        return out
    if isinstance(value, (list, tuple, set)):
        return [("in", list(value))]
    m = _COMPARED_RE.match(value) if isinstance(value, str) else None
    return [(_COMPARES[m.group(1)], m.group(2))] if m else []


def _figure(value: Any) -> Optional[float]:
    m = _A_FIGURE_RE.match(str(value))
    return float(m.group(1).replace(",", "")) if m else None


def passes(held: Any, how: str, operand: Any) -> bool:
    """Whether a value meets a comparison: as figures, as dates, else as words. Empty never does."""
    said = plain(held)
    if not said:
        return False
    if how in ("in", "not in"):
        several = operand if isinstance(operand, (list, tuple, set)) else [operand]
        return (said in {plain(x) for x in several}) == (how == "in")
    if how == "contains":
        return plain(str(operand).strip("%.*^$")) in said
    pair: Tuple[Any, Any] = (_figure(held), _figure(operand))
    if None in pair:
        pair = (as_date(held), as_date(operand))
        if None not in pair:
            shortest = min(len(x) for x in pair)
            pair = tuple(x[:shortest] for x in pair)
    if None in pair:
        if how not in ("=", "!="):
            return False
        pair = (said, plain(operand))
    left, right = pair
    return {
        "<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right,
        "=": left == right, "!=": left != right,
    }[how]  # fmt: skip


#: The period a target is measured from, when that is a year: "2022/23 academic year", "2019/20".
_OF_A_YEAR_RE = re.compile(
    r"\byears?\b|\bannual|\b(?:19|20)\d\d\b(?!\s*-\s*\d\d\s*-)", re.IGNORECASE
)
_A_WHOLE_YEAR = (
    "both figures are for a whole year: one reading or a few days cannot show whether it is met"
)


@dataclass(frozen=True)
class Filtered:
    """The rows a filter kept, and which field it really used."""

    rows: List[Record]
    used: str = ""
    note: str = ""


class Registers:
    """The building's registers by class name."""

    def __init__(self) -> None:
        self.rows: Dict[str, List[Record]] = {}
        self.titles: Dict[str, str] = {}
        self.loaded_at = 0.0

    @classmethod
    async def load(cls, run: RunQuery, classes: Sequence[Any]) -> "Registers":
        """Read every row of every register the building holds."""
        started = time.monotonic()
        book = cls()
        sizes = {c.local_name: int(c.instances) for c in classes}
        book.titles = {c.local_name: str(c.label or c.local_name) for c in classes}
        if not sizes:
            return book
        values = " ".join(f"o:{n}" for n in sizes if re.fullmatch(r"\w+", n))
        records: Dict[str, Record] = {}
        kinds: Dict[str, set] = {}
        for r in bindings(await run(_QUERY % values)):
            iri, key, value = r["s"], local_name(r["p"]), r.get("v", "")
            kinds.setdefault(iri, set()).add(local_name(r["cls"]))
            record = records.setdefault(iri, Record(iri, ""))
            if value.startswith("http"):
                value = local_name(value)
            if key == "label":
                record.label = record.label or value
                continue
            held = record.fields.get(key)
            if held is None:
                record.fields[key] = value[:300]
            elif value[:300] not in held.split("; ") and len(held) < 300:
                record.fields[key] = f"{held}; {value[:300]}"
        for iri, record in records.items():
            # What the register's keeper wrote beside the row: "four are out on loan", "hold-open
            # does not drop on test; wedged open". 22 registers of one building hold such a line
            # and no lookup gave it, so a defect had no reason (BUG-2138). One name for it.
            beside = record.fields.pop("comment", "")
            if beside:
                noted = record.fields.get("note")
                record.fields["note"] = f"{noted}; {beside}" if noted else beside
            over_a_year = _OF_A_YEAR_RE.search(record.fields.get("targetBaselinePeriod", ""))
            if over_a_year and "targetValue" in record.fields:
                # A meter that stood at 33.51 kWh was called "far below the target" of a year.
                noted = record.fields.get("note")
                record.fields["note"] = f"{noted}; {_A_WHOLE_YEAR}" if noted else _A_WHOLE_YEAR
            # The graph infers, so a permit is also a Record. The smallest class is its own.
            record.register = min(kinds[iri], key=lambda k: (sizes.get(k, 1 << 30), k))
            book.rows.setdefault(record.register, []).append(record)
        for members in book.rows.values():
            members.sort(key=lambda x: x.id)
        book.loaded_at = time.monotonic()
        logger.info(
            f"[agent.registers] {len(records)} records in {len(book.rows)} registers "
            f"in {book.loaded_at - started:.1f}s"
        )
        return book

    def held(self) -> List[str]:
        """The registers and how many rows each holds."""
        return sorted(f"{name} ({len(rows)})" for name, rows in self.rows.items())

    # ------------------------------------------------------------------ by name
    def register_called(self, name: str) -> str:
        """The register of exactly that name or title, or ""."""

        def as_one(text: str) -> str:
            return "".join(re.sub(r"s$", "", w) for w in words(text) if w not in _CALLED)

        wanted = as_one(name)
        if not wanted:
            return ""
        return next(
            (r for r in self.rows if wanted in (as_one(r), as_one(self.titles.get(r, r)))), ""
        )

    def named_by(self, question: str) -> List[str]:
        """The registers whose own title a question says: "the contracts", "the risk register"."""
        said = set(_bases(question))
        out = []
        for name in self.rows:
            title = [b for b in _bases(self.titles.get(name, name)) if b not in _A_ROW_IS_A]
            if title and set(title) <= said:
                out.append((-len(title), name))
        return [name for _n, name in sorted(out)]

    def find(self, name: str, limit: int = 5) -> List[Tuple[Record, float]]:
        """Records whose id or name is what was asked for, best first, with how well each fits.

        1.0 is the id, or every word of the name and no other. A record that has only some of
        the words is returned below that, and below 0.6 not at all: half a name in common is
        how one item's date came to be given for another.
        """
        # "The emergency lights" are held as "Emergency lighting": the words as written first.
        return self._named_like(name, words, limit) or self._named_like(name, _bases, limit)

    def _named_like(
        self, name: str, split: Callable[[str], List[str]], limit: int
    ) -> List[Tuple[Record, float]]:
        """``find``, with the words of a name as ``split`` gives them."""
        asked = plain(name)
        want = split(name)
        if not asked:
            return []
        hits: List[Tuple[Record, float]] = []
        for rows in self.rows.values():
            for record in rows:
                if asked in (plain(record.id), plain(local_name(record.iri))):
                    hits.append((record, 1.0))
                    continue
                have = split(record.label)
                if not want or not have:
                    continue
                shared = len(set(want) & set(have))
                fit = shared / len(set(want) | set(have))
                if set(want) <= set(have):
                    fit = max(fit, 0.8)
                if fit >= 0.6:
                    hits.append((record, round(fit, 2)))
        hits.sort(key=lambda h: (-h[1], len(h[0].label), h[0].id))
        return hits[:limit]

    def named_in_full(self, text: str, limit: int = 2) -> List[Record]:
        """Records whose whole name stands in the text, longest name first.

        "When is the office and corridor cleaning next due?" names the service of that name.
        The name needs two words that tell records apart, all of them, side by side: one word
        in common ("cleaning") names a subject, not a record. A name that several records share
        names none of them.
        """
        said = " " + " ".join(words(text)) + " "
        found: Dict[str, List[Record]] = {}
        for rows in self.rows.values():
            for record in rows:
                name = words(record.label)
                if len(name) >= 2 and f" {' '.join(name)} " in said:
                    found.setdefault(" ".join(name), []).append(record)
        # "Meeting room 1" inside "meeting room 1 projector" is part of the longer name.
        whole = [n for n in found if not any(n != m and f" {n} " in f" {m} " for m in found)]
        return [found[n][0] for n in sorted(whole, key=len, reverse=True) if len(found[n]) == 1][
            :limit
        ]

    @staticmethod
    def words_missing(name: str, record: Record) -> List[str]:
        """The words of the name asked for that nothing in the record says."""
        said = set(words(record.label)) | set(words(record.id)) | set(words(record.register))
        for key, value in record.fields.items():
            if key not in _FILING:
                said |= set(words(value))
        stems = {_base(w) for w in said} | {re.sub(r"s$", "", w) for w in said}
        return [w for w in words(name) if not {_base(w), re.sub(r"s$", "", w)} & stems]

    def linked_to(self, record: Record, limit: int = 8) -> List[Record]:
        """Rows of other registers that name this record: a work order on an asset, a renewal."""
        ids = {plain(record.id), plain(local_name(record.iri))}
        out = []
        for rows in self.rows.values():
            for other in rows:
                if other.iri == record.iri:
                    continue
                if any(
                    key not in _FILING and plain(part) in ids
                    for key, value in other.fields.items()
                    for part in value.split("; ")
                ):
                    out.append(other)
        return out[:limit]

    def about(self, names: Sequence[str], limit: int = 4) -> List[Dict[str, Any]]:
        """The newest row of each register that names a thing, and how many it has.

        One a register, because a lift may have one status, four work orders and fifty alarms,
        and the reader needs to know that each exists and what the latest says.
        """
        ids = {plain(n) for n in names if n}
        out: List[Dict[str, Any]] = []
        for register, rows in self.rows.items():
            naming = [
                r
                for r in rows
                if any(
                    key not in _FILING and plain(part) in ids
                    for key, value in r.fields.items()
                    for part in value.split("; ")
                )
            ]
            if not naming:
                continue
            dated = self.date_field(naming) if len(naming) > 1 else ""
            newest = max(naming, key=lambda r: as_date(r.fields.get(dated, "")) or "")
            out.append(self._one_of(naming, newest))
        # A state comes before a history: a status, then the registers with fewest rows on it.
        out.sort(key=lambda r: ("statusValue" not in r, r["records_like_it"], r["register"]))
        return out[:limit]

    def saying(self, name: str, but: Iterable[str] = (), limit: int = 3) -> List[Dict[str, Any]]:
        """The newest row of each other register whose words include those of a name.

        Numbers are not asked for: "Passenger Lift 1" is "Main passenger lift" to the service
        schedule. The reader is shown the row and judges whether it is the same thing.
        """
        want = [w for w in words(name) if len(w) > 2 and not w.isdigit()]
        if not want:
            return []
        out: List[Dict[str, Any]] = []
        for register, rows in self.rows.items():
            if register in set(but):
                continue
            naming = [r for r in rows if not self.words_missing(" ".join(want), r)]
            # A word that most of a register says is its subject and picks no row out.
            if not naming or len(naming) > max(3, len(rows) // 2):
                continue
            dated = self.date_field(naming) if len(naming) > 1 else ""
            newest = max(naming, key=lambda r: as_date(r.fields.get(dated, "")) or "")
            out.append(self._one_of(naming, newest))
        out.sort(key=lambda r: (r["records_like_it"], r["register"]))
        return out[:limit]

    @staticmethod
    def _one_of(naming: Sequence[Record], newest: Record) -> Dict[str, Any]:
        """One row of the rows that say a name, with how many there are and what they are called.

        "Which provisions are of the kind 'assisted route'?" was answered with the row shown here,
        as if it were the only one of two (BUG-1955).
        """
        if not 1 < len(naming) <= 12:
            return {**newest.shown(), "records_like_it": len(naming)}
        return {
            "records_like_it": len(naming),
            "names_of_all": [r.called for r in naming],
            "one_of_them": newest.shown(),
            "register": newest.register,
            "id": newest.id,
        }

    def holding(self, thing: str, but: Iterable[str] = (), limit: int = 4) -> List[Dict[str, Any]]:
        """The other registers with rows of a kind of thing, how many, and in what state.

        "Which fire doors failed their check?" was looked up in a register with no fire door in
        it and answered "none"; two others held them, each with one marked defective (BUG-1923).
        """
        wanted = plain(re.sub(r"(?<=[a-z]{3})s$", "", plain(thing)))
        if len(wanted) < 4:
            return []
        out: List[Tuple[int, int, Dict[str, Any]]] = []
        for register, rows in self.rows.items():
            if register in set(but):
                continue
            # What a thing is stands in a field of its own; failing that, in the row's name.
            kinds: Dict[str, List[Record]] = {}
            for r in rows:
                for key, value in r.fields.items():
                    if key not in _FILING and re.sub(r"s$", "", plain(value)) == wanted:
                        kinds.setdefault(key, []).append(r)
            key = max(kinds, key=lambda k: (len(kinds[k]), k)) if kinds else ""
            kept = kinds[key] if key else [r for r in rows if self._names(r, wanted)]
            if not kept:
                continue
            found = {
                "register": register,
                "rows": len(kept),
                **({"where": {key: thing}} if key else {}),
            }
            found.update(self._states(kept))
            out.append((0 if key else 1, -len(kept), found))
        return [f for _, _, f in sorted(out, key=lambda x: (x[0], x[1], x[2]["register"]))][:limit]

    def tagged(self, name: str) -> Dict[str, str]:
        """Record label -> which tag it is, for the records that carry a name as a tag.

        Drawings, the BMS and the maintenance system each call a unit something else, and people
        use those names. "AHU-02" had three belt changes, a bill and eighteen alarms, and "is it
        running?" was answered "it does not match anything in the building" (BUG-2163).
        """

        def plain(text: str) -> str:
            return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())

        wanted = plain(name)
        if not re.search(r"\d", wanted) or not re.search(r"[a-z]", wanted):
            return {}
        out: Dict[str, str] = {}
        for rows in self.rows.values():
            for r in rows:
                for key, value in r.fields.items():
                    if r.label and _A_TAG_RE.match(key) and plain(value) == wanted:
                        out.setdefault(r.label, _in_words(key))
        return out

    def written_in(self, documents: Iterable[str]) -> List[Dict[str, Any]]:
        """The registers whose rows were read from these documents, with their rows and states.

        A passage shows a few rows of a table. From one, "all routes are open" was said of a
        register with two restricted and one closed (BUG-1932).
        """
        wanted = {re.sub(r"\.\w{2,4}$", "", str(d or "")).lower() for d in documents} - {""}
        out: List[Dict[str, Any]] = []
        for register, rows in self.rows.items():
            sources = {
                re.sub(r"\.\w{2,4}$", "", r.fields.get("derivedFromDocument", "")).lower()
                for r in rows
            }
            if wanted & sources:
                out.append({"register": register, "rows": len(rows), **self._states(rows)})
        return sorted(out, key=lambda r: r["register"])

    @staticmethod
    def _names(record: Record, wanted: str) -> bool:
        return bool(re.search(rf"(?<!\w){re.escape(wanted)}s?(?!\w)", plain(record.label)))

    @staticmethod
    def _states(rows: Sequence[Record]) -> Dict[str, Dict[str, int]]:
        """How many rows are in each state, for the fields that give one."""
        out: Dict[str, Dict[str, int]] = {}
        for key in sorted({k for r in rows for k in r.fields if _STATE_FIELD_RE.search(k)}):
            held = Counter(r.fields[key][:80] for r in rows if key in r.fields)
            if len(held) <= 6:
                out[key] = dict(held.most_common())
        return out

    def shown(self, row: "Record") -> Dict[str, Any]:
        """A row as it is given out, without the date that is that of its whole document."""
        its = row.shown()
        if date_of_the_document(self.rows.get(row.register, ())):
            its.pop("effectiveFrom", None)
        return its

    def states_of(self, rows: Sequence[Record]) -> Dict[str, Any]:
        """The states a list of rows is in, and by name the few that are not in the usual one.

        Sixteen routes were handed over, and "all are open except one" was said of a list with
        two restricted and one closed (BUG-1935).
        """
        states = {k: held for k, held in self._states(rows).items() if len(held) > 1}
        if len(rows) < 4 or not states:
            return {}
        out: Dict[str, Any] = {"states": states}
        usual = {key: next(iter(held)) for key, held in states.items()}
        apart = []
        for r in rows:
            odd = {
                k: r.fields[k][:80] for k in usual if r.fields.get(k, "")[:80] not in ("", usual[k])
            }
            if odd:
                of = next((r.fields[k] for k in sorted(r.fields) if _ABOUT_FIELD_RE.search(k)), "")
                named = in_this_building(r.fields) + (r.label or of)
                apart.append({"id": r.id, "name": named, **odd})
        if apart and len(apart) <= min(12, len(rows) // 2):
            out["rows_in_another_state_than_most"] = apart
        return out

    def newest(self, rows: Sequence[Record], show: int = 4) -> List[Dict[str, Any]]:
        """The last few rows by the date that sets the rows apart, each with that date."""
        key = self.date_field(rows)
        dated = sorted(
            ((as_date(r.fields.get(key, "")) or "", i, r) for i, r in enumerate(rows)),
            key=lambda x: (x[0], x[1]),
            reverse=True,
        )
        return [
            {"id": r.id, **(_what_it_is_of(r) or ({"name": r.called} if r.label else {})), key: at}
            for at, _, r in dated[:show]
            if at
        ]

    def on_the_day(self, rows: Sequence[Record], day: str, show: int = 12) -> Dict[str, Any]:
        """The rows that held on one day gone by: begun by its end, and not over before it."""
        ends = self.ends_of(rows)
        begins = ends[0] if ends else self.date_field(rows)
        held = []
        for r in rows:
            if ends:
                begun, over = self.period_of(r, ends)
            else:
                begun = as_date(r.fields.get(begins, ""))
                over = begun
            if not begun or begun[:10] > day or (over or "9999")[:10] < day:
                continue
            row = {"id": r.id, "name": r.label or r.id, "from": begun[:16].replace("T", " ")}
            held.append({**row, "to": over[:16].replace("T", " ") if over else "not ended"})
        return {
            "day": day,
            "matched": len(held),
            "rows": sorted(held, key=lambda row: row["from"], reverse=True)[:show],
            "read_this": "these are the rows of the day the question names; the lists beside this "
            "one are of today and of the whole register, and say nothing of that day",
        }

    def at_a_glance(self, register: str, day: str = "", now: str = "") -> Dict[str, Any]:
        """A whole register in a few lines: how many rows, in which states, from when to when.

        "What is still under warranty?" was answered with two units whose cover had ended three
        months before: their rows said "active", and only a lookup of the register compares the
        dates with today.

        "Which incidents are still open?" was answered from the three rows the search had found:
        one, of six. What the search finds is near the question, and not what is in the register.
        """
        rows = self.rows.get(register) or []
        if len(rows) < 4:
            return {}
        out: Dict[str, Any] = {"rows_in_all": len(rows)}
        states = {k: held for k, held in self._states(rows).items() if len(held) > 1}
        # Of rows that all have a last day: a log's open rows have none, and are not left out.
        ends = self.ends_of(rows)
        if now and ends and all(self.period_of(r, ends)[1] for r in rows):
            out.update(self.in_force(rows, now))
        if states:
            out["how_many_in_each_state"] = states
        for key, held in ({} if "which_hold_now" in out else states).items():
            left = [
                r
                for r in rows
                if r.fields.get(key) and not _FINISHED_STATE_RE.match(r.fields[key].strip())
            ]
            if 0 < len(left) < len(rows) and len(left) <= 12:
                # With no date beside them, alarms of September were given as those of 9 July.
                begins = (self.ends_of(rows) or ("",))[0]
                out["not_finished"] = [
                    {
                        "id": r.id,
                        # A table of ids and dates was the answer to "what's on the risk register?":
                        # the name of the row about a leak was its number (BUG-2390).
                        **(_what_it_is_of(r) or {"name": r.label}),
                        key: r.fields[key][:80],
                        **({"since": r.fields[begins][:10]} if r.fields.get(begins) else {}),
                    }
                    for r in left
                ]
                break
        dates = self.newest(rows, len(rows))
        if len(dates) > 1:
            key = next(k for k in dates[0] if k not in ("id", "name"))
            if dates[0][key] != dates[-1][key]:
                out["dates"] = f"{key} from {dates[-1][key]} to {dates[0][key]}"
                out["newest"] = dates[:4]
                if day:
                    out = {"on_that_day": self.on_the_day(rows, day), **out}
        return out

    @staticmethod
    def due_of(row: Record) -> Optional[Tuple[str, str]]:
        """(field, day) of the date a row is to be done by, when it holds one."""
        for key, value in row.fields.items():
            due = as_date(value) if _DUE_FIELD_RE.search(key) else None
            if due:
                return key, due[:10]
        return None

    @staticmethod
    def waiting(row: Record, due: str) -> bool:
        """Whether a row is still to be done: no finished state, and nothing done since."""
        if any(
            _FINISHED_STATE_RE.match(v.strip())
            for k, v in row.fields.items()
            if _STATE_FIELD_RE.search(k)
        ):
            return False
        done = max(
            (as_date(v) or "" for k, v in row.fields.items() if _DONE_FIELD_RE.search(k)),
            default="",
        )
        return done[:10] < due[:10]

    @classmethod
    def past_due(cls, rows: Sequence[Record], today: str, show: int = 40) -> Dict[str, Any]:
        """The rows whose due date has passed with nothing recorded as done since.

        Ten inspections were listed with their due dates, six of them weeks past, under "no record
        is overdue": no row holds that word, and the dates were not compared (BUG-1944). Twelve
        of twenty-two were shown, and the twelve were given as all of them (BUG-2147).
        """
        late: List[Dict[str, Any]] = []
        for r in rows:
            key, due = cls.due_of(r) or ("", "")
            if due and due < today[:10] and cls.waiting(r, due):
                late.append({"id": r.id, "name": r.label or r.id, key: due})
        if not late:
            return {}
        return {
            "past_their_due_date": {
                "matched": len(late),
                "rows": sorted(late, key=lambda row: str(list(row.values())[-1]))[:show],
                **({"not_listed_here": len(late) - show} if len(late) > show else {}),
                "read_this": f"today is {today[:10]}: these are overdue, whatever word their "
                "status holds, since nothing is recorded as done after the date they were due",
            }
        }

    @staticmethod
    def totals(rows: Sequence[Record]) -> Dict[str, float]:
        """The sum of each field that may be added up, over these rows.

        Four amounts of a cost register were added by the model: 36,800 in one answer and 66,550
        in the next, for 39,800 (BUG-1961).
        """
        sums: Dict[str, float] = {}
        if len(rows) < 2:
            return sums
        for key in sorted({k for r in rows for k in r.fields if _ADDS_UP_RE.search(k)}):
            values = [r.fields[key].strip() for r in rows if r.fields.get(key, "").strip()]
            if len(values) > 1 and all(_NUMBER_RE.fullmatch(v) for v in values):
                sums[key] = round(sum(float(v.replace(",", "")) for v in values), 2)
        return sums

    @staticmethod
    def against_budget(sums: Dict[str, float]) -> Dict[str, Any]:
        """What is spent and what is promised beside the budget, where a register holds all three.

        "How are we doing overall?" was told of 43,359 under budget, with 66,150 more committed
        and accrued: more than the budget once it is paid (BUG-2148).
        """

        def of(words: str) -> List[str]:
            return [k for k in sums if re.search(words, k, re.IGNORECASE)]

        budget, spent, promised = of("budget"), of("actual|spent"), of("committed|accrued")
        owed = sum(sums[k] for k in promised)
        if len(budget) != 1 or len(spent) != 1 or not owed:
            return {}
        has, gone = sums[budget[0]], sums[spent[0]]
        return {
            "against_the_budget": {
                "budget": has,
                "spent": gone,
                "left_of_the_budget_now": round(has - gone, 2),
                "spent_with_committed_and_accrued": round(gone + owed, 2),
                "left_once_those_are_paid": round(has - gone - owed, 2),
                "read_this": "less than nothing left is over the budget. Give both: what is "
                "spent, and what it comes to with what is committed and accrued",
            }
        }

    @staticmethod
    def over_budget(rows: Sequence[Record], show: int = 10) -> Dict[str, Any]:
        """The rows that spent more than their budget, the furthest over first, and by how much.

        "What's behind the biggest one?" was told of the line with the largest amount spent,
        1,600 over, and not of the one 3,240 over: no row says by how much (BUG-2158).
        """
        over = []
        for r in rows:
            held = {}
            for name, words in (("budget", "budget"), ("spent", "actual|spent")):
                keys = [k for k in r.fields if re.search(words, k, re.IGNORECASE)]
                values = [r.fields[k].strip().replace(",", "") for k in keys]
                numbers = [float(v) for v in values if _NUMBER_RE.fullmatch(v)]
                if len(numbers) == 1:
                    held[name] = numbers[0]
            if len(held) == 2 and held["spent"] > held["budget"]:
                by = round(held["spent"] - held["budget"], 2)
                over.append({"id": r.id, "name": r.label, **held, "over_by": by})
        if not over:
            return {}
        over.sort(key=lambda o: (-o["over_by"], o["id"]))
        return {
            "over_their_budget": {
                "how_many": len(over),
                "over_by_in_all": round(sum(o["over_by"] for o in over), 2),
                "furthest_over_first": over[:show],
                "read_this": "the biggest overspend is the first of these, and not the row with "
                "the largest amount. Name each with what it is over by",
            }
        }

    @staticmethod
    def spent_most(rows: Sequence[Record], show: int = 5) -> Dict[str, Any]:
        """The rows with the largest amounts spent, largest first, where a register holds them.

        "What is costing us the most?" was answered with 4,200, the largest of three rows that a
        search had shown, in a register whose first is 38,150 (BUG-2216).
        """
        spent = []
        for r in rows:
            keys = [k for k in r.fields if re.search("actual|spent", k, re.IGNORECASE)]
            values = [r.fields[k].strip().replace(",", "") for k in keys]
            numbers = [float(v) for v in values if _NUMBER_RE.fullmatch(v)]
            if len(numbers) == 1:
                when = next((v for k, v in r.fields.items() if re.search("period", k, re.I)), "")
                its = {"for_the_period": when} if when else {}
                spent.append({"id": r.id, "name": r.label, "spent": numbers[0], **its})
        if len(spent) < 4:
            return {}
        spent.sort(key=lambda o: (-o["spent"], o["id"]))
        return {"largest_amounts_spent_first": spent[:show]}

    @staticmethod
    def below_their_minimum(every: Sequence[Record]) -> Dict[str, Any]:
        """The rows of which there is less than the least the register says to keep.

        "What spare parts are running low?" was looked for under the state 'low', which no spare
        part had: the belts were 'on_order'. The amounts say it, whatever the state, so every row
        of the register is read and not those a condition kept.
        """
        short = []
        for r in every:
            least = next((v for k, v in r.fields.items() if _LEAST_KEPT_RE.fullmatch(k)), "")
            held = next((v for k, v in r.fields.items() if _HELD_RE.fullmatch(k)), "")
            if not (_NUMBER_RE.fullmatch(least.strip()) and _NUMBER_RE.fullmatch(held.strip())):
                continue
            if float(held) < float(least):
                kinds = {k: v for k, v in r.fields.items() if k.endswith(("Kind", "Category"))}
                state = r.fields.get("recordStatus", "")
                short.append(
                    {"id": r.id, "name": r.label, "held": held, "least_to_keep": least, **kinds,
                     **({"recordStatus": state} if state else {})}
                )  # fmt: skip
        return {"below_the_least_to_keep": short} if short else {}

    @staticmethod
    def newest_day(rows: Sequence[Record], today: str) -> str:
        """The latest day, up to today, on which any of these rows began, happened or was done."""
        days = (
            as_date(value)
            for r in rows
            for key, value in r.fields.items()
            if key not in _FILING
            and any(
                shape.search(key)
                for shape in (_BEGINS_FIELD_RE, _DONE_FIELD_RE, _HAPPENED_FIELD_RE)
            )
        )
        return max((d[:10] for d in days if d and d[:10] <= today[:10]), default="")

    @staticmethod
    def ends_of(rows: Sequence[Record]) -> Optional[Tuple[str, str]]:
        """The two fields that say from when to when a row holds, when a register has them."""
        first: Counter = Counter()
        last: Counter = Counter()
        for r in rows:
            for key, value in r.fields.items():
                if key in _FILING or not as_date(value):
                    continue
                if _BEGINS_FIELD_RE.match(key):
                    first[key] += 1
                elif _ENDS_FIELD_RE.match(key):
                    last[key] += 1
        # A pair is named alike: effectiveFrom ends with effectiveTo and not with endedAt.
        pairs = [
            (min(first[a], last[b]), a[:4] == b[:4], a, b) for a in first for b in last if a != b
        ]
        return max(pairs)[2:] if pairs else None

    @staticmethod
    def period_of(row: Record, ends: Tuple[str, str]) -> Tuple[Optional[str], Optional[str]]:
        """From when to when one row holds; a last day that is only a day is a whole day."""
        begun, over = (as_date(row.fields.get(key, "")) for key in ends)
        return begun, f"{over}T23:59:59" if over and len(over) == 10 else over

    def in_force(self, rows: Sequence[Record], now: str, show: int = 8) -> Dict[str, Any]:
        """Which rows of a register hold now, which are over and which are still to come.

        Closures of last autumn were given as "closed now", and the one that was running was not
        among them: each row held its two dates, and nobody had compared them (BUG-1958).

        A row that has begun and has no last day holds while its state does not say otherwise.
        "How many alarms are active now?" was answered "none" with eight that nobody had resolved:
        only the ones that were over had an end (28 December 2026).
        """
        ends = self.ends_of(rows)
        if not ends:
            return {}
        moment = str(now).replace(" ", "T")
        held: Dict[str, List[Dict[str, str]]] = {"now": [], "ahead": [], "over": []}
        marked_on: List[Dict[str, str]] = []
        for r in rows:
            begun, over = self.period_of(r, ends)
            state = next((r.fields[k] for k in sorted(r.fields) if _STATE_FIELD_RE.search(k)), "")
            said = state.strip()
            ended = not said or _FINISHED_STATE_RE.match(said) or _DOES_NOT_HOLD_RE.match(said)
            if not begun or (not over and ended):
                continue  # with neither a last day nor a state, nothing says that it holds
            if over:
                which = "ahead" if begun > moment else "over" if over <= moment else "now"
            else:
                which = "ahead" if begun > moment else "now"
            held[which].append(
                {
                    "id": r.id,
                    "name": r.label or r.id,
                    **_what_it_is_of(r),
                    "from": begun[:16].replace("T", " "),
                    "to": over[:16].replace("T", " ") if over else "no end recorded",
                }
            )
            if which == "over" and _STILL_ON_RE.match(said):
                # Without what it is, each was given the subject of another contract (BUG-2360).
                its = _what_it_is_of(r) or {"name": r.label or r.id}
                marked_on.append({"id": r.id, **its, "ended": over[:10], "status_says": state})
        if not any(held.values()):
            return {}
        out: Dict[str, Any] = {"at": moment[:16].replace("T", " ")}
        for which, name in (("now", "in_force_now"), ("ahead", "still_to_come")):
            some = sorted(held[which], key=lambda row: row["from"])
            out[name] = {"matched": len(some), **({"rows": some[:show]} if some else {})}
        out["already_over"] = len(held["over"])
        if marked_on:
            out["over_and_still_marked_as_on"] = marked_on[:show]
        out["read_this"] = (
            "a row that is over says how it was then: never give it as how things are now"
            + (", whatever its status says" if marked_on else "")
        )
        return {"which_hold_now": out}

    def running_into(
        self, rows: Sequence[Record], key: str, start: str, show: int = 8
    ) -> List[Dict[str, str]]:
        """The rows that began before a period and had not ended when it began."""
        ends, low = self.ends_of(rows), as_date(start)
        if not ends or not low or key not in ends:
            return []
        low = low if "T" in low else f"{low}T00:00"
        kept = []
        for r in rows:
            begun, over = self.period_of(r, ends)
            if begun and over and begun[:16] < low[:16] < over[:16]:
                kept.append(r.shown())
        return kept[:show]

    def just_over(
        self, rows: Sequence[Record], key: str, now: str, days: int = 90, show: int = 6
    ) -> Dict[str, Any]:
        """The rows that ran out shortly before now, for a period that begins now.

        "Which contracts are coming to an end?" was answered with the one that ends next March.
        The lift contract had ended two days before, and its row still said "Active".
        """
        ends = self.ends_of(rows)
        if not ((ends and key == ends[1]) or _RUNS_OUT_RE.search(key)):
            return {}
        today = date.fromisoformat(str(now)[:10])
        since = (today - timedelta(days=days)).isoformat()
        gone = [
            (stamp[:10], r)
            for r in rows
            for stamp in [as_date(r.fields.get(key, "")) or ""]
            if since <= stamp[:10] < str(now)[:10]
        ]
        if not gone:
            return {}
        return {
            "ran_out_shortly_before_this_period": {
                "matched": len(gone),
                "rows": [r.shown() for _, r in sorted(gone, key=lambda x: x[0], reverse=True)][
                    :show
                ],
                "read_this": f"their '{key}' passed in the {days} days before today: name them "
                "too, as already past, whatever word their status holds",
            }
        }

    # ------------------------------------------------------------------ by field
    def fields_of(self, register: str) -> Dict[str, List[str]]:
        """Each field of a register with a few of its commonest values."""
        counts: Dict[str, Counter] = {}
        for record in self.rows.get(register, []):
            for key, value in record.fields.items():
                if key not in _FILING:
                    counts.setdefault(key, Counter())[value[:60]] += 1
        return {
            key: [v for v, _ in c.most_common(5 if len(c) <= 12 else 2)]
            for key, c in sorted(counts.items())
        }

    @staticmethod
    def field_named(rows: Sequence[Record], name: str) -> str:
        """The register's own spelling of a field name, or ""."""
        want = "".join(words(name)) or plain(name).replace(" ", "")
        keys = {k for r in rows for k in r.fields}
        if want in _A_KIND and not any("".join(words(k)) == want for k in keys):
            # "By type", of a register whose only such field is incidentCategory.
            kinds = [k for k in sorted(keys) if words(k) and words(k)[-1] in _A_KIND]
            if len(kinds) == 1:
                return kinds[0]
        for key in sorted(keys):
            if plain(key).replace(" ", "") == want or "".join(words(key)) == want:
                return key
        if want in ("id", "name", "label"):
            return "id" if want == "id" else "name"
        if any_date(name):
            # "Date" is any date. Read as completedDate, the only field with the word in it,
            # two of the four incidents since September were not counted: they are still open.
            return ""
        near = [k for k in sorted(keys) if want and want in "".join(words(k))]
        return near[0] if len(near) == 1 else ""

    @staticmethod
    def _has(value: str, wanted: str, loose: bool) -> bool:
        said = [value, *value.split("; ")]
        parts = [plain(p) for p in said]
        parts += [plain(_RUN_TOGETHER_RE.sub(" ", p)) for p in said if _RUN_TOGETHER_RE.search(p)]
        if wanted in parts or _joined(wanted) in [_joined(p) for p in parts]:
            return True
        return loose and any(re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", p) for p in parts)

    def rows_where(self, rows: Sequence[Record], name: str, value: Any) -> Filtered:
        """Rows whose field holds a value; the value's own field when the named one lacks it."""
        value = [without_that(v) for v in value] if isinstance(value, list) else without_that(value)
        tests = tests_of(value)
        if tests:
            return self._compared(rows, name, tests)
        wanted = plain(value)
        real = self.field_named(rows, name)
        for loose in (False, True):
            if real:
                kept = [r for r in rows if self._has(r.value(real), wanted, loose)]
                if kept:
                    return Filtered(kept, real)
        if real and re.fullmatch(r"[a-z][a-z -]{3,}", wanted):
            # A kind that is held as "extinguisher" was looked for as "extinguishers": none of 33.
            one = re.sub(r"(?<=\w{2})(?:(?<=[sxz])es|(?<=[cs]h)es|(?<![su])s)$", "", wanted)
            for other in (one, re.sub(r"ies$", "y", wanted), f"{wanted}s"):
                kept = [r for r in rows if self._has(r.value(real), other, True)]
                if kept:
                    return Filtered(kept, real)
        elsewhere: Dict[str, List[Record]] = {}
        # Words inside a longer text are looked at only when the register has no such field at
        # all: a value missing from a field it does have is an answer, not a wrong field name.
        for loose in (False, True) if not real else (False,):
            for record in rows:
                for key, held in record.fields.items():
                    if key not in _FILING and key != real and self._has(held, wanted, loose):
                        elsewhere.setdefault(key, []).append(record)
            if elsewhere:
                break
        same_rows = len({tuple(r.iri for r in kept) for kept in elsewhere.values()}) == 1
        if same_rows:
            key, kept = next(iter(elsewhere.items()))
            said = f"'{name}' has no row with that value; it is recorded in the field '{key}'"
            return Filtered(kept, key, said)
        if elsewhere:
            named = ", ".join(sorted(elsewhere))
            return Filtered([], real, f"the value '{value}' is held in several fields: {named}")
        if not real:
            return Filtered([], "", f"this register has no field '{name}'")
        return Filtered([], real, f"no row has the value '{value}' in '{real}' or any other field")

    def _compared(
        self, rows: Sequence[Record], name: str, tests: Sequence[Tuple[str, Any]]
    ) -> Filtered:
        """Rows that meet comparisons, with a value or with another field of the same row."""
        real = self.field_named(rows, name)
        if not real:
            return Filtered([], "", f"this register has no field '{name}'")
        kept, said = list(rows), []
        # "startsAt from 2026-11-12" of sessions whose start is 13:00 and whose day stands in
        # another field kept no row, and a room with a lesson that day was said to have none.
        held = [r.value(real) for r in rows if r.value(real)]
        clocks = bool(held) and all(_CLOCK_ONLY_RE.match(str(v)) for v in held)
        its_day = self.date_field(rows, real) if clocks else ""
        for how, operand in tests:
            other = ""
            if its_day and as_date(operand):
                day = str(as_date(operand))[:10]
                kept = [r for r in kept if passes(r.value(its_day), how, day)]
                said.append(f"{its_day} {how} {day} ('{real}' holds times of day only)")
                continue
            if isinstance(operand, str) and _figure(operand) is None and not as_date(operand):
                other = self.field_named(rows, operand)
            kept = [
                r for r in kept if passes(r.value(real), how, r.value(other) if other else operand)
            ]
            said.append(f"{real} {how} {other or operand}")
        both = sum(1 for r in rows if r.value(real))
        return Filtered(
            kept,
            real,
            f"kept the rows with {' and '.join(said)}; {both} of {len(rows)} rows hold '{real}'",
        )

    @staticmethod
    def date_field(rows: Sequence[Record], name: str = "") -> str:
        """The field that dates each row: the one named, else the date field that varies most.

        A date every row shares is the document's, not the record's (lesson #206).
        """
        if name:
            real = Registers.field_named(rows, name)
            # A named field that holds no date dates nothing: a session's "starts at" is 09:00,
            # and its day is in another field.
            if real and any(as_date(r.value(real)) for r in rows):
                return real
        spread: Dict[str, set] = {}
        dated: Counter = Counter()
        for record in rows:
            for key, value in record.fields.items():
                stamp = as_date(value)
                if stamp and key not in _FILING:
                    spread.setdefault(key, set()).add(stamp)
                    dated[key] += 1
        if not spread:
            return ""
        return max(spread, key=lambda k: (min(len(spread[k]), dated[k]), dated[k], k))

    @staticmethod
    def between(
        rows: Sequence[Record], key: str, start: Optional[str], end: Optional[str]
    ) -> List[Record]:
        """Rows dated inside [start, end], compared to the precision both sides have.

        A bare end date includes that whole day, and a record that gives only a day is inside a
        period that starts at midnight of it: "from 9 October 00:00" kept no session of the 9th.
        """
        low, high = as_date(start), as_date(end)
        kept = []
        for record in rows:
            stamp = as_date(record.fields.get(key, ""))
            if stamp is None:
                continue
            if low and stamp[: len(low)] < low[: len(stamp)]:
                continue
            if high and stamp[: len(high)] > high[: len(stamp)]:
                continue
            kept.append(record)
        return kept


_KEPT = Kept("registers", lambda b: bool(b.rows))


async def current(run: RunQuery, classes: Sequence[Any], key: str) -> Registers:
    """The active building's registers."""
    return await _KEPT.get(key, lambda: Registers.load(run, classes))


def invalidate() -> None:
    """Forget the rows, after the graph was changed."""
    _KEPT.forget()
