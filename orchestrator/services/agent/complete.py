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
from typing import Any, Dict, Iterator, List, Sequence, Tuple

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
    r"only\s+(?:part|\d+)|no\s+readings?|days?\s+with\s+readings?|recorded\s+part)\b|\d\s*%\s+of",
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
    if not _ASKS_WHICH_ROOMS_RE.search(question or "") or _ASKS_FOR_SOME_RE.search(question):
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


def a_record_of_another(asked: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """A record given as that of the thing asked about, which names another, in words, or "".

    "Who did the last job on AHU-02?" was answered with the newest fan-belt job, which is of the
    exhaust fan of the car park (BUG-2222).
    """
    codes = {_letters(c): c for c in _A_CODE_RE.findall(asked or "")}
    if len(codes) != 1:
        return ""
    [(code, said)] = codes.items()
    known, others = {code}, {}
    for row in _rows_in([s.get("result") for s in steps]):
        of = [str(v) for k, v in row.items() if _OF_WHAT_RE.match(str(k)) and isinstance(v, str)]
        if code in _letters(json.dumps(row, default=str, ensure_ascii=False)):
            known.update(_letters(v) for v in (*of, row.get("name"), row.get("label")) if v)
        elif of:
            others[str(row["id"])] = of[0]
    text = _letters(answer)
    if code not in text:
        return ""
    for one, of in others.items():
        if len(_letters(one)) < 4 or _letters(one) not in text or _letters(of) in known:
            continue
        if _letters(of) in text:
            continue  # it says what the record is of
        return (
            f"it gives {one} as a record of {said}, and that row is of '{of}'. If no row above is "
            f"of {said}, say that none is recorded for it; give this one only as that of '{of}'"
        )
    return ""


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
    r"|\b(?:not|never|n['\u2019]t)\s+(?:been\s+)?(?P<what2>booked|reserved)\b",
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
    if not none or not steps or any(s.get("tool") not in _SHOWS_THE_NEAREST for s in steps):
        return ""
    return (
        f"it says '{' '.join(none.group(0).split())}', and no lookup above read them: a search "
        "shows the nearest entries and never that there is none. Read them with query_events for "
        "that place and period, or query_records for a register, and answer from what comes back"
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


def rows_left_out(question: str, answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """The records an answer leaves out of a list it gives as whole, in words, or ""."""
    if not _ASKS_FOR_THEM_RE.search(question or "") or _ASKS_FOR_SOME_RE.search(question or ""):
        return ""
    if _SAYS_SOME_RE.search(answer or ""):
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
