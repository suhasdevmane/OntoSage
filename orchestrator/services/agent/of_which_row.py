# -*- coding: utf-8 -*-
"""What an answer says of one record, set against the record it is written of.

Three contracts that had ended were named with their numbers and their dates, each right, and with
the subjects of three others: the lift contract was "water hygiene monitoring" (BUG-2360). Every
figure and every name was in what had been read, so nothing that looks for invented ones could see
it. Here a line that names one record is compared with that record's own fields.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterator, List, Sequence, Set

_WORD_RE = re.compile(r"[a-z0-9]+")
#: As much of a text as has to be repeated for it to be that text: an answer shortens the rest.
_AS_MUCH = 4
_FEWEST = 3
#: Fields that say who or where, and which many rows share: not what tells two rows apart.
_NOT_WHAT_IT_IS_RE = re.compile(
    r"owner|provider|responsib|contact|location|place|space|status|state|register|note|cause|"
    r"action|source|appliesTo",
    re.IGNORECASE,
)


def _words(text: Any) -> List[str]:
    plain = unicodedata.normalize("NFKD", str(text)).lower()
    return _WORD_RE.findall(plain.replace("\u2011", "-"))


def _beginning(text: Any) -> str:
    """The first words of a text, or "" when it is too short to be told from another."""
    words = _words(text)
    in_letters = sum(w.isalpha() for w in words[:_AS_MUCH])  # a date is three words of digits
    return " ".join(words[:_AS_MUCH]) if min(len(words), in_letters) >= _FEWEST else ""


def _rows(value: Any) -> Iterator[Dict[str, Any]]:
    if isinstance(value, dict):
        if value.get("id"):
            yield value
        for inner in value.values():
            yield from _rows(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _rows(inner)


def _described(result: Any) -> Dict[str, Set[str]]:
    """How each record of a lookup is described: its number and the beginnings of its texts."""
    out: Dict[str, Set[str]] = {}
    for row in _rows(result):
        own = out.setdefault(" ".join(_words(row["id"])), set())
        for key, value in row.items():
            if key != "id" and isinstance(value, str) and not _NOT_WHAT_IT_IS_RE.search(str(key)):
                own.add(_beginning(value))
    return {name: {t for t in texts if t} for name, texts in out.items() if name}


def told_of_another(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """A record that the answer describes with the words of another, as an objection, or ""."""
    for step in steps:
        held = _described(step.get("result"))
        if len(held) < 2 or not any(held.values()):
            continue
        for line in (answer or "").splitlines():
            said = f" {' '.join(_words(line))} "
            named = [n for n in held if f" {n} " in said]
            if len(named) != 1:
                continue
            own = held[named[0]]
            if any(f" {t} " in said for t in own):
                continue
            for other, texts in held.items():
                theirs = next((t for t in texts - own if f" {t} " in said), "")
                if other != named[0] and theirs:
                    its = f"; its own begins '{sorted(own)[0]}'" if own else ""
                    return (
                        f"it describes {named[0].upper().replace(' ', '-')} as '{theirs}', which is "
                        f"what another record ({other.upper().replace(' ', '-')}) is{its}. Give each "
                        "record its own description, as its row above has it, or none"
                    )
    return ""


_IN_FORCE_RE = re.compile(
    r"\b(?:active|in\s+force|in\s+effect|current(?:ly)?|valid|under\s+(?:contract|warranty)|running)\b",
    re.IGNORECASE,
)
_IT_IS_OVER_RE = re.compile(
    r"\b(?:ended|expired|lapsed|ran\s+out|run\s+out|over|past|passed|no\s+longer|still\s+(?:marked|listed|"
    r"shown|recorded)|although|though|despite|even\s+so|not\s+(?:active|in\s+force|current|valid))\b",
    re.IGNORECASE,
)
_ENDS_ON_RE = re.compile(r"(?:To|Until|End|Expiry|Expires?|ExpiresOn|endedAt)$")
_A_DAY_RE = re.compile(r"\b20\d\d-\d\d-\d\d\b")


#: What says of a contract or a warranty that it holds today, beside the words above.
_IT_COVERS_RE = re.compile(
    r"\b(?:is\s+effective|effective\s+(?:from|until|to)|covers|covered|will\s+(?:cover|pay)|"
    r"paid\s+by|keeps?)\b",
    re.IGNORECASE,
)


def _named_and_over(line: str, rows: Dict[str, str], today: str) -> str:
    """The number of a record that a line says holds today, and whose own end has gone by, or ""."""
    if _IT_IS_OVER_RE.search(line) or not (_IN_FORCE_RE.search(line) or _IT_COVERS_RE.search(line)):
        return ""
    said = f" {' '.join(_words(line))} "
    return next(
        (
            name
            for name, end in rows.items()
            if end < today and f" {' '.join(_words(name))} " in said
        ),
        "",
    )


def over_and_called_current(answer: str, steps: Sequence[Dict[str, Any]], today: str) -> str:
    """A thing whose end has gone by, listed among those in force, as an objection, or "".

    "The active contracts are: lift maintenance (2023-12-25 to 2026-12-24, status active) ... none
    needs action", three days after the lifts lost their cover (BUG-2360). The row does say
    "active"; its own end says otherwise.
    """
    ends: Dict[str, str] = {}
    its_end: Dict[str, str] = {}
    for step in steps:
        for row in _rows(step.get("result")):
            for key, value in row.items():
                day = str(value)[:10]
                if not _ENDS_ON_RE.search(str(key)) or not _A_DAY_RE.fullmatch(day):
                    continue
                name = str(row["id"])
                its_end[name] = max(day, its_end.get(name, ""))
                if day < today:
                    ends[day] = name
    if not ends:
        return ""
    heading = ""
    for line in re.sub("[\u2010-\u2015]", "-", answer or "").splitlines():
        if line.rstrip(" *_").endswith(":"):
            heading = line
        elif not line.strip():
            continue
        said = f"{heading} {line}"
        # "The approved contract (CON-2023-014) is effective from 1 September to 31 December": the
        # dates of an approval, told of a contract that ended a week before that (BUG-2445).
        named = _named_and_over(line, its_end, today)
        if named and not any(d in ends for d in _A_DAY_RE.findall(line)):
            return (
                f"it gives {named} as holding today, and its own end is {its_end[named]}: today is "
                f"{today}. Dates of another record, an approval or an order, are not its dates. Say "
                "that it has ended and on which day, and what no record shows about who covers it now"
            )
        over = [d for d in _A_DAY_RE.findall(line) if d in ends]
        if over and _IN_FORCE_RE.search(said) and not _IT_IS_OVER_RE.search(said):
            return (
                f"it gives {ends[over[0]]} as in force, and that ended on {over[0]}: today is {today}. "
                "Say that it has ended, whatever its status says, and that nothing is in force in its "
                "place unless a row above shows it"
            )
    return ""
