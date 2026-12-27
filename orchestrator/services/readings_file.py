"""A manager's export of readings, understood: whose they are, when they were taken, in what unit.

What a building manager can nearly always supply is a file saved from the building management
system: one column for each point, or one row for each reading, with local times, a title above
the header, and units in brackets. This works out which it is by looking at the file beside the
building's model, and says what it understood and what it could not place, before anything is
written. ``scripts/load_readings.py`` does the writing.

Nothing here names a building, a product or a file.
"""

from __future__ import annotations

import csv
import difflib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)
from zoneinfo import ZoneInfo

#: How many rows are looked at to understand a file, and how far down its header may stand.
_LOOKED_AT, _TITLE_LINES = 2000, 40
_MOST = 0.8
SUFFIXES = (".csv", ".tsv", ".txt", ".xlsx")

NOTHING = frozenset(
    ("", "-", "--", "?", "n/a", "na", "nan", "null", "none", "no data", "nodata", "bad", "error",
     "#n/a", "unavailable", "unknown", "offline", "missing", "invalid", "not available", "fault")
)  # fmt: skip
_STATES = {
    **dict.fromkeys(("on", "true", "yes", "open", "active", "occupied", "running", "alarm"), 1.0),
    **dict.fromkeys(
        ("off", "false", "no", "closed", "inactive", "unoccupied", "vacant", "stopped", "normal"),
        0.0,
    ),
}
_VALUE_NAMES = ("value", "reading", "val", "measurement", "present value", "presentvalue", "data")
_UNIT_NAMES = ("unit", "units", "uom")
#: A column that says whether each reading is good, and the words with which it says that one is not.
_STATUS_NAMES = ("status", "quality", "reliability", "trend flags", "flags", "point status")
_NOT_GOOD = re.compile(
    r"\b(?:down|faults?|stale|bad|offline|disabled|unreliable|invalid|comm\w*|error)\b", re.I
)
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


class NotUnderstood(ValueError):
    """The file cannot be read without being told more; the text says what."""

    unplaced: Tuple[str, ...] = ()  # the names in the file that no sensor has


# ---------------------------------------------------------------- the file as rows
def rows_of(path: Path) -> Iterator[List[str]]:
    """The cells of a text export or of an Excel file's first sheet, as text."""
    if path.suffix.lower() == ".xlsx":
        import openpyxl

        sheet = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
        for row in sheet.iter_rows(values_only=True):
            yield ["" if c is None else c.isoformat(" ") if _dated(c) else str(c) for c in row]
        return
    raw = path.open("rb").read(4)
    code = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        with path.open(encoding=code, newline="") as fh:
            head = fh.read(200_000)
    except UnicodeDecodeError:
        code = "cp1252"
        head = path.open(encoding=code, newline="").read(200_000)
    with path.open(encoding=code, newline="", errors="replace") as fh:
        yield from csv.reader(fh, delimiter=_delimiter(head))


def _dated(cell: Any) -> bool:
    return isinstance(cell, datetime)


def _delimiter(head: str) -> str:
    """The separator that cuts most lines into the same number of cells, more than one."""
    lines = [ln for ln in head.splitlines()[:200] if ln.strip()]
    best, found = (0, 0), ","
    for mark in ("\t", ";", ",", "|"):
        counts = Counter(ln.count(mark) for ln in lines if mark in ln)
        if counts:
            cells, times = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
            if (times, cells) > best:
                best, found = (times, cells), mark
    return found


