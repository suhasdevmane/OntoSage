# -*- coding: utf-8 -*-
"""The place a person has asked to be remembered as theirs (plan of 24 December 2026, S5).

"Remember that my office is Room 12" holds for that person's later conversations: "is my office
too warm?" then means Room 12, and "the nearest toilet" means the nearest to it. About one
question in twenty of the question bank leaves the place unsaid in this way.

The rules it keeps:

* ONLY WHAT WAS ASKED FOR. "I work in Room 12" is used in the conversation it was said in, which
  the session summary already does. It is kept for later only when the person says to remember it.
* ONLY A PLACE OF THIS BUILDING. The name is looked up in the building's own model before it is
  saved, and a place saved for another building is not used.
* THE PERSON CAN SEE IT AND REMOVE IT, in the chat ("what do you remember about me?", "forget my
  office") and through ``/api/v1/me/memory`` with the ranges they have saved.
* NEVER FOR A READER NOBODY HAS IDENTIFIED. They all share one account, so one person's office
  would become everybody's.
* THE ANSWER IS THEIRS ALONE. A question about "my office" is neither read from nor written to the
  shared answer cache.

Off unless ``USUAL_PLACE_ENABLED``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from shared.utils import get_logger

logger = get_logger(__name__)

CATEGORY = "usual_place"

#: What people call the place that is theirs.
_WORD = (
    r"(?:room|office|desk|lab(?:oratory)?|work\s?(?:space|place|room|station)|studio|seat|"
    r"classroom|zone|floor|place|spot)"
)
_USUAL = r"(?:own\s+|usual\s+|normal\s+|main\s+|regular\s+|current\s+)?"

_KEEP_RE = re.compile(
    r"\b(?:remember|note|save|store|keep|set|use|memori[sz]e|don['’]?t\s+forget|do\s+not\s+forget)\b",
    re.IGNORECASE,
)
_NAMED_RES = (
    re.compile(rf"\bset\s+my\s+{_USUAL}{_WORD}\s+(?:to|as)\s+(?P<name>.+)", re.IGNORECASE),
    re.compile(
        rf"\bmy\s+{_USUAL}{_WORD}(?:\s+number)?\s+(?:is|will\s+be)\s+(?P<name>.+)", re.IGNORECASE
    ),
    re.compile(
        r"\bI(?:\s+am|['’]m)?\s+(?:usually\s+|normally\s+|mostly\s+|always\s+|now\s+)?"
        r"(?:work|working|sit|sitting|study|studying|based|located)\s+(?:in|at|on|from)\s+"
        r"(?P<name>.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:remember|save|store|keep|set|use)\s+(?P<name>.+?)\s+as\s+(?:my|where\s+I)\b",
        re.IGNORECASE,
    ),
)
_FORGET_RE = re.compile(
    rf"\b(?:forget|clear|delete|remove|erase)\s+(?:about\s+)?(?:my\s+{_USUAL}{_WORD}\b(?!\s+(?:is|book|reserv))"
    r"|where\s+I\s+(?:work|sit|study|am)\b)",
    re.IGNORECASE,
)
_NOT_FORGET_RE = re.compile(r"\b(?:don['’]?t|do\s+not|never)\s+forget\b", re.IGNORECASE)
_WHICH_RE = re.compile(
    rf"^\W*(?:what|which)(?:\s+(?:room|place|office))?(?:\s+is|['’]s)\s+my\s+{_USUAL}{_WORD}\W*$",
    re.IGNORECASE,
)
_ABOUT_ME_RE = re.compile(
    r"\bwhat\s+(?:do|did|have|are)\s+you\s+(?:know|knowing|remember|remembered|remembering|saved?|"
    r"stored?|keep|kept|hold|holding)\b.{0,20}\babout\s+me\b",
    re.IGNORECASE,
)
#: Where a name ends: at a stop that ends a sentence, or at words that say why or until when.
_NAME_ENDS_RE = re.compile(
    r"[,;!?]|\.(?:\s|$)|\s+(?:please|thanks|thank\s+you|for\s+(?:next|future|later|me|the)|from\s+now|"
    r"in\s+future|next\s+time|so\s+(?:that|you)|and|but|because|when)\b",
    re.IGNORECASE,
)
#: A measurement is not a name: "note that my office is 28 degrees" reports, it does not name.
_UNIT_RE = re.compile(r"°|%|\b(?:degrees?|celsius|ppm|lux|db|decibels?|kwh?|percent)\b", re.I)

_OWN_RE = re.compile(
    rf"\b(?:my|our)\s+{_USUAL}(?P<word>{_WORD})\b"
    r"(?!\s+(?:book|reserv|session|group|mate|request|equipment|experiment|staff|plan|access)\w*)",
    re.IGNORECASE,
)
_HERE_RE = re.compile(
    r"\bin\s+here\b|\bthis\s+(?:room|office|lab(?:oratory)?|space|workspace)\b|\bnear\s+me\b",
    re.IGNORECASE,
)
_NEAR_RE = re.compile(
    r"\bnearest\b|\bclosest\b|\bnearby\b|\baround\s+here\b|\bclose\s+to\s+me\b", re.I
)
_FLOOR_SAID_RE = re.compile(
    r"\b(?:ground|top|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(?:st|nd|rd|th))"
    r"\s+floor\b",
    re.IGNORECASE,
)
#: The question says which place "this room" is: "is this room (Room 12) free?"
_NAMES_ONE_RE = re.compile(
    rf"\b{_WORD}\s+\(?[A-Za-z]{{0,8}}[ _-]?\d|\b\d+\.\d+[A-Za-z]?\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Command:
    """What the person asked to have done with their usual place."""

    kind: str  # keep | forget | which | about_me
    name: str = ""


def enabled() -> bool:
    """Whether a person's usual place may be kept and used."""
    from shared.config import settings

    return bool(getattr(settings, "USUAL_PLACE_ENABLED", False))


