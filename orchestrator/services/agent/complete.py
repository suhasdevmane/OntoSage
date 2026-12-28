"""Whether an answer that lists records names every record its lookup matched.

"Which coordination functions are degraded?" was looked up rightly, four records came back, and
the answer named three as if they were all. Nothing in the text is wrong, so no check of its
figures can see it. The records matched are known here, so the one left out can be named.

Only the plain case is judged: a filtered lookup whose whole result the model was shown, few
enough to list, of which the answer names most. An answer that names one of forty has chosen, and
an answer that says "for example" has said that it did.
"""

import calendar
import json
import re
import unicodedata
from typing import Any, Dict, Iterator, List, Sequence, Set, Tuple

from . import one_sentence
from .judgement import plain

#: More than this many and an answer may rightly give a selection.
_MOST_LISTED = 12

_ASKS_FOR_THEM_RE = re.compile(
    r"\b(?:which|list|name|what|any|all(?!\s+right)|show|give|tell|are\s+there)\b", re.IGNORECASE
)
#: One of them is wanted, or a number of them.
_ASKS_FOR_SOME_RE = re.compile(
    r"\b(?:first|last|latest|newest|oldest|next|most|least|best|worst|highest|lowest|largest|"
    r"smallest|longest|shortest|earliest|nearest|closest|top|main|example|how\s+many|how\s+much|"
    r"\w+est\s+one|one\s+of)\b",
    re.IGNORECASE,
)
_SAYS_SOME_RE = re.compile(
    r"\b(?:for\s+example|e\.g\.|such\s+as|including|includes?|among(?:st)?|some\s+of|"
    r"not\s+(?:all|listed)|the\s+(?:other|rest|remaining)|others?)\b",
    re.IGNORECASE,
)
#: Where a result counts something for each room.
_PER_ROOM = ("how_many_in_each_room", "unfinished_by_room")
_HYPHENS_RE = re.compile("[\u2010-\u2015\u2212]")
_WORD_RE = re.compile(r"[a-z0-9]{3,}")


def _plain(text: Any) -> str:
    """Text with one kind of hyphen and one kind of space, in lower case."""
    return re.sub(r"\s+", " ", _HYPHENS_RE.sub("-", str(text or ""))).lower()


def _named(row: Dict[str, Any], said: str, lines: Sequence[str]) -> bool:
    """Whether the answer names a row, by its id, its name, or most of the words of its name."""
    own_id, name = _plain(row.get("id")), _plain(row.get("name"))
    if own_id and own_id in said:
        return True
    if not name:
        return False
    if name in said:
        return True
    # "Fire exit, floor 3" is not named by a line about the one on floor 2.
    words, numbers = set(_WORD_RE.findall(name)), set(re.findall(r"\d+", name))
    return bool(words) and any(
        len(words & set(_WORD_RE.findall(line))) >= 0.6 * len(words)
        and numbers <= set(re.findall(r"\d+", line))
        for line in lines
    )


#: An answer that says its total is not of the whole period.
_SAYS_PART_RE = re.compile(
    r"\b(?:cover\w*|missing|incomplete|partial(?:ly)?|gaps?|not\s+all|so\s+far|up\s+to\s+now|"
    r"only\s+(?:part|\d+)|no\s+readings?|days?\s+with\s+readings?|recorded\s+part)\b|"
    r"\d\s*%\s+of\s+(?:(?:the|this|that)\s+)?(?:\w+\s+)?(?:period|days?|weeks?|months?|hours|time|readings|"
    r"january|february|march|april|may|june|july|august|september|october|november|december)\b",
    re.IGNORECASE,
)


def _totals_in_part(value: Any) -> Iterator[Tuple[float, str]]:
    """Each total a result holds that covers only a part of its period, and how much."""
    if isinstance(value, dict):
        covers, total = value.get("total_covers"), value.get("total")
        if covers and isinstance(total, (int, float)):
            yield float(total), str(covers)
            # The bill of 29 % of November was given as what November cost.
            for worked_out, key in (("cost", "amount"), ("emissions", "kg_co2e")):
                of_it = value.get(worked_out)
                if isinstance(of_it, dict) and isinstance(of_it.get(key), (int, float)):
                    yield float(of_it[key]), str(covers)
            # So were the 2,746 kWh used at night in half of a week (BUG-2374).
            for when in ("used_while_closed", "used_while_open"):
                of_it = value.get(when)
                if isinstance(of_it, dict) and isinstance(of_it.get("amount"), (int, float)):
                    yield float(of_it["amount"]), str(covers)
        value = [v for k, v in value.items() if not str(k).startswith("_")]
    if isinstance(value, list):
        for held in value:
            yield from _totals_in_part(held)


def part_given_as_whole(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """A total of a part of a period that the answer gives as the period's, in words, or "".

    "In November the building used 45,288 kWh": the meter had readings for 29 % of November.
    """
    if _SAYS_PART_RE.search(answer or ""):
        return ""
    said = {
        round(float(n), 1)
        for n in re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d)[,\s](?=\d{3})", "", answer or ""))
    }
    for step in steps:
        for total, covers in _totals_in_part(step.get("result")):
            if {round(total, 1), float(round(total))} & said:
                return (
                    f"it gives {plain(total)} as the total of the period, and the readings cover "
                    f"{covers.split(';')[0]}. Say that it is the total of that part, and give the "
                    "daily figure of the days with readings if there is one"
                )
    return ""


_ASKS_WHICH_ROOMS_RE = re.compile(
    r"\b(?:which|what|list|name)\b(?:\s+[\w-]+){0,3}?\s+(?:rooms|spaces|places|labs|offices)\b",
    re.IGNORECASE,
)
#: More rooms than this and the answer may say how many more there are.
_ROOMS_NAMED = 40
#: "First" of a floor and "next" of a day ask for no single one of the rooms.
_WHERE_OR_WHEN_RE = re.compile(
    r"\b(?:first|last|next|top|main)\s+(?:floor|level|storey|building|few|night|week\w*|month|term|"
    r"quarter|year|hour|mon\w*|tue\w*|wed\w*|thu\w*|fri\w*|sat\w*|sun\w*)\b",
    re.IGNORECASE,
)
_ASKS_WHAT_IS_FREE_RE = re.compile(
    r"\b(?:free|available|vacant|unbooked|(?:not|nothing|no\w*\s+has)\s+(?:been\s+)?booked)\b",
    re.IGNORECASE,
)
#: Something besides being free is asked of the rooms.
_AND_MORE_RE = re.compile(
    r"\b(?:with|and|but|seats?|people|persons?|quiet\w*|warm\w*|cool\w*|bright\w*|big\w*|large\w*|"
    r"small\w*|for\s+(?:a|an|\d+|\w+teen|ten|twenty|thirty)\b)",
    re.IGNORECASE,
)


def asks_only_what_is_free(question: str) -> bool:
    """Whether a question asks which rooms are free and asks nothing more of them."""
    asked = question or ""
    return bool(
        _ASKS_WHICH_ROOMS_RE.search(asked) and _ASKS_WHAT_IS_FREE_RE.search(asked)
    ) and not _AND_MORE_RE.search(asked)