# ---------------------------------------------------------------- times
_DATE = re.compile(
    r"(?P<a>\d{1,4})[-/. ](?P<b>\d{1,2}|[A-Za-z]{3,9})[-/. ](?P<c>\d{2,4})"
    r"(?:[T ,]+(?P<h>\d{1,2}):(?P<m>\d{2})(?::(?P<s>\d{2})(?:[.,]\d+)?)?\s*(?P<half>[AaPp]\.?[Mm]\.?)?)?"
    r"(?:\s*(?P<zone>Z|UTC|GMT|[+-]\d{2}:?\d{2})(?:\s+[A-Za-z_/]+)?|\s+(?P<name>[A-Z]{3,5}))?"
)
_WEEKDAY = re.compile(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*[, ]+", re.IGNORECASE)
_MONTH_BEFORE = re.compile(r"^([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})")
_CLOCK = re.compile(r"\d{1,2}:\d{2}(:\d{2}([.,]\d+)?)?\s*([AaPp]\.?[Mm]\.?)?")
_EPOCH = re.compile(r"1\d{9}(\d{3})?(\.\d+)?")
DAY_FIRST, MONTH_FIRST = "day-first", "month-first"


def when(text: str, order: str = "") -> Optional[Tuple[datetime, Union[bool, str]]]:
    """(the moment, whether its zone was written with it); None when the text is no moment.

    A moment with its distance from UTC comes back in UTC. One without comes back as it was
    written, with the short name of its zone ("EST") where the text gives one.
    """
    said = _MONTH_BEFORE.sub(r"\2 \1 \3", _WEEKDAY.sub("", text.strip()))
    if _EPOCH.fullmatch(said):
        seconds = float(said)
        seconds = seconds / 1000.0 if seconds > 1e11 else seconds
        return datetime.fromtimestamp(seconds, timezone.utc).replace(tzinfo=None), True
    m = _DATE.fullmatch(said)
    if not m:
        return None
    a, b, c = m["a"], m["b"], m["c"]
    if len(a) == 4:
        year, month, day = a, b, c
    elif b.isalpha():
        year, month, day = c, b, a
    elif order == MONTH_FIRST:
        year, month, day = c, a, b
    else:
        year, month, day = c, b, a
    month_no = _MONTHS.get(month[:3].lower(), 0) if month.isalpha() else int(month)
    hour = int(m["h"] or 0)
    if m["half"]:
        hour = hour % 12 + (12 if m["half"][0] in "pP" else 0)
    try:
        full = int(year) + (2000 if len(year) == 2 else 0)
        dt = datetime(full, month_no, int(day), hour % 24, int(m["m"] or 0), int(m["s"] or 0))
    except ValueError:
        return None
    dt += timedelta(days=hour // 24)  # some systems write midnight as 24:00
    zone = m["zone"]
    if not zone:
        return dt, m["name"] or False
    if zone in ("Z", "UTC", "GMT"):
        return dt, True
    away = int(zone[1:3]) * 60 + int(zone[-2:])
    return dt - timedelta(minutes=away if zone[0] == "+" else -away), True


def _dates(text: str) -> bool:
    """Whether a cell is a moment, in either order of day and month."""
    return bool(when(text) or when(text, MONTH_FIRST))


def order_of_dates(said: Sequence[str], now: Optional[datetime] = None) -> Tuple[str, bool]:
    """(day-first or month-first, whether the file settles it) for dates such as 03/04/2026.

    A number above 12 settles it. If there is none, the reading that would put a measurement in
    the future is not the right one, and then the one that leaves the smaller gaps.
    """
    pairs = []
    for text in said:
        m = _DATE.fullmatch(text.strip())
        if not m or len(m["a"]) == 4 or m["b"].isalpha():
            return DAY_FIRST, True  # not that kind of date
        pairs.append((int(m["a"]), int(m["b"])))
    if any(a > 12 for a, _ in pairs):
        return DAY_FIRST, True
    if any(b > 12 for _, b in pairs):
        return MONTH_FIRST, True
    if all(a == b for a, b in pairs):
        return DAY_FIRST, True
    now = (now or datetime.now(timezone.utc).replace(tzinfo=None)) + timedelta(days=1)
    read: Dict[str, List[datetime]] = {}
    for order in (DAY_FIRST, MONTH_FIRST):
        read[order] = [dt[0] for dt in (when(t, order) for t in said) if dt]
    past = [o for o in read if read[o] and max(read[o]) <= now]
    if len(past) == 1:
        return past[0], True

    def widest(order: str) -> timedelta:
        days = sorted(set(read[order]))
        return max((b - a for a, b in zip(days, days[1:])), default=timedelta(0))

    day, month = widest(DAY_FIRST), widest(MONTH_FIRST)
    if day == month:
        return DAY_FIRST, False
    return (DAY_FIRST if day < month else MONTH_FIRST), True


class Clock:
    """Turns a building's written local times into UTC, through the hour that comes twice."""

    def __init__(self, zone: str, order: str) -> None:
        self.zone, self.order = ZoneInfo(zone), order
        self._last: Dict[Any, datetime] = {}
        self._newest_first: Dict[Any, bool] = {}
        self._seen: Dict[str, Optional[Tuple[datetime, Union[bool, str]]]] = {}

    def utc(self, text: str, series: Any = None) -> Optional[datetime]:
        """The moment in UTC, without a zone, as the stores keep it."""
        if text not in self._seen:
            if len(self._seen) > 200_000:
                self._seen.clear()
            self._seen[text] = when(text, self.order)
        found = self._seen[text]
        if found is None:
            return None
        dt, zoned = found
        if zoned is True:
            return dt
        here = [dt.replace(tzinfo=self.zone, fold=f) for f in (0, 1)]
        first, again = (t.astimezone(timezone.utc).replace(tzinfo=None) for t in here)
        if zoned:  # "EST" or "EDT" says which; the short name of another zone is no time here
            named = {t.tzname(): u for t, u in zip(reversed(here), (again, first))}
            return named.get(str(zoned))
        before, out = self._last.get(series), first
        # In autumn an hour is written twice. Which of the two is meant follows from where this
        # series has already got to, and from whether it runs forwards or newest first.
        if again > first and before is not None:
            down = self._newest_first.get(series, False)
            out = again if (before > again if down else before >= first) else first
        if before is not None and out != before:
            self._newest_first[series] = out < before
        self._last[series] = out
        return out


# ---------------------------------------------------------------- values
_NUMBER = re.compile(r"([-+]?(?:\d{1,3}(?:[,' ]\d{3})+|\d*)(?:[.]\d+)?(?:[eE][-+]?\d+)?)\s*(.*)")


def number(text: str, comma: bool = False) -> Optional[Tuple[float, str]]:
    """(the value, a unit written after it), a state as 1 or 0, or None."""
    from orchestrator.services.units import is_known

    said = text.strip()
    state = _STATES.get(said.lower())
    if state is not None:
        return state, ""
    if comma or (_COMMA.fullmatch(said) and "." not in said):
        said = said.replace(".", "").replace(",", ".")
    m = _NUMBER.fullmatch(said)
    if not m or not re.search(r"\d", m[1]):
        return None
    if m[2] and not is_known(m[2]):
        return None  # "12:30", "3 faults"
    try:
        return float(re.sub(r"[ ,']", "", m[1])), m[2]
    except ValueError:
        return None


# ---------------------------------------------------------------- names
#: Figures that can only have a decimal comma, and only a decimal point: 1,234 and 1.234 are neither.
_COMMA = re.compile(r"[-+]?(?:\d+,(?:\d{1,2}|\d{4,})|0,\d+)")
_POINT = re.compile(r"[-+]?(?:\d+\.(?:\d{1,2}|\d{4,})|0\.\d+)")
_BRACKETS = re.compile(r"\s*[\[(]([^\[\]()]{1,16})[\])]\s*$")


def plain(name: str) -> str:
    """A name without what differs between a file and a model: case, marks and a unit."""
    from orchestrator.services.units import is_known

    m = _BRACKETS.search(name)
    if m and is_known(m[1]):
        name = name[: m.start()]
    return re.sub(r"[\W_]+", " ", name).strip().casefold()


@dataclass
class Names:
    """The model's sensors under every name a file may use for them."""

    by_id: Dict[str, Any]
    by_name: Dict[str, List[Any]]

    @classmethod
    def of(cls, points: Iterable[Any], given: Optional[Dict[str, str]] = None) -> "Names":
        """The sensors by their ids, names and labels, and by what ``given`` calls them."""
        by_id: Dict[str, Any] = {}
        by_name: Dict[str, List[Any]] = {}
        for p in points:
            by_id[p.uuid] = p
            for name in {plain(p.local), plain(p.label), plain(p.uuid)} - {""}:
                by_name.setdefault(name, []).append(p)
        names = cls(by_id, by_name)
        for theirs, ours in (given or {}).items():
            found = names.find(ours)[0]
            if found is None:
                raise NotUnderstood(f"the list of names gives '{ours}', which is no sensor here")
            names.by_id[theirs] = found
        return names

    def find(self, said: str) -> Tuple[Optional[Any], str]:
        """(the sensor, "") or (None, why there is none)."""
        said = said.strip()
        if said in self.by_id:
            return self.by_id[said], ""
        last = re.split(r"[/\\]", said)[-1].strip()
        if last != said and " " in plain(last) and self.by_name.get(plain(last)):
            said = last  # "/Server 1/AHU1/AHU1.SAT": where the point is kept, and then its name
        held = self.by_name.get(plain(said), [])
        if len({p.uuid for p in held}) == 1:
            return held[0], ""
        if held:
            return None, f"{len(held)} sensors have this name"
        near = self.nearest(said)
        return None, "no sensor has this name" + (f"; the nearest is '{near}'" if near else "")

    def nearest(self, said: str) -> str:
        """The label of the sensor whose name is most like this one, or ""."""
        near = difflib.get_close_matches(plain(said), self.by_name, n=1, cutoff=0.7)
        return self.by_name[near[0]][0].label if near else ""


# ---------------------------------------------------------------- the file understood
WIDE, LONG, SINGLE = "a column for each sensor", "a row for each reading", "one sensor"


@dataclass
class Series:
    """What one column, or one name in the sensor column, was taken for."""

    said: str
    sensor: Any = None
    why: str = ""
    file_unit: str = ""
    unit: str = ""
    convert: Optional[Callable[[float], float]] = None
    read: int = 0
    empty: int = 0
    odd: Counter = field(default_factory=Counter)
    first: Optional[datetime] = None
    last: Optional[datetime] = None
    before: Optional[datetime] = None
    same: int = 0
    low: Optional[float] = None
    high: Optional[float] = None

    def take(self, at: datetime, value: float) -> None:
        self.read += 1
        self.same += at == self.before
        self.before = at
        self.first = at if self.first is None or at < self.first else self.first
        self.last = at if self.last is None or at > self.last else self.last
        self.low = value if self.low is None or value < self.low else self.low
        self.high = value if self.high is None or value > self.high else self.high


@dataclass
class Export:
    """One file: its shape, its columns, and its readings on demand."""

    path: Path
    names: Names
    unit_of: Callable[[Any], str]
    zone: str
    order: str = ""
    shape: str = ""
    header: List[str] = field(default_factory=list)
    series: Dict[str, Series] = field(default_factory=dict)
    undated: int = 0
    not_good: int = 0
    settled: bool = True
    _at: Tuple[int, ...] = ()
    _who: int = -1
    _value: int = -1
    _unit: int = -1
    _status: int = -1
    _skip: int = 0
    _comma: bool = False

    # -------------------------------------------------------------- understanding it
    def understand(self) -> "Export":
        """Find the header, the times and the sensors. Raises NotUnderstood with what is missing."""
        top: List[List[str]] = []
        for i, row in enumerate(rows_of(self.path)):
            top.append([c.strip() for c in row])
            if i >= _LOOKED_AT:
                break
        start = next((i for i, r in enumerate(top[:_TITLE_LINES]) if self._times_in(r)), None)
        if start is None:
            raise NotUnderstood("no column of dates and times was found")
        if start == 0:
            raise NotUnderstood("there is no line of column names above the readings")
        above = next((i for i in range(start - 1, -1, -1) if sum(map(bool, top[i])) > 1), None)
        if above is None:
            raise NotUnderstood("there is no line of column names above the readings")
        self.header, self._skip = top[above], start
        body = [r for r in top[start:] if any(r)]
        width = max(len(self.header), max(map(len, body)))
        cols = [[r[c] if c < len(r) else "" for r in body] for c in range(width)]
        self.header += [""] * (width - len(self.header))
        # Some systems call the columns Point_1 and Point_2 and say above them which sensor is which.
        called = {r[0].rstrip(": "): r[1] for r in top[:above] if len(r) > 1 and r[1]}
        self.header = [called.get(h, h) if h else h for h in self.header]
        self._find_times(cols)
        cells = [v for c in cols for v in c[:200]]
        self._comma = any(map(_COMMA.fullmatch, cells)) and not any(map(_POINT.fullmatch, cells))
        rest = [c for c in range(width) if c not in self._at and any(cols[c])]
        self._find_sensors(rest, cols)
        return self

    @staticmethod
    def _times_in(row: Sequence[str]) -> List[int]:
        return [i for i, c in enumerate(row) if _dates(c)] if sum(map(bool, row)) > 1 else []

    def _find_times(self, cols: List[List[str]]) -> None:
        def share(col: List[str], test: Callable[[str], Any]) -> float:
            said = [v for v in col if v]
            return sum(1 for v in said if test(v)) / len(said) if said else 0.0

        def moment(v: str) -> bool:
            return _dates(v) and not (_EPOCH.fullmatch(v) and "." in v)

        dated = [i for i, c in enumerate(cols) if share(c, moment) >= _MOST]
        if not dated:
            raise NotUnderstood("no column of dates and times was found")
        # Of several (sent, received) the first is the reading's own; the bounds of the query that
        # some systems repeat in each row are the same all the way down.
        differ = {i: len(set(cols[i])) for i in dated}
        at = next(i for i in dated if 2 * differ[i] > max(differ.values()))
        only_dates = all(not _CLOCK.search(v) and not _EPOCH.fullmatch(v) for v in cols[at] if v)
        clocks = [i for i, c in enumerate(cols) if share(c, _CLOCK.fullmatch) >= _MOST]
        self._at = (at, clocks[0]) if only_dates and clocks else (at,)
        said = [v for v in self._said_times(cols) if v]
        if not self.order:
            self.order, self.settled = order_of_dates(said)

    def _said_times(self, cols: List[List[str]]) -> List[str]:
        return [" ".join(t).strip() for t in zip(*(cols[i] for i in self._at))]

    def _find_sensors(self, rest: List[int], cols: List[List[str]]) -> None:
        def known(texts: Iterable[str]) -> int:
            return sum(1 for t in texts if t and self.names.find(t)[0] is not None)

        def numeric(col: List[str]) -> float:
            said = [v for v in col if v.lower() not in NOTHING]
            return sum(1 for v in said if number(v, self._comma)) / len(said) if said else 0.0

        self._status = next((c for c in rest if plain(self.header[c]) in _STATUS_NAMES), -1)
        for c in rest:  # "Trend Flags" and "Status" side by side: the one that says something
            if plain(self.header[c]) in _STATUS_NAMES and any(map(_NOT_GOOD.search, cols[c])):
                self._status = c
        by_name = [(known(set(cols[c])), c) for c in rest]
        in_rows = max(by_name, default=(0, -1))
        in_header = known(self.header[c] for c in rest)
        if in_rows[0] and in_rows[0] >= in_header:
            self.shape, self._who = LONG, in_rows[1]
            left = [c for c in rest if c != self._who]
            named = [c for c in left if plain(self.header[c]) in _VALUE_NAMES]
            numbers = [c for c in left if numeric(cols[c]) >= _MOST]
            pick = named or numbers
            if len(pick) != 1 and not named:
                raise NotUnderstood(
                    "each row names a sensor, and which column holds the reading is not clear: "
                    + (", ".join(f"'{self.header[c]}'" for c in numbers) or "none is numeric")
                    + ". Name that column 'value'"
                )
            self._value = pick[0]
            self._unit = next((c for c in left if plain(self.header[c]) in _UNIT_NAMES), -1)
            return
        if in_header:
            self.shape = WIDE
            for c in rest:
                self._series(self.header[c])
            return
        numbers = [c for c in rest if numeric(cols[c]) >= _MOST]
        called = next((n for n in (self.path.stem, self.path.name) if known([n])), "")
        if called and len(numbers) == 1:
            self.shape, self._value = SINGLE, numbers[0]
            self._series(called, self.header[numbers[0]])
            return
        shown = ", ".join(f"'{self.header[c] or '(no name)'}'" for c in rest[:6])
        wrong = NotUnderstood(
            f"none of its columns ({shown}) and nothing in them is the name of a sensor in the "
            "model"
        )
        # In a row for each reading the names are the words that come again and again.
        words = [{v for v in cols[c] if v} for c in rest if c not in numbers]
        again = [w for w in words if 0 < len(w) <= len(cols[0]) / 3]
        if len(numbers) > 1 or not again:
            wrong.unplaced = tuple(self.header[c] for c in numbers if self.header[c])
        else:
            wrong.unplaced = tuple(sorted(max(again, key=len)))
        raise wrong

    # -------------------------------------------------------------- one sensor's column
    def _series(self, said: str, titled: str = "", unit: str = "") -> Series:
        s = self.series.get(said)
        if s is not None:
            return s
        s = self.series[said] = Series(said)
        s.sensor, s.why = self.names.find(said)
        if s.sensor is not None:
            m = _BRACKETS.search(titled or said)
            self._in_unit(s, unit or (m[1] if m else ""))
        return s

    def _in_unit(self, s: Series, written: str) -> None:
        """How this column's figures become the sensor's own unit."""
        from orchestrator.services.units import convert, normalise, quantity_kind

        s.unit = self.unit_of(s.sensor)
        if not written or not quantity_kind(written):
            return
        s.file_unit = normalise(written)
        if not s.unit or normalise(s.unit) == s.file_unit:
            return
        if not convert(1.0, s.file_unit, s.unit).ok:
            s.sensor, s.why = None, f"it is in {s.file_unit} and the sensor reads in {s.unit}"
            return
        s.convert = lambda v, f=s.file_unit, t=s.unit: float(convert(v, f, t).value or 0.0)

    # -------------------------------------------------------------- the readings
    def readings(self) -> Iterator[Tuple[Any, datetime, float]]:
        """(sensor, UTC, value in the sensor's unit) for everything that could be placed."""
        clock = Clock(self.zone, self.order)
        width = len(self.header)
        for i, row in enumerate(rows_of(self.path)):
            if i < self._skip or not any(row):
                continue
            row = [c.strip() for c in row] + [""] * (width - len(row))
            text = " ".join(row[c] for c in self._at).strip()
            if self.shape == LONG:
                s = self._series(
                    row[self._who],
                    self.header[self._value],
                    row[self._unit] if self._unit >= 0 else "",
                )
                cells = [(s, row[self._value])]
            elif self.shape == SINGLE:
                cells = [(next(iter(self.series.values())), row[self._value])]
            else:
                cells = [
                    (self.series[self.header[c]], row[c])
                    for c in range(width)
                    if c not in self._at and self.header[c] in self.series
                ]
            at = clock.utc(text, row[self._who] if self.shape == LONG else None)
            if at is None:
                self.undated += 1
                continue
            if self.shape != WIDE and self._status >= 0 and _NOT_GOOD.search(row[self._status]):
                self.not_good += 1
                continue
            for s, cell in cells:
                got = self._one(s, cell)
                if got is not None:
                    s.take(at, got)
                    if s.sensor is not None:
                        yield s.sensor, at, got

    def _one(self, s: Series, cell: str) -> Optional[float]:
        if cell.lower() in NOTHING:
            s.empty += 1
            return None
        got = number(cell, self._comma)
        if got is None:
            s.odd[cell[:40]] += 1
            return None
        value, unit = got
        if unit and not s.file_unit and s.sensor is not None:
            self._in_unit(s, unit)
        return s.convert(value) if s.convert else value


def files_in(given: Sequence[str]) -> List[Path]:
    """The exports named: files, or every export in a folder."""
    out: List[Path] = []
    for name in given:
        path = Path(name)
        if path.is_dir():
            out += sorted(p for p in path.iterdir() if p.suffix.lower() in SUFFIXES)
        elif path.is_file():
            out.append(path)
        else:
            raise NotUnderstood(f"there is no file or folder {name}")
    return out


IN_THE_EXPORT, IN_THE_MODEL, NEAREST = "name in the export", "name in the model", "nearest name"


def names_in(path: Path) -> Dict[str, str]:
    """A two-column list: what the export calls a sensor, and what the model calls it."""
    rows = [[c.strip() for c in r] for r in rows_of(path) if len(r) >= 2 and r[0].strip()]
    titled = rows and plain(rows[0][1]) in (IN_THE_MODEL, "model", "sensor", "sensor name", "name")
    return {r[0]: r[1] for r in rows[1 if titled else 0 :] if r[1]}


def list_to_fill_in(path: Path, unplaced: Iterable[str], names: Names) -> int:
    """Write the names that no sensor has, for someone who knows the building to complete."""
    lost = list(dict.fromkeys(n for n in unplaced if n))
    with path.open("w", newline="", encoding="utf-8-sig") as out:
        sheet = csv.writer(out)
        sheet.writerow([IN_THE_EXPORT, IN_THE_MODEL, NEAREST])
        sheet.writerows([n, "", names.nearest(n)] for n in lost)
    return len(lost)


def in_words(export: Export, wanted: Optional[Set[str]] = None) -> List[str]:
    """What was understood of one file, for the person who supplied it."""
    placed = [s for s in export.series.values() if s.sensor is not None]
    lost = [s for s in export.series.values() if s.sensor is None]
    read = sum(s.read for s in placed)
    lines = [f"{export.path.name}: {export.shape}; {len(placed)} sensors, {read:,} readings"]
    if placed and read:
        first = min(s.first for s in placed if s.first)
        last = max(s.last for s in placed if s.last)
        lines.append(f"  From {first:%d %B %Y %H:%M} to {last:%d %B %Y %H:%M} UTC")
    for s in [s for s in placed if s.convert][:5]:
        lines.append(f"  '{s.said}' is converted from {s.file_unit} to {s.unit}")
    more = sum(1 for s in placed if s.convert) - 5
    if more > 0:
        lines.append(f"  and {more} more are converted")
    empty, odd = sum(s.empty for s in placed), Counter()
    for s in placed:
        odd.update(s.odd)
    if empty:
        lines.append(f"  {empty:,} cells are empty or say there is no reading")
    if odd:
        said = ", ".join(f"'{t}' ({n:,})" for t, n in odd.most_common(4))
        lines.append(f"  {sum(odd.values()):,} cells are not numbers and are left out: {said}")
    if export.not_good:
        lines.append(
            f"  {export.not_good:,} rows are left out: '{export.header[export._status]}' says that "
            "the reading is not good"
        )
    same = sum(s.same for s in placed)
    if same:
        lines.append(
            f"  {same:,} readings have the time of the one before them; the last of each is kept"
        )
    if export.undated:
        lines.append(f"  {export.undated:,} rows have no time that can be read and are left out")
    if lost:
        lines.append(f"  {len(lost)} names could not be placed and are left out:")
        lines += [f"    '{s.said}': {s.why}" for s in lost[:12]]
        if len(lost) > 12:
            lines.append(f"    and {len(lost) - 12} more")
    return lines