def read_command(text: str) -> Optional[Command]:
    """What the words ask to have done, or None when they ask for something else."""
    said = " ".join(str(text or "").split())
    if not said or len(said) > 300:
        return None
    if _ABOUT_ME_RE.search(said):
        return Command("about_me")
    if _WHICH_RE.search(said):
        return Command("which")
    if _FORGET_RE.search(said) and not _NOT_FORGET_RE.search(said):
        return Command("forget")
    if not _KEEP_RE.search(said):
        return None
    for pattern in _NAMED_RES:
        found = pattern.search(said)
        if not found:
            continue
        name = _NAME_ENDS_RE.split(found.group("name"), maxsplit=1)[0].strip(" .:'\"“”")
        name = re.sub(r"^(?:in|at|on|the|called|number)\s+", "", name, flags=re.IGNORECASE)
        if name and len(name.split()) <= 6 and not _UNIT_RE.search(name):
            return Command("keep", name)
    return None


#: "My room is 5.02." and nothing more: told, and not asked to be kept.
_TOLD_RE = re.compile(
    rf"^\W*(?:(?:hi|hello|hey|so|ok(?:ay)?|by\s+the\s+way)\W+)?(?:my\s+{_USUAL}{_WORD}(?:\s+number)?"
    r"\s+is|I(?:\s+am|['’]m)?\s+(?:usually\s+|normally\s+|mostly\s+|now\s+)?(?:(?:work|working|sit|"
    r"sitting|study|studying|based|located)\s+)?(?:in|at|on))\s+(?P<name>[^?!;,]{1,40}?)[\s.!]*$",
    re.IGNORECASE,
)


async def told(text: str) -> str:
    """What to say to a person who says which place is theirs and asks nothing, or "".

    "My room is 5.02." was taken for a question and answered, after 44 seconds, with the room's
    sensors and the classes it has in the model (BUG-1920). The place is theirs for this
    conversation, whose turns every later question is read with; keeping it is asked for.
    """
    if not enabled() or _KEEP_RE.search(str(text or "")):
        return ""
    said = _TOLD_RE.match(" ".join(str(text or "").split()))
    name = said.group("name").strip(" .'\"“”") if said else ""
    if not re.search(r"\d", name) or _UNIT_RE.search(name) or _NAME_ENDS_RE.search(name):
        return ""  # a room feels, holds or lacks something more often than it is only named
    if len(name.split()) > 4:
        return ""
    match = await _find(name)
    place = match.main
    if place is None or match.candidates or place.kind not in ("room", "zone", "floor"):
        return ""
    return (
        f"Thanks. In this conversation I will take **{place.said}** as your place. What would you "
        f'like to know? Say "remember that my place is {place.said}" if I should keep it for next '
        "time."
    )


def refers(text: str) -> bool:
    """Whether the question means the asker's own place without naming it."""
    said = str(text or "")
    if _OWN_RE.search(said):
        return True
    return bool((_HERE_RE.search(said) or _NEAR_RE.search(said)) and not _NAMES_ONE_RE.search(said))


def unsaid(text: str) -> bool:
    """Whether the question is about the asker's own place, or "this room", and names none.

    Narrower than ``refers``: "the nearest toilet" can be answered with the toilets there are.
    """
    said = str(text or "")
    if _NAMES_ONE_RE.search(said):
        return False
    if _OWN_RE.search(said):
        return True
    here = _HERE_RE.search(said)
    # "It is so dry in here on five" says as much as can be looked up: the floor.
    return bool(here) and not (here.group(0).lower().endswith("here") and _names_a_floor(said))


def _names_a_floor(said: str) -> bool:
    from orchestrator.services.referent_resolver import floor_in_short

    return bool(_FLOOR_SAID_RE.search(said)) or floor_in_short(said) is not None


