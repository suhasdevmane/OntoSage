# -*- coding: utf-8 -*-
"""Whose a record is: nothing in a building's registers is known to be the asker's.

"Can you guide me to my classroom or office?" was told "you have an approved use for a Level 5
academic office" and of a cancelled booking (28 December 2026). Both rows were found by the words of
the question and were somebody else's. The assistant knows a role, and what a person has said here.
"""

from __future__ import annotations

import re

_THINGS = (
    r"(?:class(?:room)?s?|lectures?|lessons?|tutorials?|seminars?|offices?|desks?|rooms?|workspaces?|"
    r"lockers?|bookings?|reservations?|timetables?|meetings?|appointments?|parcels?|mail|post|"
    r"deliver(?:y|ies)|permits?|badges?|cards?|access)"
)
#: "my classroom", "our next meeting". A number says which one, and then nothing need be guessed.
_THEIR_OWN_RE = re.compile(
    rf"\b(?:my|mine|our)\s+(?:[\w'\u2019]+\s+){{0,2}}?{_THINGS}\b", re.IGNORECASE
)
_WHICH_ONE_RE = re.compile(r"\d+\.\d+|\b(?:room|desk|locker)\s+[A-Z]?\d+", re.IGNORECASE)

_GIVEN_TO_THEM_RE = re.compile(
    r"\byou\s+(?:currently\s+|already\s+|also\s+|now\s+)?(?:have|hold|are|were)\s+"
    r"(?:an?\s+|the\s+|been\s+)?(?:\w+\s+){0,2}?(?:approv(?:ed|al)|booking|booked|reservation|reserved|"
    r"permit|allocated|assigned|enrolled|timetabled)\b"
    r"|\byour\s+(?:\w+\s+)?(?:booking|reservation|approval|permit|access\s+group|allocated|assigned)\b",
    re.IGNORECASE,
)
#: "If you have a booking", "check your permit": not said to be so.
_NOT_SAID_TO_BE_SO_RE = re.compile(
    r"\b(?:if|when|once|whether|unless|in\s+case|check|show|bring|with|without|after|until|before|"
    r"make\s+sure|ensure|for|of|to|no\s+record\s+(?:that|says))\b[^.;:!?]{0,40}$",
    re.IGNORECASE,
)

CONTEXT = (
    'The person says "{said}", and nothing here says who they are. No booking, approval, permit, '
    "access group or room in the lookups is known to be theirs, so never say that one is. Unless "
    "something above says which they mean, ask for the room's number or name in one short sentence, "
    "and add what the building offers for finding the way or for looking it up, if a lookup says so."
)


def said(question: str) -> str:
    """The words for something of the person's own that names no room, or ""."""
    text = question or ""
    found = _THEIR_OWN_RE.search(text)
    return found.group(0) if found and not _WHICH_ONE_RE.search(text) else ""


def context(question: str) -> str:
    """What the model is told when something of the person's own is asked about."""
    own = said(question)
    return CONTEXT.format(said=own) if own else ""


def objection(answer: str, told: str = "") -> str:
    """What is wrong with an answer that gives somebody a record as their own, or "".

    ``told`` is what the person said in the conversation: "I booked 2.11" makes it theirs.
    """
    for given in _GIVEN_TO_THEM_RE.finditer(answer or ""):
        if _NOT_SAID_TO_BE_SO_RE.search(answer[max(0, given.start() - 60) : given.start()]):
            continue
        if re.search(
            r"\b(?:i|we)(?:'ve|\u2019ve|\s+have)?\s+(?:\w+\s+){0,2}?(?:book|reserv|hold|got)",
            told,
            re.I,
        ):
            return ""
        return (
            f"it says '{given.group(0)}' to the person, and no lookup says who they are: a record "
            "found by the words of the question is not theirs. Leave that out; if the answer "
            "depends on which room or booking is theirs, ask for it"
        )
    return ""
