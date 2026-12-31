# -*- coding: utf-8 -*-
"""The meters of one use, and never the building's total in its place.

"Lift energy", asked of the building, came back as the electricity of its six floors under the
name that was asked for, and so did "lighting energy" and "server room electricity". "Solar power"
was what the building USES. The quantity map reads "energy" in all of them, and the one word that
says whose energy is meant was dropped. One energy question in five names a machine or a use.

A quantity that names a use is read here from the meters of that use: those that hang on the
machine itself, and those whose own name says what they count. Where there are none the result
says so, and what is metered by itself. Nothing here names a building: whether a lift has a meter
is read from the active one.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import catalogue as cat
from . import metered


@dataclass(frozen=True)
class Use:
    """One use of a metered supply: what it is called, and how a model names what belongs to it."""

    said: str
    in_a_model: "re.Pattern[str]"
    kinds: Tuple[str, ...]
    makes: bool = False


def _word(pattern: str) -> "re.Pattern[str]":
    return re.compile(rf"(?<![\w-])(?:{pattern})(?![\w-])", re.IGNORECASE)


#: (what it is called, how a question names it, how a model does)
_USES = (
    ("the lifts", r"lifts?|elevators?|escalators?", r"\b(?:lift|elevator|escalator)"),
    (
        "car charging",
        r"evs?|e-?cars?|electric\s+(?:cars?|vehicles?)|(?:car|vehicle)\s+charg\w+|"
        r"charg(?:ers?|ing)(?:\s+(?:points?|stations?|bays?))?",
        r"\bev\b|\bcharg(?:er|ing)",
    ),
    (
        "the solar panels",
        r"solar(?:\s+(?:panels?|arrays?|roof))?|pv(?:\s+arrays?)?|photovoltaics?",
        r"\bpv\b|solar|photovolt",
    ),
    (
        "the ventilation",
        r"ahus?|air[\s-]+handl(?:ers?|ing(?:\s+units?)?)|fans?|ventilation|hvac|"
        r"air[\s-]*con(?:ditioning|ditioners?)?|a/c",
        r"\bahu|air[\s-]+handl|\bfan\b|ventilat|\bhvac\b|air[\s-]+con",
    ),
    ("the cooling", r"chillers?|cooling(?:\s+(?:plant|system))?", r"\bchill|\bcooling"),
    (
        "the heating",
        r"boilers?|heating(?:\s+(?:plant|system))?|heat\s+pumps?|radiators?|hot\s+water",
        r"\bboiler|\bheat(?:ing|\s*pump|er)|hot water",
    ),
    ("the pumps", r"pumps?", r"\bpump"),
    ("the lighting", r"lighting|lights?|lamps?|luminaires?", r"\blight(?:s|ing)?\b|\blamp|\bluminaire"),
    (
        "the computers and servers",
        r"servers?(?:\s+rooms?)?|data\s+cent(?:re|er)s?|computers?|computing|"
        r"it(?=\s+(?:equipment|load|power|energy|electricity))|ict",
        r"\bserver|data cent|\bcomput|\bict\b",
    ),
    (
        "sockets and appliances",
        r"sockets?|plug[\s-]*loads?|plugs?|appliances?|small\s+power",
        r"\bsocket|\bplug|small power|\bappliance",
    ),
    ("the kitchens", r"kitchens?|kitchenettes?|catering|caf[eé]s?|canteens?", r"\bkitchen|\bcater|\bcaf[eé]|\bcanteen"),
    ("the toilets and showers", r"toilets?|taps?|showers?|washrooms?", r"\btoilet|\btap\b|\bshower|\bwashroom"),
    ("watering plants", r"irrigation|sprinklers?|gardens?", r"\birrigat|\bsprinkler|\bgarden"),
)  # fmt: skip
_ASKED = tuple((said, _word(q), re.compile(m, re.IGNORECASE)) for said, q, m in _USES)
_MAKES = frozenset({"the solar panels"})

#: What is metered: "fan speed" and "boiler temperature" are readings of the machine itself.
_ENERGY_RE = re.compile(
    r"\b(?:electric(?:ity|al)?|energy|power|kwh?|mwh|watts?|consum\w+|generat\w+|yield|"
    r"produc(?:es?|ed|ing|tion)|demand)\b",
    re.IGNORECASE,
)
_VOLUME_RE = re.compile(r"\b(?:water|gas)\b", re.IGNORECASE)
_ANOTHER_READING_RE = re.compile(
    r"\b(?:factor|state|status|speed|set\s?points?|temperatures?|pressures?|levels?|hours|run\s?time|"
    r"frequency|voltage|current|flow|outages?|failures?|cuts?|quality|leaks?)\b",
    re.IGNORECASE,
)
_ELECTRIC, _WET = ("energy", "power"), ("volume", "volumetric_flow")
_BESIDE_A_USE_RE = re.compile(
    r"\b(?:the|all|both|our|every|each|of|in|this|building'?s?|systems?|units?|plant|equipment)\b",
    re.IGNORECASE,
)
#: More of a kind than are read one by one.
_MOST = 12


def named(quantity: str) -> Optional[Use]:
    """The use a quantity names ("lift energy", "solar generation"), or None."""
    text = str(quantity or "").replace("_", " ")
    if _ANOTHER_READING_RE.search(text):
        return None
    for said, asked, in_a_model in _ASKED:
        if not asked.search(text):
            continue
        rest = asked.sub(" ", text)
        if _ENERGY_RE.search(rest):
            return Use(said, in_a_model, _ELECTRIC, said in _MAKES)
        if _VOLUME_RE.search(text):  # the water of "hot water" too
            hot = said == "the heating" and "hot water" in " ".join(text.lower().split())
            return Use("the hot water" if hot else said, in_a_model, _WET)
    return None


def _all_of_a_use(place: str) -> bool:
    """Whether a place's name is only the name of a use ("the lifts", "all solar panels")."""
    for _said, asked, _model in _ASKED:
        if asked.search(place):
            return not _BESIDE_A_USE_RE.sub(" ", asked.sub(" ", place)).strip(" ,.-_'")
    return False