def with_the_name(text: str, place: Dict[str, Any]) -> str:
    """The question with "my office" or "in here" replaced by the saved place's name.

    For the lanes, which look for a name. "The nearest" is left as it is: no wording a lane
    reads would be better for having a room put into it.
    """
    name = str((place or {}).get("place") or "")
    if not name:
        return text

    def _named(found: "re.Match[str]") -> str:
        if found.group("word").lower() != "floor" or place.get("kind") == "floor":
            return name
        floor = place.get("floor")
        return f"floor {floor}" if floor is not None else found.group(0)

    out = _OWN_RE.sub(_named, text)
    if out == text and not _NAMES_ONE_RE.search(text):
        out = _HERE_RE.sub(
            lambda m: (
                f"near {name}"
                if m.group(0).lower().startswith("near")
                else (f"in {name}" if m.group(0).lower().startswith("in") else name)
            ),
            text,
        )
    return out


def in_words(place: Optional[Dict[str, Any]]) -> str:
    """The saved place as the loop is told it, or ""."""
    name = str((place or {}).get("place") or "")
    if not name:
        return ""
    return (
        f"Their usual place is {name}: they asked for it to be remembered. When they say my room, "
        f"my office, here, near me or the nearest, and name no other place in this conversation, "
        f"they mean {name}. Look that place up, and say in the answer that you took it as their "
        "usual place. It says nothing about any other question."
    )


async def held(bus: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The place this turn's reader asked to be remembered, when it is one of this building."""
    if not enabled():
        return None
    from orchestrator.services.user_preference_store import get_user_preference_store, identified
    from shared.config import settings

    user_id = str((bus or {}).get("user_id") or "")
    if not identified(user_id, str((bus or {}).get("user_role") or "")):
        return None
    doc = await get_user_preference_store().get_preference(user_id, CATEGORY)
    if not isinstance(doc, dict) or not doc.get("place"):
        return None
    if str(doc.get("building_id") or "") != str(settings.BUILDING_ID or ""):
        return None
    return doc


async def _find(name: str) -> Any:
    """The building's own reading of a name."""
    from orchestrator.services.agent import catalogue
    from orchestrator.services.deliberation.live import sparql_exec
    from shared.config import settings

    return (await catalogue.current(sparql_exec, str(settings.BUILDING_NAMESPACE or ""))).resolve(
        name
    )


async def asked(text: str) -> Optional[Command]:
    """The command in the words, checked against the building when it names a place.

    "Please note that my office is always noisy" has the shape of a command and is a complaint.
    A name with no figure in it is taken as one only when the building has such a place.
    """
    if not enabled():
        return None
    command = read_command(text)
    if command is None or command.kind != "keep" or re.search(r"\d", command.name):
        return command
    match = await _find(command.name)
    return command if match.places or match.candidates else None


async def carry_out(command: Command, user_id: str) -> str:
    """Do what was asked and say what was done."""
    from orchestrator.services.user_preference_store import get_user_preference_store
    from shared.config import settings

    store = get_user_preference_store()
    before = await store.get_preference(user_id, CATEGORY) or {}
    if command.kind == "forget":
        if await store.delete_preference(user_id, CATEGORY):
            return f"Done. I have forgotten that {before.get('place') or 'it'} is your usual place."
        return "I have no usual place saved for you, so there was nothing to forget."
    if command.kind == "which":
        if before.get("place"):
            return (
                f"You asked me to remember **{before['place']}** as your usual place. Say "
                '"forget my room" to remove it.'
            )
        return (
            "You have not asked me to remember a place. Say, for example, "
            '"remember that my room is", followed by its name or number.'
        )
    if command.kind == "about_me":
        return _everything(await store.list_preferences(user_id))

    match = await _find(command.name)
    if match.candidates:
        names = ", ".join(p.said for p in match.candidates[:5])
        return (
            f'"{command.name}" could be more than one place here: {names}. Tell me which one to '
            "remember. I have saved nothing yet."
        )
    place = match.main
    if place is None or place.kind not in ("room", "zone", "floor"):
        return (
            f'I could not find a room, zone or floor called "{command.name}" in this building, so I '
            "have saved nothing. Check the name or number and tell me again."
        )
    saved = await store.set_place(
        user_id,
        CATEGORY,
        place=place.said,
        iri=place.iri,
        kind=place.kind,
        floor=place.floor,
        building_id=str(settings.BUILDING_ID or ""),
    )
    if not saved:
        return "I could not save that just now. Please try again."
    return (
        f'Saved: **{place.said}** is your usual place. When you say "my room", "in here" or "the '
        'nearest", I will take it to mean that. Say "forget my room" to remove it.'
    )


def _everything(preferences: List[Dict[str, Any]]) -> str:
    """All that is kept about one person, as a list they can act on."""
    from orchestrator.services.user_preference_store import range_in_words

    lines = []
    for doc in preferences:
        value = str(doc.get("place") or "") or range_in_words(doc)
        if value:
            lines.append(f"- {doc.get('label') or doc.get('category')}: **{value}**")
    if not lines:
        return (
            "I keep nothing about you beyond your conversations. You can ask me to remember your "
            "usual room, or the temperature, noise or light that suits you."
        )
    return (
        "This is what you have asked me to remember:\n"
        + "\n".join(lines)
        + '\n\nSay "forget my room" or "clear my preferences" to remove it. Your conversations are '
        "kept separately, in your chat history."
    )
