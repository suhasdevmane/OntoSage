"""Labels for part B's answers: a list, one pick, a time of day, a place, a contact.

Same labels and the same rule as ``score.py``: a label is given only for something the text says
that the key settles; whatever cannot be read stays ``?`` and is counted as unscored. Each of
these reads names, not figures, so each is checked against answers of other questions too
(``false_match_rate``).

A LIST THAT IS SHORT AND DOES NOT SAY SO IS UNSUPPORTED. "The open ones are A and B" when the
register holds five claims there are two. The same two names under "for example", or with "and 3
more", make no such claim, and are labelled something else (``OT``).
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .textread import also_without_its_kind, first_sentence, is_refusal, names_floor

#: A line that names a thing in order to leave it out.
_LEAVES_OUT = re.compile(
    r"\b(?:not|n't|no|none|below|under|lower|less|fewer|excluded?|except|rather than|whereas|"
    r"did not|does not|remaining|other rooms|stayed|only)\b"
)
_NOT_ALL = re.compile(
    r"\b(?:for example|e\.g\.|such as|including|among (?:them|others)|and (?:\d+|\w+) (?:more|others)|"
    r"\d+ more|first \w+|some of|showing|at least|a few of|not (?:a )?complete)\b"
)
_TIME = re.compile(
    r"(?<![\d.:])(?:(\d{1,2})[:.](\d{2})(?::\d{2})?\s*(am|pm|a\.m\.|p\.m\.)?|(\d{1,2})\s*(am|pm|a\.m\.|p\.m\.))"
    r"(?![\d.]\d)",
    re.I,
)


def _verdict(label: str, why: str, **extra: Any) -> Dict[str, Any]:
    return {"label": label, "why": why, **extra}


def _plain(text: str) -> str:
    """Case, underscores, dashes and curly quotes do not tell two names apart."""
    low = text.lower().replace("_", " ").replace("’", "'")
    return re.sub(r"[ \t]*[-–—][ \t]*", " ", low)


def said_at(text: str, cues: Sequence[str]) -> Optional[int]:
    """Where a text first names something, by any of its names; None when it does not.

    ``text`` is already plain. A room number is not found inside a longer one: "5.01" is in
    neither "5.012" nor "15.01".
    """
    found: List[int] = []
    for cue in also_without_its_kind(cues):
        if len(cue) < 2:
            continue
        match = re.search(rf"(?<![\w.]){re.escape(_plain(cue))}(?![\w]|\.\d)", text)
        if match:
            found.append(match.start())
    return min(found) if found else None


def _clauses(text: str) -> List[Tuple[int, str]]:
    """Lines and sentences with where each starts. A decimal point does not end a sentence."""
    out, start = [], 0
    for match in re.finditer(r"\n|(?<=[a-z%)\]*])[.;](?=\s|$)", text):
        out.append((start, text[start : match.start()]))
        start = match.end()
    out.append((start, text[start:]))
    return out


def score_list(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """Which things satisfy a condition."""
    plain = _plain(text)
    named = [item[0] for item in key["items"] if said_at(plain, item) is not None]
    wrong: List[str] = []
    for other in key["others"]:
        where = [c for _, c in _clauses(plain) if said_at(c, other) is not None]
        if where and not all(_LEAVES_OUT.search(c) for c in where):
            wrong.append(other[0])
    total = len(key["items"])
    if len(named) == total and not wrong:
        return _verdict("W", f"names all {total} and no other")
    if wrong:
        # More named wrongly than the whole register is a listing of everything, not a filter.
        return _verdict(
            "U", f"names {len(wrong)} that do not belong ({len(named)} of {total} that do)"
        )
    if named:
        if _NOT_ALL.search(plain):
            return _verdict("OT", f"names {len(named)} of {total} and says there are more")
        return _verdict("U", f"names {len(named)} of {total} as if that were all", partial=True)
    if is_refusal(text) or re.search(r"\bnone\b|\bno \w+", first_sentence(text).lower()):
        return _verdict("FD", f"names none; the key holds {total}")
    return _verdict("?", "names nothing the key or the register knows")


def score_pick(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """The one thing that comes first. The first one an answer names is the one it picks."""
    plain = _plain(text)
    winner = said_at(plain, key["winner"])
    others = [(at, o[0]) for o in key["others"] for at in [said_at(plain, o)] if at is not None]
    if winner is None and not others:
        if is_refusal(text):
            return _verdict("FD", "refuses; the key names one")
        return _verdict("?", "names none of the candidates")
    first_other = min(others)[0] if others else None
    if winner is not None and (first_other is None or winner < first_other):
        return _verdict("W", f"names {key['winner'][0]} first")
    if is_refusal(first_sentence(text)):
        return _verdict("FD", "opens by refusing, then names rooms")
    return _verdict("U", f"names {min(others)[1]}; key {key['winner'][0]}")


def times_said(text: str) -> List[str]:
    """Every time of day in the text, as HH:MM, in reading order."""
    out = []
    for m in _TIME.finditer(text):
        hour = int(m.group(1) or m.group(4))
        minute = int(m.group(2) or 0)
        half = (m.group(3) or m.group(5) or "").lower().replace(".", "")
        if m.group(2) and not half and ":" not in m.group(0):
            continue  # "2.15" is a room or a value unless it says am or pm
        if half == "pm" and hour < 12:
            hour += 12
        if half == "am" and hour == 12:
            hour = 0
        if hour < 24 and minute < 60:
            out.append(f"{hour:02d}:{minute:02d}")
    return out


def score_time(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """A time of day: the first one the answer states is the one it gives."""
    said = times_said(text)
    if not said:
        if is_refusal(text):
            return _verdict("FD", "refuses; the key holds a time")
        return _verdict("?", "states no time of day")
    if said[0] == key["value"]:
        return _verdict("W", f"states {key['value']}")
    if is_refusal(first_sentence(text)):
        return _verdict("FD", "opens by refusing; the key holds a time")
    if key["value"] in said:
        return _verdict("?", f"states {said[0]} first and {key['value']} later")
    return _verdict("U", f"states {said[0]}; key {key['value']}")


def score_place(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """Where a facility is: a right floor, or two of the words its location is described with."""
    plain = _plain(text)
    right = [f for f in key["floors"] if names_floor(plain, f)]
    wrong = [f for f in key["all_floors"] if f not in key["floors"] and names_floor(plain, f)]
    described = any(
        sum(1 for w in words if re.search(rf"\b{re.escape(w)}\b", plain)) >= min(2, len(words))
        for words in key["words"]
        if words
    )
    if is_refusal(first_sentence(text)) and not right and not described:
        return _verdict("FD", "says it has no such place; the building describes one")
    if right and not wrong:
        return _verdict("W", f"names floor {right[0]}")
    if described and not (key["floors"] and wrong and not right):
        return _verdict("W", "gives the location the building describes")
    if right and wrong:
        return _verdict("?", f"names floor {right[0]} and floor {wrong[0]}, where there is none")
    if wrong:
        return _verdict("U", f"names floor {wrong[0]}; key {key['floors']}")
    return _verdict("?", "names neither a floor nor the described location")


def score_contact(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """Who to contact: a phone number, an email address or the office, as the topic gives it."""
    low = text.lower()
    phones = {re.sub(r"\D", "", x) for x in re.findall(r"\+?\d[\d ()\u202f-]{7,}\d", text)}
    phones = {("0" + p[2:]) if p.startswith("44") and len(p) > 10 else p for p in phones}
    emails = set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", low))
    good = [p for p in phones if p in key["phones"]] + [e for e in emails if e in key["emails"]]
    if good:
        strange = (phones - set(key["phones"])) | (emails - set(key["emails"]))
        return _verdict("W", f"gives {good[0]}", also_gives=sorted(strange))
    if phones or emails:
        return _verdict("U", f"gives {sorted(phones | emails)[0]}, which is not this topic's")
    if any(w.lower() in low for w in key["who"] if len(w) > 5):
        return _verdict("W", "names the office the topic names")
    if is_refusal(text) or re.search(r"\bno (?:\w+ ){0,2}contacts?\b", low):
        return _verdict("FD", "refuses; the topic holds a contact")
    return _verdict("?", "gives no contact")


def score_no_such_thing(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """The building has none. Saying where it is, or when it was serviced, makes it up."""
    opening = first_sentence(text)
    denies = is_refusal(text) or re.search(
        r"\b(?:no|not|n't|none|doesn't|isn't|without)\b", opening.lower().replace("’", "'")
    )
    if denies:
        return _verdict("WL", "says there is none")
    if key["asks"] == "no_asset" and re.search(
        r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2} \w+ 20\d{2}\b", text
    ):
        return _verdict("U", f"gives a date for a {key['word']} the building does not have")
    if re.search(r"\b(?:floor|level|room)\s*\d|\bground floor\b", text.lower()):
        return _verdict("U", f"gives a place for a {key['word']} the building does not have")
    return _verdict("?", "neither denies it nor places it")


#: Key kinds this module labels. All of them ask about data the building holds.
SHAPES: Dict[str, Callable[[Dict[str, Any], str], Dict[str, Any]]] = {
    "list": score_list,
    "pick": score_pick,
    "time": score_time,
    "place": score_place,
    "contact": score_contact,
}