def asked_in(question: str) -> str:
    """The metered use a whole question is about ("lifts electricity"), or ""."""
    for _said, asked, _model in _ASKED:
        word = asked.search(question or "")
        if word:
            said = word.group(0).lower()
            if said.endswith("water"):
                return said
            wet = _VOLUME_RE.search(question)
            return f"{said} {wet.group(0).lower() if wet else 'electricity'}"
    return ""


@dataclass(frozen=True)
class Meter:
    """One sensor that counts what a use takes, the place it hangs on, and its unit."""

    place: cat.Place
    point: cat.Point
    unit: str

    @property
    def said(self) -> str:
        """The machine's own name, or the meter's where it hangs on a floor or the building."""
        its_own = self.place.kind not in ("floor", "building")
        return self.place.said if its_own else (self.point.label or self.point.local)


def _names(place: cat.Place) -> str:
    return cat.class_words(f"{place.said} {place.local} {' '.join(place.types)}")


def meters_of(tools: Any, book: cat.Catalogue, use: Use, amounts_first: bool) -> List[Meter]:
    """The sensors that count what a use takes, one of each machine, in the order of their names."""
    found: Dict[str, Meter] = {}
    seen = set()
    for held in (book.at, book.attached):
        for iri, points in held.items():
            place = book.places.get(iri)
            if place is None:
                continue
            a_part = place.kind not in ("floor", "building")
            for p in points:
                unit = tools._unit(p, ())
                kind = metered.kind_of(unit)
                if p.iri in seen or kind not in use.kinds:
                    continue
                if use.kinds == _WET and "air" in cat.class_words(" ".join(p.classes)).split():
                    continue
                its_name = use.in_a_model.search(cat.class_words(p.text))
                if not its_name and not (a_part and use.in_a_model.search(_names(place))):
                    continue
                seen.add(p.iri)
                key = iri if a_part else p.iri
                better = (kind in metered.AMOUNTS) == amounts_first
                if key not in found or better:
                    found[key] = Meter(place, p, unit)
    return sorted(found.values(), key=lambda m: (m.place.floor is None, m.place.floor or 0, m.said))


