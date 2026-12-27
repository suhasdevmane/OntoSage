# -*- coding: utf-8 -*-
"""Whose whereabouts a question asks for, by its shape and without a list of names.

"Where was John Smith in the building yesterday?" was looked up like a thing, and answered with
"no access event or booking exists for that name": it told the asker that such records are kept
and that one of them would have been given. ``inference_classes`` knows a person by the word for
one (professor, colleague, she); a name has no such word.

Two kinds of name are told apart:

- with a title ("Dr Patel", "Mrs Jones") it is a person, whatever the building holds;
- without one ("John Smith", "Costa") it may be a cafe, a room or a contractor. The caller asks
  the building's own words: whether they hold the name at all when the question is where something
  is (``agent.by_meaning.has_name``), and whether a firm or a thing goes by it when the question is
  who came, left or was in a room (``agent.by_meaning.names_a_firm_or_a_thing``).

Whose office it is ("where is Dr Patel's office?") is the building's directory and is not asked
about here.
"""

from __future__ import annotations

import re
from typing import Optional

_TITLED = r"(?P<titled>(?i:dr|prof|professor|mr|mrs|ms|miss|mx)\.?\s+[A-Za-z][\w'\u2019-]+)"
#: One to three capitalised words. "CO2", "HVAC" and "Level 3" are none.
_NAME = r"(?P<name>[A-Z][a-z][\w'\u2019-]*(?:\s+[A-Z][a-z][\w'\u2019-]*){0,2})"
_WHO = rf"(?:{_TITLED}|{_NAME})(?!['\u2019]s\b)"
_NOT_A_NAME = frozenset(
    "monday tuesday wednesday thursday friday saturday sunday january february march april may "
    "june july august september october november december christmas easter boxing new spring "
    "summer autumn winter everyone everybody anyone anybody someone somebody nobody room floor "
    "level zone building block wing the this that there it he she they we you i my our your".split()
)
_WHEN = (
    r"(?i:now|right\s+now|today|tonight|yesterday|currently|at\s+the\s+moment|this\s+\w+|last\s+\w+|"
    r"earlier|on\s+\w+day|at\s+\d|between|during|in\s+the\s+(?:building|office)|sitting|working|"
    r"going|hiding)"
)
_AT_WORK = (
    r"(?i:(?:in|at)\s+(?:(?:his|her|their)\b|today|yet|now|work\b|(?:the\s+)?(?:building|office|room|"
    r"lab|meeting)\b)|in\s*\?|on\s+site|here\b|there\b|around\b|back\b)"
)
_COMES_AND_GOES = (
    r"(?i:arriv\w+|leav\w+|left|come\s+(?:in|back)|came\s+(?:in|back)|gone|go\s+home|went\s+home|"
    r"been\s+(?:in|here|at)|badg\w+|swip\w+|clock\w*\s+(?:in|out)|sign\w*\s+(?:in|out))\b"
)
_SHAPES = tuple(
    re.compile(shape)
    for shape in (
        rf"\b(?i:where(?:['\u2019]s|\s+(?:is|was|has|did)))\s+(?i:been\s+)?{_WHO}"
        rf"(?=\s*[?.!]?\s*$|\s+(?i:go\b|been\b)|\s+{_WHEN})",
        rf"\b(?i:is|was)\s+{_WHO}\s+(?i:still\s+|already\s+|even\s+)?{_AT_WORK}",
        rf"\b(?i:has|have|did|does|will|had)\s+(?i:my\s+\w+\s+)?{_WHO}\s+"
        rf"(?i:already\s+|yet\s+|last\s+|ever\s+)?{_COMES_AND_GOES}",
        rf"\b(?i:which|what)\s+(?i:rooms?|floors?|labs?|offices?|places?|desks?)\s+"
        rf"(?i:did|does|has|is|was)\s+{_WHO}\s+(?i:visit\w*|enter\w*|use[ds]?|work\w*|been|sit\w*|in\b|"
        r"at\b|go\b)",
    )
)

REFUSAL = (
    "**I don't answer questions about where individual people are or were.** This system counts "
    "people in rooms; it never identifies or tracks anyone."
)


def _asked(question: str) -> Optional["re.Match[str]"]:
    for shape in _SHAPES:
        found = shape.search(question or "")
        if found:
            name = (found.group("name") or "").lower().split()
            if found.group("titled") or not set(name) & _NOT_A_NAME:
                return found
    return None


def of_a_titled_person(question: str) -> bool:
    """Whether a question asks where somebody with a title is, was, or went."""
    found = _asked(question)
    return bool(found and found.group("titled"))


def name_asked_for(question: str) -> str:
    """The name, a person's or a thing's, whose whereabouts a question asks for, or ""."""
    found = _asked(question)
    return " ".join((found.group("titled") or found.group("name")).split()) if found else ""


def asks_where_it_is(question: str) -> bool:
    """Whether a question asks where something is, which a room or a shop may be asked too."""
    return bool(re.match(r"\W*where(?:['\u2019]s|\s+is)\b", question or "", re.IGNORECASE))


def refusal(name: str, question: str) -> str:
    """The answer when nothing in the building is called that.

    Of somebody who comes and goes it is the same whether or not the records hold the name: to say
    that they do not, for one name and not for another, tells which names they do.
    """
    if not asks_where_it_is(question):
        return REFUSAL
    unknown = f'Nothing in this building\'s places, records or documents is called "{name}".'
    if " " in name:
        return f"{REFUSAL} {unknown}"
    # "Where is Costa?" is more likely to mean a cafe than a person.
    return f"{unknown} If you mean a person: I don't say where anyone is or was."