def _held_under(value: Any, key: str) -> Iterator[Dict[str, Any]]:
    """Every object a result holds under a name, however deep."""
    if isinstance(value, dict):
        if isinstance(value.get(key), dict):
            yield value[key]
        value = list(value.values())
    if isinstance(value, list):
        for held in value:
            yield from _held_under(held, key)


def rooms_left_out(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The rooms an answer to "which rooms" leaves out, as text to put after it, or "".

    "Which rooms have both sensors?" was answered "233 rooms", and "which rooms have open
    high-priority jobs?" with five of thirty-four. Asked to write the thirty-four, the model wrote
    one of them twenty-nine times: a list that is known is written here.
    """
    if not _ASKS_WHICH_ROOMS_RE.search(question or "") or _ASKS_FOR_SOME_RE.search(
        _WHERE_OR_WHEN_RE.sub(" ", question)
    ):
        return ""
    said = _plain(answer)
    results = [s.get("result") for s in steps if s.get("status") in ("ok", "no_rows_in_window")]
    by_floor = [f for r in results for f in _held_under(r, "rooms_by_floor")]
    if len(by_floor) == 1:
        lines = {f: str(of) for f, of in by_floor[0].items() if not str(of).startswith("0 of")}
        if sum(_floor_is_said(f, of, said) for f, of in lines.items()) * 2 < len(lines):
            return "By floor:\n\n" + "\n".join(
                f"- {f[:1].upper()}{f[1:]}: {of}" for f, of in lines.items()
            )
    meet = _rooms_that_meet_it(question, results)
    if meet:
        if all(_room_is_said(r, said) for r in meet):
            return ""
        return f"All {len(meet)}: {'; '.join(meet)}."
    each = [n for r in results for k in _PER_ROOM for n in _held_under(r, k)]
    rooms = max(each, key=len) if each else {}
    if not 1 < len(rooms) <= _ROOMS_NAMED:
        return ""
    if all(_room_is_said(r, said) for r in rooms if r != "(not recorded)"):
        return ""
    in_order = sorted(rooms.items(), key=lambda kv: (-int(kv[1]), str(kv[0])))
    names = "; ".join(f"{room} ({n})" if int(n) > 1 else str(room) for room, n in in_order)
    if int(in_order[0][1]) == 1:
        return f"All {len(rooms)} rooms: {names}."
    return f"All {len(rooms)} rooms, with the number in each where it is more than one: {names}."


def _rooms_that_meet_it(question: str, results: Sequence[Any]) -> List[str]:
    """The rooms a lookup found to be what was asked for, when there are few enough to name.

    "Which rooms on the first floor are free this afternoon?" was answered with nine of the
    thirteen, as if they were all of them.
    """
    for result in reversed(results):
        if not isinstance(result, dict):
            continue
        rooms = result.get("all_that_meet_it")
        if not rooms and asks_only_what_is_free(question):
            rooms = (result.get("rooms_with_nothing_booked") or {}).get("rooms")
        if rooms:
            return [str(r) for r in rooms] if 1 < len(rooms) <= _ROOMS_NAMED else []
    return []


def still_to_be_said(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What a lookup said must go with its figure, when the answer gives the figure without it."""
    also = _of_results(steps, "_goes_with_too")
    more = [str(a["text"]) for a in also[-1:] if not re.search(a["unless"], _plain(answer))]
    return " ".join(x for x in (*more, _goes_with_it(answer, steps)) if x)


def _goes_with_it(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    said = _plain(answer)
    for step in reversed(steps):
        for of in _held_under(step.get("result"), "_goes_with"):
            figure = of.get("figure")
            given = set()
            if figure is not None:  # None: it goes with whatever is answered
                given = {plain(figure), f"{figure:,.0f}", f"{figure:.0f}", f"{figure:,.1f}"}
            bare = re.sub(r"(?<=\d)[,\s](?=\d{3})", "", said)
            is_given = figure is None or any(g.replace(",", "") in bare for g in given)
            if is_given and not re.search(of.get("unless") or r"(?!)", said):
                return str(of.get("text") or "")
    return ""


def _room_is_said(room: str, said: str) -> bool:
    return bool(re.search(rf"(?<![\d.]){re.escape(_number(room))}(?!\.?\d)", said))


def _floor_is_said(floor: str, rooms: str, said: str) -> bool:
    """Whether an answer speaks of a floor, or names the rooms that are meant on it."""
    number = re.search(r"\d+$", floor)
    if number and re.search(rf"(?<![\d.]){number.group(0)}(?!\.?\d)", said):
        return True
    named = re.search(r"rooms: (?!all but)(.+)$", rooms)
    return bool(named) and all(_room_is_said(r, said) for r in named.group(1).split(", "))


def _number(room: str) -> str:
    """The number of a room without the word before it, as a list of rooms writes it."""
    return re.sub(r"^\s*rooms?\s+", "", _plain(room))


def _of_results(steps: Sequence[Dict[str, Any]], key: str) -> List[Any]:
    """What the results hold under a name at their top, in the order they came."""
    results = (s.get("result") for s in steps)
    return [r[key] for r in results if isinstance(r, dict) and r.get(key)]


_BESIDE_OTHER_TIMES_RE = re.compile(
    r"\b(?:usual(?:ly)?|earlier|before|previous|same\s+(?:hours?|time|days?)|compared|than|other\s+"
    r"(?:days|weeks|\w+days)|last\s+(?:week|month|few)|typical(?:ly)?|average\s+of)\b",
    re.IGNORECASE,
)


def usual_left_out(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The comparison with earlier days that was made and not told, in words, or "".

    "Is that normal for December?" was answered "It is normal. There is no target or limit set,
    so the figure is within the expected range" (BUG-2152).
    """
    said = _of_results(steps, "is_it_usual")
    if not said or _BESIDE_OTHER_TIMES_RE.search(answer or ""):
        return ""
    return (
        f"it says whether the figure is normal and not beside what: {said[-1]}. Say that, with "
        "the figures, and leave out that no limit is set, which is no reason"
    )


#: The words of a meter that has counted, as against a load that is drawn.
_COUNTED_RE = re.compile(
    r"\b(?:interval|counted|meters?|metered|recorded\s+in|last\s+(?:hour|reading|\d+\s+minutes))\b",
    re.IGNORECASE,
)


def amount_given_as_a_load(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """An amount counted in one interval that is given as what is used now, in words, or "".

    "The building's electricity consumption is 32.76 kWh and the panels are producing 0 kW":
    an amount beside a load, and no share can be made of the two (BUG-2153).
    """
    if _COUNTED_RE.search(answer or ""):
        return ""
    for result in (s.get("result") for s in steps):
        load = result.get("power_now") if isinstance(result, dict) else None
        if not isinstance(load, dict):
            continue
        amount = re.escape(str(result.get("newest")))
        if re.search(rf"(?<![\d.]){amount}\s*{re.escape(str(result.get('unit')))}\b", answer or ""):
            return (
                f"{result.get('newest')} {result.get('unit')} is what the meter counted in its "
                f"last interval. What is drawn now is {load.get('newest')} {load.get('unit')}: "
                "give that, and use it for any share or comparison with another load"
            )
    return ""


#: "AHU-02", "Lift 2": a thing that is named by its code.
_A_CODE_RE = re.compile(r"\b[A-Z][A-Za-z]{1,7}[-_ ]?\d{1,3}\b")
#: The fields of a row that say what it is about or where.
_OF_WHAT_RE = re.compile(
    r"^(?:location(?:Text)?|about\w*|asset\w*|equipment\w*|place|where|what)$", re.I
)


def _rows_in(node: Any) -> Iterator[Dict[str, Any]]:
    if isinstance(node, list):
        for one in node:
            yield from _rows_in(one)
    elif isinstance(node, dict):
        if node.get("id"):
            yield node
        for one in node.values():
            yield from _rows_in(one)


def rooms_found_and_left_out(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to "no rooms are available" after a lookup that found some, or "".

    "Where can I sit with four friends to work on Monday?", asked in a closure: eleven rooms were
    found free on the first Monday after it, and the answer was the closure (BUG-2375).
    """
    if not _NO_ROOM_RE.search(answer or ""):
        return ""
    found = [
        (s.get("arguments") or {}, [str(r.get("room")) for r in result.get("rooms") or []])
        for s in steps
        for result in [s.get("result") or {}]
        if s.get("tool") == "find_rooms" and result.get("status") == "ok"
    ]
    text = _letters(answer)
    if not any(names for _a, names in found):
        return ""
    if any(_letters(name) in text for _a, names in found for name in names):
        return ""
    asked, names = next((a, n) for a, n in reversed(found) if n)
    day = str(asked.get("free_from") or "")[:10]
    return (
        f"it names no room, and find_rooms found {', '.join(names[:5])}"
        + (f" free on {day}" if day else "")
        + ". Name some of them, with the day they are for, and say what the closure means in one "
        "sentence"
    )


_NO_ROOM_RE = one_sentence.compiled(
    r"\b(?:no|not|n['\u2019]t|none|cannot)\b[^.!?\n]{0,60}\b(?:rooms?|spaces?|workspaces?|places?|available|"
    r"open)\b",
    re.IGNORECASE,
)


def _told_without_its_id(row: Dict[str, Any], answer: str) -> bool:
    """Whether an answer tells most of what a row is called: "after a chemical spill was contained"."""
    told = {w[:6] for w in re.findall(r"[a-z]{4,}", (answer or "").lower())}
    name = {w[:6] for w in re.findall(r"[a-z]{4,}", str(row.get("name") or "").lower())}
    return len(name & told) >= 3 and len(name & told) >= 0.6 * len(name)


def a_record_of_another(asked: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """A record given as that of the thing asked about, which names another, in words, or "".

    "Who did the last job on AHU-02?" was answered with the newest fan-belt job, which is of the
    exhaust fan of the car park (BUG-2222).
    """
    codes = {_letters(c): c for c in _A_CODE_RE.findall(asked or "")}
    if len(codes) != 1:
        return ""
    [(code, said)] = codes.items()
    known, others, told = {code}, {}, set()
    for row in _rows_in([s.get("result") for s in steps]):
        of = [str(v) for k, v in row.items() if _OF_WHAT_RE.match(str(k)) and isinstance(v, str)]
        if code in _letters(json.dumps(row, default=str, ensure_ascii=False)):
            known.update(_letters(v) for v in (*of, row.get("name"), row.get("label")) if v)
        elif of:
            others[str(row["id"])] = of[0]
            if _told_without_its_id(row, answer):
                told.add(str(row["id"]))
    text = _letters(answer)
    if code not in text:
        return ""
    for one, of in others.items():
        if _letters(of) in known or not (
            one in told or (len(_letters(one)) >= 4 and _letters(one) in text)
        ):
            continue
        if _letters(of) in text:
            continue  # it says what the record is of
        return (
            f"it gives {one} as a record of {said}, and that row is of '{of}'. If no row above is "
            f"of {said}, say that none is recorded for it; give this one only as that of '{of}'"
        )
    return ""


#: "What's the lift's history?", "what work was done on the boiler?"
_WORK_DONE_ON_IT_RE = one_sentence.compiled(
    r"\bhistor(?:y|ies)\b|\b(?:last|recent|past|previous)\s+(?:job|work|service|repair|maintenance)|"
    r"\b(?:work|jobs?|repairs?|maintenance|servicing)\b[^.?!]{0,30}\b(?:done|carried\s+out|been|had|on|for)\b|"
    r"\b(?:serviced|repaired|worked\s+on|fixed)\b",
    re.IGNORECASE,
)


#: Words of such a question that name a place or a kind of work, and no thing it is done on.
_NO_MACHINE_RE = re.compile(
    r"^(?:floors?|levels?|rooms?|buildings?|places?|spaces?|areas?|zones?|units?|systems?|main|north|south|"
    r"east|west|ground|first|second|third|fourth|fifth|sixth|work|works|done|service\w*|maint\w+|repair\w*|"
    r"annual|weekly|monthly|check\w*|test\w*|office|laborator\w+|this|that|with|from|last|been|have|what)$"
)


def work_on_other_things(asked: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """Jobs told as the history of the thing asked about, and done on others, in words, or "".

    A lift engineer was given four jobs as the lift's: on an exhaust fan, an air handling unit, a
    turnstile and a pump. Each row said so (BUG-2450). A thing with a code is seen by the check above.
    """
    if not _WORK_DONE_ON_IT_RE.search(asked or ""):
        return ""
    words = {
        w.rstrip("s")
        for w in re.findall(r"[a-z]{4,}", (asked or "").lower())
        if not _NO_MACHINE_RE.match(w)
    }
    rows: Dict[str, Tuple[str, str]] = {}
    for row in _rows_in([s.get("result") for s in steps]):
        of = [str(v) for k, v in row.items() if _OF_WHAT_RE.match(str(k)) and isinstance(v, str)]
        if row.get("id") and of:
            rows[str(row["id"])] = (of[0], str(row.get("register") or ""))
    #: The words of the question that some row is of: "lift", and not "history" or "service".
    its = {w for w in words for of, _r in rows.values() if re.search(rf"\b{w}", of.lower())}
    if not its:
        return ""
    said = _plain(answer)
    wrong = {}
    for one, (of, register) in rows.items():
        if any(re.search(rf"\b{w}", of.lower()) for w in its) or _letters(of) in _letters(said):
            continue
        if len(_letters(one)) >= 4 and re.search(
            rf"(?<![\w-]){re.escape(_plain(one))}(?![\w-])", said, re.IGNORECASE
        ):
            wrong[one] = (of, register)
    if not wrong:
        return ""
    thing = " or ".join(sorted(its))
    named = "; ".join(f"{one} is of '{of}'" for one, (of, _r) in list(wrong.items())[:6])
    register = next((r for _of, r in wrong.values() if r), "")
    where = (
        f" (query_records with register {register} gives them, by that place)" if register else ""
    )
    return (
        f"it gives work on other things as that of the {thing}: {named}. Leave those out, and name "
        f"only the records that are of the {thing}{where}"
    )


_ALL_WITHIN_RE = re.compile(
    r"\bwithin\s+(?:the\s+|its\s+|their\s+|all\s+)?(?:\w+\s+){0,3}(?:limits?|ranges?|standards?|levels|"
    r"guidelines?|targets?)\b|\bkeeping\s+up\b|\b(?:is|are)\s+(?:all\s+)?(?:fine|good|healthy|acceptable|"
    r"normal|ok(?:ay)?)\b",
    re.IGNORECASE,
)
_RAISED_RE = re.compile(
    r"\b(?:elevated|raised|too\s+high|excessive|unhealthy|poor|stuffy|(?:above|over|exceed\w*)\s+(?:the\s+|its\s+)?"
    r"(?:\w+\s+)?(?:limit|range|maximum))\b",
    re.IGNORECASE,
)
_NOT_SO_RE = re.compile(
    r"\b(?:not|never|no|none|nothing|without|isn['\u2019]?t|wasn['\u2019]?t)\b", re.I
)


def _letters(text: Any) -> str:
    """Letters and figures only: "PM₂.₅" and "pm25" are one quantity."""
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKC", str(text or "")).lower())


def _judged(steps: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    """Quantity -> which of its figures was found to lie above, below or inside its range."""
    out: Dict[str, Dict[str, str]] = {}

    def look(node: Any) -> None:
        if isinstance(node, list):
            for one in node:
                look(one)
        if not isinstance(node, dict):
            return
        held = node.get("recommended_range")
        if isinstance(held, dict) and node.get("quantity"):
            of = ("value_is", "average_is", "highest_is", "highest_room_is", "lowest_is")
            said = {k: str(held[k]).split()[0] for k in of if held.get(k)}
            for k, where in said.items():
                known = out.setdefault(str(node["quantity"]), {})
                known[k] = where if known.get(k, "inside") == "inside" else known[k]
        for one in node.values():
            look(one)

    for s in steps:
        look(s.get("result"))
    return out


def called_well_or_ill_wrongly(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """An answer whose word for the readings is not what their ranges say, in words, or "".

    "The air on floor 5 is within acceptable limits. PM2.5 averages 16.8 (recommended 15)", and
    "the CO2 has been elevated for four hours, all within the recommended range" (BUG-2217).
    """
    judged = _judged(steps)
    outside = [
        q
        for q, said in judged.items()
        if {said.get("value_is"), said.get("average_is")} & {"above", "below"}
    ]
    inside = [q for q, said in judged.items() if set(said.values()) == {"inside"}]
    first = re.split(r"(?<=[.!?])\s+(?=[A-Z*\d])", (answer or "").strip(), maxsplit=1)[0]
    if outside and _ALL_WITHIN_RE.search(first) and not _RAISED_RE.search(first):
        named = [q for q in judged if _letters(q) in _letters(first)]
        if not named or any(q in outside for q in named):
            return (
                f"it begins by saying that all is well, and {', '.join(outside)} is outside its "
                "recommended range. Say that first, with its figure and the range, then what is "
                "inside its own"
            )
    compared = any("usual" in str(s.get("tool")) for s in steps)
    if inside and not outside and not compared:
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", answer or ""):
            raised = re.search(
                r"\b(?:elevated|raised|too\s+high|excessive|unhealthy)\b", sentence, re.I
            )
            if raised and not _NOT_SO_RE.search(sentence):
                if any(_letters(q) in _letters(sentence) for q in inside):
                    return (
                        f"it calls a reading '{raised.group(0)}' that was inside its recommended "
                        "range every time it was read above. Say that it is and was inside its range"
                    )
    return ""


def current_though_old(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """Figures called up to date though the newest row is weeks old, in words, or "" (BUG-2149)."""
    held = _of_results(steps, "newest_row_of_this_register")
    if not held or int(held[-1].get("days_ago") or 0) <= 31:
        return ""
    day = str(held[-1].get("dated"))
    month = f"{calendar.month_name[int(day[5:7])]} {day[:4]}"
    said = _plain(answer)
    yes = re.match(r"\W*yes\b", said)
    if not yes and (day in said or day[:7] in said or month.lower() in said):
        return ""
    return (
        f"the newest row of that register is dated {day}, {held[-1].get('days_ago')} days before "
        "today. Say so first: the figures run to then, and nothing later is recorded"
    )


_ASKS_WHAT_IS_LATE_RE = re.compile(
    r"\b(?:lapsed|overdue|past\s+(?:their|its)\s+(?:due|test|review)|out\s+of\s+date|expired|missed|late)\b",
    re.IGNORECASE,
)


def late_left_out(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The overdue records an answer leaves out of a list it gives as whole, in words, or "".

    "Which fire safety checks have lapsed?" was given twelve of twenty-two as "the checks that
    are overdue" (BUG-2147).
    """
    if not _ASKS_WHAT_IS_LATE_RE.search(question or "") or _ASKS_FOR_SOME_RE.search(question or ""):
        return ""
    if not _ASKS_FOR_THEM_RE.search(question or "") or _SAYS_SOME_RE.search(answer or ""):
        return ""
    held = [h for s in steps for h in _held_under(s.get("result"), "past_their_due_date")]
    if len({h.get("matched") for h in held}) != 1:
        return ""
    of = held[-1]
    rows = [r for r in of.get("rows") or [] if isinstance(r, dict)]
    said = _plain(answer)
    lines = _HYPHENS_RE.sub("-", str(answer or "")).lower().splitlines()
    missing = [r for r in rows if not _named(r, said, lines)]
    named = len(rows) - len(missing)
    if named < 3 or not missing or re.search(rf"\b{of.get('matched')}\b", said):
        return ""
    names = "; ".join(f"{r.get('name')} ({r.get('id')})" for r in missing)
    return (
        f"{of.get('matched')} records are past their due date and it names {named} as if they were "
        f"all, without: {names}. Say how many there are, and name every one, those of one kind and "
        "date together on one line"
    )


#: What a register may say of a row that turns a yes into a no, and the words that tell it.
_TURNS_A_YES = (
    (
        r"outstanding|missing",
        r"outstanding|missing|awaited|still\s+to|not\s+(?:been\s+)?\w*held|"
        r"not\s+(?:been\s+)?(?:received|supplied|handed)|no\b",
    ),
    (
        r"defective|failed|degraded|out of service|unavailable",
        r"defect|fail|fault|degrad|broken|"
        r"out\s+of\s+(?:service|use|order)|not\s+(?:working|available|in\s+service)|unavailable|no\b",
    ),
    (
        r"expired|void|withdrawn|suspended|cancelled|inactive",
        r"expir|ended|lapsed|void|withdrawn|"
        r"revoked|suspend|cancel|inactive|no\s+longer|out\s+of\s+date|no\b",
    ),
    (r"overdue", r"overdue|late\b|past\b|lapsed|missed|expir|was\s+due|no\b"),
    (r"unevidenced|unverified|no evidence|unverifiable", r"evidence|verif|prove|proof|tested|no\b"),
    (r"unfilled|out of stock", r"unfilled|nobody|out\s+of\s+stock|none\b|no\b"),
)
_ASKS_YES_OR_NO_RE = re.compile(
    r"^\W*(?:(?:and|so|but|ok|okay|then)\W+)*(?:do|does|did|is|are|was|were|has|have|can|could|will)\b",
    re.IGNORECASE,
)


def _rows_with_a_state(value: Any) -> Iterator[Dict[str, Any]]:
    """Every row of a register in a result that says in what state it is."""
    if isinstance(value, dict):
        if value.get("id") and value.get("recordStatus"):
            yield value
        value = list(value.values())
    if isinstance(value, list):
        for held in value:
            yield from _rows_with_a_state(held)


def state_left_out(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The state of a record that turns the answer round and is not told, in words, or "".

    "Do we have the manuals for those?" was answered "Yes", with the two records of the manuals,
    each marked outstanding: neither had been handed over (BUG-2159).
    """
    said = str(answer or "")
    if not (
        _ASKS_YES_OR_NO_RE.search(question or "") or re.match(r"\W*yes\b", said, re.IGNORECASE)
    ):
        return ""
    unsaid: Dict[str, str] = {}
    for row in (r for s in steps for r in _rows_with_a_state(s.get("result"))):
        state = str(row["recordStatus"]).replace("_", " ").lower()
        if not re.search(
            rf"(?<![\w-]){re.escape(str(row['id']))}(?![\w-])", _HYPHENS_RE.sub("-", said)
        ):
            continue
        for states, words in _TURNS_A_YES:
            if re.fullmatch(states, state) and not re.search(
                rf"\b(?:{words})", said, re.IGNORECASE
            ):
                unsaid[str(row["id"])] = state
    if not unsaid:
        return ""
    names = "; ".join(f"{i} is marked {state}" for i, state in list(unsaid.items())[:6])
    return (
        f"it does not say in what state those records are: {names}. That changes the answer: say "
        "it first (a document that is outstanding has not been handed over, so it is not held)"
    )


#: The question asks which ones, and for no number of them and no one of them.
_ASKS_WHICH_RE = re.compile(
    r"^\W*(?:(?:and|so|but|ok(?:ay)?|then)\W+)?(?:which|list|name|show\s+me)\b", re.IGNORECASE
)
_A_COUNT_RE = re.compile(r"\b(?:[2-9]|\d{2,})\b")
_FEW_WORDS = 45


def only_how_many(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """That an answer to "which of them ...?" says how many and names none, or "".

    "Which of them are high priority?" was answered "12 work orders were raised with high
    priority", with every one of them in the log.
    """
    if not _ASKS_WHICH_RE.search(question or "") or _ASKS_FOR_SOME_RE.search(question or ""):
        return ""
    text = str(answer or "")
    if not _A_COUNT_RE.search(text) or len(text.split()) > _FEW_WORDS:
        return ""
    if re.search(r"^\s*(?:[-*\u2022]|\d+[.)])\s", text, re.MULTILINE):
        return ""
    rows = [
        r
        for s in steps
        if s.get("status") == "ok" and isinstance(s.get("result"), dict)
        for r in s["result"].get("rows") or []
        if isinstance(r, dict)
    ]
    said = _plain(text)
    of = re.search(r"\bwhich\s+(\w+)", question or "", re.IGNORECASE)
    # "Electrical and plumbing, 7 each" names the trades that "which trade is busiest?" asks for.
    if of and any(_plain(r[k]) in said for r in rows for k in (of.group(1).lower(),) if r.get(k)):
        return ""
    names = {
        _plain(r.get(k)) for r in rows for k in ("name", "id", "place", "room", "title") if r.get(k)
    }
    if not names or any(n and n in said for n in names):
        return ""
    return (
        "it says how many there are and names none, and the question asks which: look up the ones "
        "that fit, with the condition in the lookup, and name each with what tells it apart (the "
        "first ten when there are more, saying so)"
    )


#: "Zero bookings", "no work orders": that a log holds none of them, which only reading it shows.
_NONE_LOGGED_RE = re.compile(
    r"\b(?:no|zero|0|not\s+(?:a\s+single|any|one)|without\s+(?:a|any))\s+(?:[\w-]+\s+){0,2}?"
    r"(?P<what>bookings?|reservations?|work\s+orders?|alarms?|incidents?|breakdowns?|outages?|"
    r"arrivals?|call-?outs?)\b(?!\s+(?:system|panel|button|bell|cord|number))"
    r"|\b(?:not|never|n['\u2019]t)\s+(?:been\s+)?(?P<what2>booked|reserved)\b"
    r"|\b(?:no|not)\s+(?:[\w-]+\s+){0,4}?(?:registers?|records?|logs?|lists?)\s+(?:of|for)\s+"
    r"(?:[\w-]+\s+){0,2}?(?:bookings|reservations|work\s+orders|outages|arrivals)\b",
    re.IGNORECASE,
)
#: The lookups that show the nearest or the described, and never that there is none.
_SHOWS_THE_NEAREST = frozenset(("search_everything", "search_documents", "find_facility_or_topic"))


def none_without_reading(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to "there were no bookings" from a search that shows only what is nearest, or "".

    "Was it used on 23 December?" was told that the register shows zero bookings for that day.
    The room was booked from 07:50 to 16:50, and no lookup had read the bookings (BUG-2250).
    """
    none = _NONE_LOGGED_RE.search(answer or "")
    read = [s for s in steps if s.get("status") != "nothing_matched"]  # no such register
    if not none or not steps or any(s.get("tool") not in _SHOWS_THE_NEAREST for s in read):
        return ""
    return (
        f"it says '{' '.join(none.group(0).split())}', and no lookup above read them: a search "
        "shows the nearest entries and never that there is none. Read them with query_events for "
        "that place and period, or query_records for a register, and answer from what comes back"
    )


_A_VERDICT_RE = re.compile(
    r"\b(?:within|normal|usual|steady|stable|unchanged|no\s+change|fine|lower|higher|below|above|better|"
    r"worse|good|acceptable)\b",
    re.IGNORECASE,
)
_NO_READING_RE = re.compile(
    r"\b(?:no|not|none|nothing|never|without|can(?:not|['\u2019]t)|un(?:known|available)|missing|stopped|silent|"
    r"n['\u2019]t)\b",
    re.IGNORECASE,
)
_A_RISE_RE = re.compile(
    r"\b(?:sharp(?:ly)?|marked(?:ly)?|clear(?:ly)?|big|steep)\s+(?:\w+\s+)?(?:rise|rising|increase\w*|up|more|growth|"
    r"jump)\b|\b(?:rise|increase|jump|growth|up)\s+(?:in|of|on|from|compared)\b|\bcompared\s+(?:with|to)\s+"
    r"(?:none|zero|no\b|the\s+(?:previous|preceding|earlier))|\b(?:is|are)\s+(?:increasing|rising|growing)\b",
    re.IGNORECASE,
)


_WORK_RE = re.compile(
    r"\b(?:work[\s-]+orders?|repairs?|jobs?|outages?|faults?|maintenance)\b", re.IGNORECASE
)


def _sentences(text: str) -> List[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+", str(text or "")) if s.strip()]


def judged_without_a_reading(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to a verdict on something of which no lookup read a figure, or "".

    "Electricity readings are within the recommended range", of a meter silent since August, and
    "a sharp rise in repairs", beside weeks the logs hold nothing of (BUG-2413).
    """
    by: Dict[str, List[str]] = {}
    for step in steps:
        of = str((step.get("arguments") or {}).get("quantity") or "").strip().lower()
        if of:
            by.setdefault(of, []).append(str(step.get("status") or ""))
    for of, states in by.items():
        if "no_rows_in_window" not in states or "ok" in states:
            continue
        for said in _sentences(answer):
            clause = next(
                (c for c in re.split(r",\s+|\s+(?:and|but|while)\s+", said) if of in c.lower()), ""
            )
            if clause and _A_VERDICT_RE.search(clause) and not _NO_READING_RE.search(clause):
                return (
                    f"it says '{clause.strip()}', and no reading of {of} was found for that time. "
                    f"Say that {of} has no readings then, and give no verdict on it"
                )
    held = [(s.get("result") or {}).get("in_as_long_a_time_before") for s in steps]
    if any(isinstance(h, dict) and h.get("not_recorded") for h in held):
        said = _sentences(_HYPHENS_RE.sub("-", str(answer or "")))
        rise = next((s for s in said if _A_RISE_RE.search(s) and _WORK_RE.search(s)), "")
        if rise:
            return (
                f"it says '{rise.strip()[:160]}', and the logs hold nothing for the time before, "
                "so whether there are more now cannot be told. Give the number and say that"
            )
    return ""


_IN_ORDER_RE = re.compile(
    r"\b(?:up[\s-]to[\s-]date|in\s+date|on\s+schedule|on\s+time|in\s+order|compliant)\b|"
    r"\bwithin\s+(?:its|their|the)\s+(?:\w+\s+){0,2}(?:intervals?|schedules?|due\s+dates?|deadlines?)\b",
    re.IGNORECASE,
)


_BESIDE_NOUGHT_RE = one_sentence.compiled(
    r"[ \t]*[,;(\u2013\u2014-]?[ \t]*(?:which\s+is\s+)?(?:as\s+)?(?:compared\s+(?:with|to)|up\s+from|against|"
    r"versus|vs\.?)\s+\**(?:0(?!\.?\d)|(?:zero|none|no)\b)[^.\n]*",
    re.IGNORECASE,
)


def without_a_count_nobody_kept(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The answer with "compared with 0 in the weeks before" put right, where those are a gap.

    Told once that the logs hold nothing for that time, it was written again with a nought.
    """
    held = [(s.get("result") or {}).get("in_as_long_a_time_before") for s in steps]
    gap = next((h for h in held if isinstance(h, dict) and h.get("not_recorded")), None)
    if not gap:
        return answer
    since, until = str(gap.get("from") or "")[:10], str(gap.get("to") or "")[:10]
    plainly = f"; nothing is on record for {since} to {until} to compare that with"
    lines = []
    for line in str(answer or "").split("\n"):
        if _WORK_RE.search(_HYPHENS_RE.sub("-", line)):
            line = _BESIDE_NOUGHT_RE.sub(plainly, line, count=1)
        lines.append(line)
    return "\n".join(lines)


#: Words that every row of a list of checks may hold.
_ANY_CHECK_RE = re.compile(
    r"^(?:tests?|testing|checks?|inspections?|services?|servicing|routine|weekly|monthly|quarterly|annual|"
    r"yearly|daily|the|and|for|with|are|has|its|their|within|date|due|current|cycle)$"
)


def _subject_words(text: str) -> Set[str]:
    words = _WORD_RE.findall(_plain(text))
    return {w.rstrip("s") for w in words if not _ANY_CHECK_RE.match(w)}


_A_DUE_DATE_RE = re.compile(r"^(?:next_?)?(?:due|review)(?:_?(?:date|on|by))?$", re.IGNORECASE)
_STILL_WAITING_RE = re.compile(
    r"^(?:open|overdue|due|pending|planned|scheduled|outstanding|not[\s_-]*(?:done|started|complete\w*))$",
    re.IGNORECASE,
)
_CALLED_LATE_RE = re.compile(r"\b(?:over\s?-?due|late|missed|lapsed)\b", re.IGNORECASE)
_THE_OTHERS_RE = re.compile(r"\b(?:others?|rest|remaining|all)\b", re.IGNORECASE)


def _waiting_past_their_day(held: Any, today: str, deep: int = 0) -> Iterator[Tuple[str, str]]:
    """(name, day) of each record in a result that is still open with its due day gone."""
    if isinstance(held, list) and deep < 7:
        for one in held:
            yield from _waiting_past_their_day(one, today, deep + 1)
    elif isinstance(held, dict) and deep < 7:
        day = next((str(v)[:10] for k, v in held.items() if _A_DUE_DATE_RE.match(str(k))), "")
        state = next((str(v) for k, v in held.items() if str(k).lower().endswith("status")), "")
        if re.match(r"20\d\d-\d\d-\d\d$", day) and day < today and _STILL_WAITING_RE.match(state):
            yield str(held.get("name") or held.get("label") or held.get("id") or ""), day
        for one in held.values():
            if isinstance(one, (list, dict)):
                yield from _waiting_past_their_day(one, today, deep + 1)


def _as_overdue(said: str, name: str, day: str) -> str:
    return (
        f"it says '{said.strip()[:160]}', and {name} was due on {day} with nothing "
        "recorded as done since: give it as overdue"
    )


def late_and_called_in_order(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say when something past its due date is called up to date, or "" (BUG-2417).

    "The fire-alarm tests are still within their scheduled intervals", of a weekly test that was
    due in August: the lookup had counted it and not named it.
    """
    late: Dict[str, str] = {}
    from orchestrator.services.requested_interval import building_local_now

    today = f"{building_local_now():%Y-%m-%d}"
    rows: Dict[str, str] = {}
    for step in steps:
        rows.update(_waiting_past_their_day(step.get("result") or {}, today))
        of_one = (step.get("arguments") or {}).get("about")
        for line in (step.get("result") or {}).get("registers") or []:
            if not isinstance(line, dict):
                continue
            for row in line.get("longest_overdue") or []:
                late[str(row.get("what"))] = str(row.get("due"))
                if of_one:
                    rows[str(row.get("what"))] = str(row.get("due"))
            for text in line.get("overdue_as_well") or []:
                name, _, day = str(text).rpartition(" (due ")
                late[name] = day.rstrip(")")
    late = {**{k: v for k, v in rows.items() if k}, **late}
    plain_said = _HYPHENS_RE.sub("-", str(answer or ""))
    for said in _sentences(plain_said) if late else ():
        if not _IN_ORDER_RE.search(said) or _NO_READING_RE.search(said):
            continue
        words = _subject_words(said)
        for name, day in late.items():
            own = _subject_words(name)
            if own and len(words & own) >= max(min(2, len(own)), 0.5 * len(own)):
                return _as_overdue(said, name, day)
        if _CALLED_LATE_RE.search(plain_said) or _THE_OTHERS_RE.search(said):
            continue
        # "The July test falls within the required interval", of the weekly test named a line
        # before it, whose next one was due in August (BUG-2430).
        words = _subject_words(plain_said)
        for name, day in rows.items():
            own = _subject_words(name)
            if len(own) > 1 and len(words & own) >= max(2, 0.5 * len(own)):
                return _as_overdue(said, name, day)
    return ""


_ASKS_WHO_RE = re.compile(
    r"^\W*(?:(?:and|so|but)\s+)?who(?:['\u2019]?s|\s+(?:is|are))\b", re.IGNORECASE
)
_NO_NAME_KEPT_RE = one_sentence.compiled(
    r"\bno\b[^.\n]{0,40}\b(?:rota|names?|list|record\w*|register)\b|\bnot\s+(?:recorded|named|listed)\b|"
    r"\b(?:does|do)\s+not\s+(?:name|say|list|record)\b",
    re.IGNORECASE,
)
_SO_IT_IS_RE = one_sentence.compiled(
    r"\b(?:is|are)\s+therefore\s+(?!not\b|no\b|un)|^\W*(?:therefore|so|thus|hence),?\s+the\b[^.\n]{0,60}"
    r"\b(?:is|are)\s+(?!not\b|no\b|un)",
    re.IGNORECASE,
)


def without_a_who_nobody_recorded(question: str, answer: str) -> str:
    """The answer without the sentence that works out who somebody is, where no name is kept.

    "There is no rota recorded ... the first aiders are therefore the staff on duty at reception"
    (BUG-2431): in an emergency that sends a person to somebody who may know no first aid.
    """
    text = str(answer or "")
    if not _ASKS_WHO_RE.match(question or "") or not _NO_NAME_KEPT_RE.search(text):
        return answer
    kept = []
    for line in text.split("\n"):
        parts = re.split(r"(?<=[.!?])[ \t]+", line)
        kept.append(" ".join(p for p in parts if not _SO_IT_IS_RE.search(p)))
    left = "\n".join(kept).strip()
    return left if len(left) >= 40 else answer


def night_use_left_out(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say when what is used at night was read for the question and not told, or "".

    "What's running at night?" was told of the cleaning rounds, with the night's load of the
    last days recorded read and left out (BUG-2416).
    """
    read = [
        s.get("result") or {}
        for s in steps
        if s.get("tool") == "what_is_usual" and s.get("status") == "ok"
    ]
    night = next((r for r in read if r.get("average_rate") and not r.get("floors")), None)
    if not night:
        return ""
    rates = [str(r["average_rate"]) for r in read if r.get("average_rate")]
    said = _HYPHENS_RE.sub("-", str(answer or ""))
    if any(re.search(rf"(?<![\d.]){re.escape(r.split()[0])}(?!\d)", said) for r in rates):
        return ""
    since = night.get("nothing_stored_since")
    until = f", from the last days recorded, up to {str(since)[:10]}" if since else ""
    return (
        f"it leaves out what was read: at night the electricity used is {night['average_rate']}"
        f"{until}. Give that beside the day's figure, say on which floor it was read and that no "
        "record tells which machine it is, and leave cleaning rounds, contracts and hours out"
    )


_THE_LONGEST_OVERDUE_RE = one_sentence.compiled(
    r"\b(?:most|longest|furthest|earliest|oldest)[\s-]+(?:over\s?-?due|late|lapsed|past)\b|"
    r"\b(?:longest|furthest|earliest|oldest)\b[^.\n]{0,40}\b(?:lapsed|overdue|past\s+(?:its|their))\b|"
    r"\boverdue\s+(?:the\s+)?longest\b",
    re.IGNORECASE,
)


def not_the_longest_overdue(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say when a later one is called the longest overdue, or "" (BUG-2414)."""
    results = [s.get("result") or {} for s in steps if s.get("tool") == "what_is_due"]
    result = next((r for r in reversed(results) if r.get("the_longest_overdue_of_all")), None)
    said = _HYPHENS_RE.sub("-", str(answer or ""))
    found = _THE_LONGEST_OVERDUE_RE.search(said) if result else None
    if not result or not found:
        return ""
    first = result["the_longest_overdue_of_all"]
    near = said[max(0, found.start() - 160) : found.end() + 160]
    dates = re.findall(r"\b20\d\d-\d\d-\d\d\b", near)
    if not dates or str(first["due"]) in dates:
        return ""
    for line in result.get("registers") or []:
        of_it = (line.get("longest_overdue") or [{}])[0].get("due")
        if of_it in dates and str(line.get("register")).lower()[:8] in near.lower():
            return ""  # the longest overdue of its own register
    return (
        f"the longest overdue is {first.get('what')}, due {first['due']} ({first.get('register')}), "
        f"and not one that was due {dates[0]}"
    )


_FOR_EXAMPLE_RE = re.compile(r"\b(?:for\s+example|e\.g\.|such\s+as)", re.IGNORECASE)


def nearest_given_as_all(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """That the few records a search by meaning found nearest are given as all of a kind, or "".

    "Which coordination functions are degraded?" was answered with two of four: the search shows
    the nearest rows of a register, says so, and holds no more of them (BUG-2210). Judged only
    where the condition is plain: a value the question names, which every record named has.
    """
    if not _ASKS_FOR_THEM_RE.search(question or "") or _ASKS_FOR_SOME_RE.search(question or ""):
        return ""
    if _FOR_EXAMPLE_RE.search(answer or ""):
        return ""
    results = [
        (s.get("tool"), s["result"])
        for s in steps
        if s.get("status") == "ok" and isinstance(s.get("result"), dict)
    ]
    read = {_plain(r.get("register")) for tool, r in results if tool != "search_everything"}
    asked, said = _plain(question), _plain(answer)
    lines = _HYPHENS_RE.sub("-", str(answer or "")).lower().splitlines()
    for tool, result in results:
        whole = result.get("whole_registers") or {}
        for group in result.get("found") or [] if tool == "search_everything" else []:
            register = str(group.get("register") or "")
            held = whole.get(register) or {}
            rows = [r for r in group.get("nearest") or [] if isinstance(r, dict) and r.get("id")]
            named = [r for r in rows if _named(r, said, lines)]
            if not named or _plain(register) in read or not held.get("rows_in_all"):
                continue
            if len(rows) >= int(held["rows_in_all"]):
                continue
            for field, value in named[0].items():
                words = _plain(value).replace("_", " ")
                if field in ("id", "name", "note") or not 3 < len(words) <= 40:
                    continue
                if words in ("true", "false") or not re.search(
                    rf"(?<![\w-]){re.escape(words)}(?![\w-])", asked
                ):
                    continue
                if any(r.get(field) != value for r in named):
                    continue
                in_all = ((held.get("how_many_in_each_state") or {}).get(field) or {}).get(value)
                if in_all == len(named):
                    continue
                return (
                    f"it names {len(named)} from the nearest few that a search found, and that "
                    f"register has {held['rows_in_all']} rows"
                    + (f", {in_all} of them {words}" if in_all else "")
                    + f". Call query_records with register '{register}' and where "
                    f"{json.dumps({field: value})}, and name every one it gives"
                )
    return ""


_GROUND_IS_RE = re.compile(
    r"\bground[\s-]floor\s*(?:[(,=]|is|i\.e\.)\s*(?:the\s+)?(?P<said>(?:floor|level)\s*[1-9]\d?|"
    r"first\s+floor)\b",
    re.IGNORECASE,
)
_HAS_A_FLOOR_0_RE = re.compile(r"\b(?:floor|level)[\s_\\\"':]{0,4}0\b", re.IGNORECASE)


def ground_floor_taken_for_another(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """That the ground floor is floor 0 here, where an answer calls it floor 1, or "".

    "Can I find a cafe on floor 1?" was answered "yes: on the ground floor (floor 1)", in a
    building that counts its floors from 0. Where they are counted from 1 no result has a floor 0.
    """
    said = _GROUND_IS_RE.search(_HYPHENS_RE.sub("-", str(answer or "")))
    held = json.dumps([s.get("result") for s in steps], default=str)
    if not said or not _HAS_A_FLOOR_0_RE.search(held):
        return ""
    return (
        f"it calls the ground floor '{said['said']}', and in this building the ground floor is "
        "floor 0: say on which floor it is, and answer for the floor that was asked about"
    )


#: "Give me yesterday's average for each floor"
_FOR_EACH_FLOOR_RE = re.compile(
    r"\b(?:for|on|of|per|by|across)?\s*(?:each|every)\s+(?:floor|level|storey)\b|"
    r"\b(?:per|by)\s+(?:floor|level|storey)\b",
    re.IGNORECASE,
)


def floors_without_figure(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The floors' figures that were read and an answer on each floor does not give, or "".

    "Give me yesterday's average for each floor" had its averages, and was told that how often
    the sensors report is not recorded: the question before it (BUG-2441).
    """
    if not _FOR_EACH_FLOOR_RE.search(question or ""):
        return ""
    held = [
        (s.get("result") or {}) for s in steps
        if s.get("tool") == "rank_places" and (s.get("result") or {}).get("floors")
    ]  # fmt: skip
    rows = held[-1]["floors"] if len(held) == 1 else []
    figures = {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", _plain(answer))}

    def said(value: Any) -> bool:
        return any(abs(f - float(value)) <= 0.06 or f == round(float(value)) for f in figures)

    missing = [r for r in rows if isinstance(r.get("value"), (int, float)) and not said(r["value"])]
    if not missing or len(rows) > _MOST_LISTED:
        return ""
    unit = str(held[-1].get("unit") or "")
    names = "; ".join(f"{r.get('floor')} {r['value']:g} {unit}".strip() for r in missing)
    return (
        f"it was asked for a figure of each floor and leaves out what rank_places returned: {names}. "
        "Answer this question, not the one before it: give the figure of each floor"
    )


def ended_left_out(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What ended by its own date and is not marked so, that an answer leaves out, or "" (BUG-2438)."""
    if not _ASKS_FOR_THEM_RE.search(question or "") or _ASKS_FOR_SOME_RE.search(question or ""):
        return ""
    held = [(s.get("result") or {}).get("ended_as_well_whatever_their_status") for s in steps]
    rows = next((h for h in reversed(held) if h), [])
    said = _plain(answer)
    lines = said.splitlines()
    missing = [r for r in rows if not _named(r, said, lines)]
    if not missing or len(rows) > _MOST_LISTED:
        return ""
    names = "; ".join(
        f"{r.get('id')} {r.get('name') or ''} (ended {r.get('ended_on')}, marked "
        f"{r.get('marked_as') or 'nothing'})"
        for r in missing
    )
    return (
        f"it leaves out what has ended by its own date and is not marked so: {names}. Name them too"
    )


#: What is not done by now, where work that is still to come is no part of the question.
_ASKS_WHAT_IS_NOT_DONE_RE = re.compile(
    r"\boutstanding\b|\bbeen\s+(?:inspected|tested|checked|serviced|examined)\b", re.IGNORECASE
)


def coming_left_out(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """Work due soon that an answer on work to do leaves out beside what is late, or "".

    "Which risk assessments need doing before February?" named the two that are overdue, and not
    the one due in January (BUG-2406).
    """
    if _ASKS_WHAT_IS_LATE_RE.search(question or "") or _SAYS_SOME_RE.search(answer or ""):
        return ""
    if _ASKS_WHAT_IS_NOT_DONE_RE.search(question or ""):
        return ""
    looked = [
        s for s in steps
        if s.get("tool") == "what_is_due" and (s.get("arguments") or {}).get("about")
    ]  # fmt: skip
    rows = (looked[-1].get("result") or {}).get("due_soon") or [] if looked else []
    said = _plain(answer)
    lines = said.splitlines()
    missing = [
        r for r in rows if not _named({"id": r.get("id"), "name": r.get("what")}, said, lines)
    ]
    if not missing or len(rows) > _MOST_LISTED:
        return ""
    names = "; ".join(f"{r.get('what')} (due {r.get('due')})" for r in missing)
    return f"it leaves out what is still to come by the day asked about: {names}. Name it as well"


def rows_left_out(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The records an answer leaves out of a list it gives as whole, in words, or ""."""
    if not _ASKS_FOR_THEM_RE.search(question or "") or _ASKS_FOR_SOME_RE.search(question or ""):
        return ""
    if _SAYS_SOME_RE.search(answer or ""):
        return ""
    if _ASKS_WHAT_IS_LATE_RE.search(question):
        # Seven of ten had lapsed and were named. Sent back for the other three, it began with
        # "the three records that were omitted in the first answer" (BUG-2395).
        return ""
    lookups = [s for s in steps if s.get("tool") == "query_records" and s.get("status") == "ok"]
    if len(lookups) != 1:
        return ""  # two lists were read, and the answer may be what they have in common
    result, asked = lookups[0].get("result") or {}, lookups[0].get("arguments") or {}
    rows: List[Dict[str, Any]] = [r for r in result.get("rows") or [] if isinstance(r, dict)]
    if not asked.get("where") or not 2 < len(rows) <= _MOST_LISTED:
        return ""
    if result.get("matched") != len(rows):
        return ""
    said = _plain(answer)
    lines = _HYPHENS_RE.sub("-", str(answer or "")).lower().splitlines()
    missing = [r for r in rows if not _named(r, said, lines)]
    if not missing or 2 * len(missing) > len(rows):
        return ""
    names = "; ".join(
        f"{r.get('name') or r.get('id')}" + (f" ({r['id']})" if r.get("name") else "")
        for r in missing
    )
    return (
        f"the lookup matched {len(rows)} records and it names {len(rows) - len(missing)} as if "
        f"they were all, without: {names}. Name every record that fits the question, or say why "
        "one does not"
    )