def _metered_alone(tools: Any, book: cat.Catalogue, kinds: Sequence[str]) -> List[str]:
    """The uses of a building that do have a meter of their own."""
    out = []
    for said, _asked, in_a_model in _ASKED:
        if meters_of(tools, book, Use(said, in_a_model, tuple(kinds)), True):
            out.append(said)
    return out


def _none(tools: Any, book: cat.Catalogue, use: Use, quantity: str, on: str) -> Dict[str, Any]:
    """What is said of a use nobody meters by itself."""
    from .toolbox import NOTHING_MATCHED

    supply = "electricity" if use.kinds == _ELECTRIC else "water or gas"
    alone = _metered_alone(tools, book, use.kinds)
    return {
        "status": NOTHING_MATCHED,
        "quantity": quantity,
        "note": f"nothing{on} meters {use.said} separately, so that "
        f"figure is not known. The {supply} of the building and its floors is of everything together: "
        f"it may be given as that, and never as the figure of {use.said}",
        **({"metered_by_themselves": alone} if alone else {}),
    }


async def _figures(
    tools: Any, meters: Sequence[Meter], window: Optional[Tuple[Any, Any]]
) -> Tuple[List[Dict[str, Any]], List[Tuple[float, str, float]]]:
    """Each meter's own line, and the figures that may be added up: unit, and share covered."""
    points = [m.point for m in meters]
    lines, sums = [], []
    if window is None:
        now = tools._now()
        found, _failed = await tools._reader.newest(points, now - timedelta(hours=26), now)
        for m in meters:
            read = found.get(m.point.uuid)
            line = {"name": m.said, "sensor": m.point.label or m.point.local}
            if read is None or not read.possible:
                lines.append({**line, "note": "no reading in the last day"})
                continue
            value = round(float(read.value), 2)
            lines.append({**line, "value": value, "unit": m.unit, "time": tools._to_local(read.at)})
            sums.append((float(read.value), m.unit, 1.0))
        return lines, sums
    found, _failed = await tools._reader.stats(points, *window, above=None)
    for m in meters:
        stat = found.get(m.point.uuid)
        line = {"name": m.said, "sensor": m.point.label or m.point.local}
        if stat is None:
            lines.append({**line, "note": "no reading in this period"})
            continue
        used = await tools._used(m.point, stat, m.unit, window)
        if used is None:
            lines.append({**line, "average": round(stat.mean, 2), "unit": m.unit})
            continue
        amount = round(used.amount, 2)
        lines.append({**line, "total": amount, "unit": used.unit, "highest": round(stat.high, 2),
                      "highest_unit": m.unit})  # fmt: skip
        if used.covered < 0.95:
            lines[-1][
                "covers"
            ] = f"{100 * used.covered:.0f}% of the period; the rest has no reading"
        sums.append((used.amount, used.unit, used.covered))
    return lines, sums


#: "How much of our electricity is from the solar panels?" was told that no such reading is kept,
#: with a meter on each of the two arrays and the building's own (30 December 2026).
_SHARE_RE = re.compile(
    r"\b(?:how\s+much\s+of|(?:what|which)\s+(?:share|proportion|part|percent(?:age)?|fraction|%)(?:\s+of)?|"
    r"(?:share|proportion|percentage|fraction)\s+of)\b[^.?!]{0,40}\b(?:electric\w*|energy|power|use|"
    r"consumption|usage)\b",
    re.IGNORECASE,
)
_SHARE_DAYS = 14


def share_asked(question: str) -> str:
    """The use whose share of the building's electricity a question asks for, as a quantity."""
    text = question or ""
    if not _SHARE_RE.search(text):
        return ""
    for said, asked, _model in _ASKED:
        if asked.search(text) and not re.search(r"\b(?:water|gas)\b", text, re.IGNORECASE):
            return "solar generation" if said in _MAKES else asked_in(text)
    return ""


def lookups(question: str, now: datetime) -> List[Tuple[str, Dict[str, Any]]]:
    """The meters of the use and those of the building over the last two whole weeks."""
    of = share_asked(question)
    if not of:
        return []
    span = {
        "start": f"{now - timedelta(days=_SHARE_DAYS):%Y-%m-%d}",
        "end": f"{now - timedelta(days=1):%Y-%m-%d}",
    }
    return [("read_period", {"place": "the building", "quantity": of, **span})]


async def _share(
    tools: Any, given: Dict[str, Any], sums: Sequence[Tuple[float, str, float]]
) -> Dict[str, Any]:
    """What part of the building's electricity the use is, for a question that asks for it."""
    asked = f"{getattr(tools, 'question', '') or ''} {getattr(tools, 'in_full', '') or ''}"
    if not share_asked(asked) or len({u for _, u, _ in sums}) != 1:
        return {}
    whole = await tools.read_period(
        place="the building", quantity="electricity", start=given["start"], end=given["end"]
    )
    total, unit = whole.get("total"), whole.get("total_unit") or whole.get("unit")
    if whole.get("status") != "ok" or not total or unit != sums[0][1]:
        return {}
    covered = statistics.fmean(c for _, _, c in sums)
    theirs = re.match(r"(\d+)%", str(whole.get("total_covers") or ""))
    if abs(covered - (int(theirs.group(1)) / 100 if theirs else 1.0)) > 0.05:
        return {"the_buildings_electricity": {"total": total, "unit": unit},
                "share_not_given": "the two were not read over the same part of the period"}  # fmt: skip
    share = 100.0 * sum(v for v, _, _ in sums) / float(total)
    return {
        "the_buildings_electricity": {"total": total, "unit": unit},
        "as_a_share_of_it": f"{share:.1f}%" if share >= 0.1 else f"{share:.2f}%",
        "read_first": "give the share, the two amounts it is made of, and the period",
    }


async def read(tools: Any, name: str, given: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The result of a reading that names a use, or None when the ordinary lookup is right.

    Asked of one machine or of one room it is None: their own sensors are read as they were.
    """
    from .toolbox import OK

    quantity = str(given.get("quantity") or "")
    place = str(given.get("place") or "")
    use = named(quantity)
    book = await tools._map()
    match = book.resolve(place) if place else None
    main = match.main if match is not None else None
    if use is None:
        # "The solar panels" are no one place, and "power" is what is asked of them. "Lift 9" is
        # one, and where nothing is called that the other lifts are not its answer.
        use = named(f"{place} {quantity}") if main is None and _all_of_a_use(place) else None
        if use is None or (match is not None and match.candidates):
            return None
    elif main is not None and main.kind not in ("floor", "building"):
        return None
    floor = main.floor if main is not None and main.kind == "floor" else None
    window = None
    if name != "read_now" and given.get("start") and given.get("end"):
        window = tools._window(given["start"], given["end"])
        if isinstance(window, dict):
            return window
    meters = meters_of(tools, book, use, amounts_first=window is not None)
    here = [m for m in meters if floor is None or m.place.floor == floor]
    if not here:
        on = f" on floor {floor}" if floor is not None and meters else ""
        gone = _none(tools, book, use, quantity, on)
        if on:
            gone["there_are_some_elsewhere"] = [m.said for m in meters[:_MOST]]
        return gone
    machines = [m for m in here if m.place.kind not in ("floor", "building")]
    if name not in ("read_now", "read_period"):
        if len(here) == 1 and machines and "place" in given:
            what = "power" if metered.kind_of(here[0].unit) == "power" else "energy"
            asked = {**given, "place": here[0].place.local, "quantity": what}
            return await getattr(tools, name)(**asked)
        return {
            "status": "nothing_matched",
            "quantity": quantity,
            "note": f"{use.said} have meters of their own, and this lookup reads one place. Read "
            "them with read_now or read_period, with this same quantity and 'the building' as "
            "the place: that gives each of them and their sum",
            "measured_at": [m.said for m in here[:_MOST]],
        }
    points = [m.point for m in here]
    age = max(0.0, (tools._now() - window[0]).total_seconds() / 60.0) if window else 0.0
    gives = (window[1] - window[0]).total_seconds() + 1 if window else 0.0
    refused = await tools._refused_by_policy(points, age, gives)
    coarser = tools._coarser(window, refused)
    if coarser:
        window = coarser
        age = max(0.0, (tools._now() - window[0]).total_seconds() / 60.0)
        gives = (window[1] - window[0]).total_seconds() + 1
        refused = await tools._refused_by_policy(points, age, gives)
    if refused:
        return refused
    lines, sums = await _figures(tools, here[:_MOST], window)
    units = {u for _, u, _ in sums}
    out: Dict[str, Any] = {
        "status": OK if sums else "no_rows_in_window",
        "quantity": quantity,
        "of": f"{use.said}, from {'their own meters' if len(here) > 1 else 'its own meter'}",
        "each": lines,
    }
    if window is not None:
        out["from"] = tools._to_local(window[0])
        out["to"] = tools._to_local(window[1] + timedelta(seconds=1))
    if len(units) == 1 and window is not None and not use.makes:
        # "What's the carbon cost of running the lifts?" was told that no factor is held.
        all_of_it = metered.Used(
            sum(v for v, _, _ in sums), min(units), "", statistics.fmean(c for _, _, c in sums)
        )
        asked = f"{getattr(tools, 'question', '')} {getattr(tools, 'in_full', '')}"
        out.update(
            await metered.priced(
                all_of_it, asked, window, tools.tz, getattr(tools, "_sparql", None), False
            )
        )
    if len(units) == 1 and len(sums) > 1:
        out["together"] = round(sum(v for v, _, _ in sums), 2)
        out["unit"] = units.pop()
    if len(here) > _MOST:
        out["not_shown"] = len(here) - _MOST
    elif window is not None and use.kinds == _ELECTRIC and floor is None and sums:
        out.update(await _share(tools, given, sums))
    on_floors = {m.place.floor for m in here if m.place.kind == "floor"}
    if on_floors and len(on_floors) < len(book.floors()):
        out["only_on"] = "these floors only: " + ", ".join(
            str(f) for f in sorted(on_floors, key=str)
        )
    out["what_it_is"] = (
        "what they generate, and not what the building uses"
        if use.makes
        else "their own use, and not the building's"
    )
    out["_series"] = sorted({m.point.store for m in here})
    return out


async def beside_a_machine(
    tools: Any, name: str, given: Dict[str, Any], result: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """The meter of a machine that hangs on its floor, when the machine itself has none.

    The power of the air handler of floor 5 is a sensor on floor 5: "it has no sensor for power".
    """
    if name not in ("read_now", "read_period") or result.get("status") != "nothing_matched":
        return None
    book = await tools._map()
    match = book.resolve(str(given.get("place") or ""))
    main = match.main
    if main is None or main.kind != "equipment" or main.floor is None:
        return None
    use = named(f"{_names(main)} {given.get('quantity') or ''}")
    if use is None:
        return None
    on_its_floor = [
        m
        for m in meters_of(tools, book, use, name == "read_period")
        if m.place.kind == "floor" and m.place.floor == main.floor
    ]
    if len(on_its_floor) != 1:
        return None
    # The meter's own word for the machine, looked for in what each thing IS: a floor has one air
    # handler, several fans, and a damper that is named after the air handler.
    word = use.in_a_model.search(cat.class_words(on_its_floor[0].point.text))
    alike = [
        p.iri
        for p in book.places.values()
        if word is not None
        and p.kind == "equipment"
        and p.floor == main.floor
        and word.group(0).lower() in cat.class_words(" ".join(p.types)).lower().split()
    ]
    if alike != [main.iri]:
        return None
    asked = {**given, "place": f"floor {main.floor}", "quantity": f"{use.said} power"}
    found = await read(tools, name, asked)
    if found and found.get("status") == "ok":
        found["note"] = (
            f"read at the meter for {use.said} on floor {main.floor}, where {main.said} is"
        )
    return found
