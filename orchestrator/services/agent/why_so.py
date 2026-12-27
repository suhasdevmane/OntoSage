# -*- coding: utf-8 -*-
""" "Why is it so dry in 5.08?", asked with nothing before it.

The lane for such questions took 15 to 35 s, and of four it answered two: for a floor "so warm
today" that was as warm as every week it gave three reasons, and for a room "so dry" at 47 % it
gave none. What it takes is two lookups that are known from the words: how the reading stands to
what is usual there, which says whether there is anything to explain, and what else differed.

The words that say how a place feels are read here, once, with the quantity a sensor there would
bear them out by and the way it would have to lie. They are words of the language and not of a
building; which place it is and what is measured there is settled by the lookups.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

_WHY_RE = re.compile(
    r"^\W*(?:(?:and|but|so|ok(?:ay)?|please|hi|hello)\W+)*(?:why|how\s+come|what(?:['\u2019]?s|\s+is|"
    r"\s+was)?\s+(?:making|made|causing|caused|the\s+(?:reason|cause)))\b",
    re.IGNORECASE,
)

#: (quantity, the way the reading lies, the words)
_FEELS: Tuple[Tuple[str, int, "re.Pattern[str]"], ...] = tuple(
    (quantity, way, re.compile(rf"\b(?:{words})(?:e?r)?\b", re.IGNORECASE))
    for quantity, way, words in (
        (
            "temperature",
            1,
            r"warm|hot|hott|boiling|stifling|sweltering|roasting|baking|overheat\w*",
        ),
        ("temperature", -1, r"cold|chilly|freezing|cool|frosty"),
        ("CO2", 1, r"stuffy|stuffi|stale|airless"),
        ("humidity", 1, r"humid|damp|muggy|clammy"),
        ("humidity", -1, r"dry"),
        ("noise", 1, r"noisy|noisi|loud"),
        ("noise", -1, r"quiet|silent"),
        ("illuminance", 1, r"bright"),
        ("illuminance", -1, r"dark|dim|gloomy"),
        ("people", 1, r"busy|busi|crowded|packed"),
        ("people", -1, r"empty|deserted"),
    )
)
#: "Why did the CO2 go up", "why is our electricity use so high".
_NAMED: Tuple[Tuple[str, "re.Pattern[str]"], ...] = tuple(
    (quantity, re.compile(rf"\b(?:{words})\b", re.IGNORECASE))
    for quantity, words in (
        ("CO2", r"co2|co\u2082|carbon\s+dioxide"),
        ("PM2.5", r"pm\s?2\.5|particulates?|fine\s+particles"),
        ("humidity", r"(?:relative\s+)?humidity"),
        ("temperature", r"temperatures?"),
        ("noise", r"noise(?:\s+levels?)?"),
        ("illuminance", r"illuminance|light\s+levels?|lux"),
        ("electricity", r"electricity(?:\s+(?:use|usage|consumption|demand))?"),
        ("water", r"water\s+(?:use|usage|consumption|flow)"),
        ("gas", r"gas\s+(?:use|usage|consumption)"),
    )
)
_UP_RE = re.compile(
    r"\b(?:high|higher|up|rise|rises|risen|rising|rose|climb\w*|increas\w+|jump\w*|spik\w+|peak\w*|"
    r"elevated|raised|shot|soar\w*|much)\b",
    re.IGNORECASE,
)
_DOWN_RE = re.compile(
    r"\b(?:low|lower|down|drop\w*|fall|falls|fallen|falling|fell|declin\w+|decreas\w+|dip\w*|"
    r"plung\w+|little)\b",
    re.IGNORECASE,
)
#: Two places or two periods set side by side, which a comparison answers.
_TWO_RE = re.compile(r"\bthan\b|\bcompared\s+(?:with|to)\b|\bversus\b|\bvs\b", re.IGNORECASE)
#: What a question is about when it is not a reading: "why is the lift out of use?"
_IN_RE = re.compile(
    r"\b(?:in|on|at|inside|for)\s+(?P<place>(?:the\s+|our\s+|my\s+|room\s+|this\s+)*[\w][\w.\- ]*?)"
    r"(?=\s+(?:(?:so|too|always|today|yesterday|tonight|now|this|last|right|at|in|on|over|every|"
    r"during|since|when|and|but|feel\w*|get\w*)\b)|\s*(?:[?!,;]|\.(?!\d))|\s*$)",
    re.IGNORECASE,
)
_SUBJECT_RE = re.compile(
    r"\b(?:how\s+come|(?:(?:is|was|has|have)\s+)?(?:making|made|causing)|is|are|was|were|does|do|"
    r"did|has|have)\s+(?P<place>.+?)\s+(?:(?:is|are|was|were|feels?|gets?|got)\s+)?"
    r"(?:(?:so|too|really|always|very|quite|such|always|constantly|often|still|currently|"
    r"suddenly|gone|going|go|been|being|become\w*|feel\w*|get\w*|got|that|this)\b|$)",
    re.IGNORECASE,
)
#: Words that stand where a place could and name none.
_NO_PLACE_RE = re.compile(
    r"^(?:it|this|that|there|here|everything|everyone|we|i|you|they|the\s+air|air|"
    r"(?:the\s+)?(?:morning|afternoon|evening|night|day|week|weekend|month|moment|winter|summer|"
    r"spring|autumn|minute|past|last|end)s?|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|"
    r"average|all|particular|general)\b",
    re.IGNORECASE,
)
_THE_WHOLE_RE = re.compile(r"\b(?:building|site|campus|we|our|us)\b", re.IGNORECASE)
#: "In the mornings", "always", "every Monday": how it usually is, which one hour does not show.
_USUALLY_RE = re.compile(
    r"\b(?:always|usually|normally|every|often|(?:morning|afternoon|evening|night|weekend)s|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)days)\b",
    re.IGNORECASE,
)
_PARTS = {
    "morning": ("06:00", "12:00"),
    "afternoon": ("12:00", "18:00"),
    "evening": ("18:00", "23:00"),
    "night": ("22:00", "06:00"),
}


def said_of(question: str) -> Optional[Tuple[str, int]]:
    """(quantity, 1 for high or -1 for low) of a question why a place is as it is, or None."""
    text = question or ""
    if not _WHY_RE.match(text) or _TWO_RE.search(text):
        return None
    named = next((q for q, rx in _NAMED if rx.search(text)), "")
    if named:
        way = 1 if _UP_RE.search(text) else -1 if _DOWN_RE.search(text) else 0
        felt = next((w for q, w, rx in _FEELS if rx.search(text)), 0)
        return (named, way or felt) if way or felt else None
    return next(((q, way) for q, way, rx in _FEELS if rx.search(text)), None)


def asks(question: str) -> bool:
    """Whether a question asks why something reads or feels as it does, of one place or two."""
    text = question or ""
    return bool(_WHY_RE.match(text)) and any(
        rx.search(text) for rx in [r for _q, r in _NAMED] + [r for _q, _w, r in _FEELS]
    )


def _clean(place: str) -> str:
    words = " ".join((place or "").split()).strip(" .,-")
    words = re.sub(r"^(?:the|our|my|this)\s+(?=room\b|floor\b|\d)", "", words, flags=re.IGNORECASE)
    return "" if _NO_PLACE_RE.match(words) else words


def place_of(question: str) -> str:
    """The place such a question names, in its own words, or ""."""
    text = question or ""
    for found in _IN_RE.finditer(text):
        place = _clean(found.group("place"))
        if place and not any(rx.search(place) for _q, rx in _NAMED):
            return "the building" if re.fullmatch(r"(?:the\s+)?building", place, re.I) else place
    subject = _SUBJECT_RE.search(text)
    place = _clean(subject.group("place")) if subject else ""
    if place and not any(rx.search(place) for _q, rx in _NAMED):
        return place
    if _THE_WHOLE_RE.search(text) or any(
        q in ("electricity", "water", "gas") and rx.search(text) for q, rx in _NAMED
    ):
        return "the building"
    return ""


def period_of(question: str, now: datetime) -> Dict[str, str]:
    """The one period such a question names, on the building's clock, or {} for just now."""
    from orchestrator.services import requested_interval as ri

    low = (question or "").lower()
    day = "%Y-%m-%d"
    part = next((p for p in _PARTS if re.search(rf"\b(?:this|yesterday)\s+{p}\b", low)), "")
    if re.search(r"\byesterday\b", low):
        on = now - timedelta(days=2 if "day before yesterday" in low else 1)
        a, b = _PARTS.get(part, ("00:00", "23:59"))
        ends = on + timedelta(days=int(b < a))
        return {"start": f"{on:{day}} {a}", "end": f"{ends:{day}} {b}"}
    if part or re.search(r"\btoday\b", low):
        a, b = _PARTS.get(part, ("00:00", ""))
        start, end = f"{now:{day}} {a}", f"{now:{day}} {b or f'{now:%H:%M}'}"
        end = min(end, f"{now:%Y-%m-%d %H:%M}") if b >= a or not b else f"{now:%Y-%m-%d %H:%M}"
        return {"start": start, "end": end} if start < end else {}
    named = ri.named_period(low)
    if named and len(named[1]) == 1:
        start, end = ri.period_bounds(named[0], named[1][0], None, now)
        return {"start": start[:16], "end": min(end[:16], f"{now:%Y-%m-%d %H:%M}")}
    bounds = ri.named_date_bounds(low, None, now)
    if bounds:
        return {"start": bounds[0][:16], "end": bounds[1][:16]}
    from orchestrator.services.agent import another_period

    months = another_period.months_asked(question, now) if not re.search(r"\bsince\b", low) else []
    if len(months) != 1:
        return {}
    begun = datetime.strptime(months[0], "%Y-%m")
    over = (begun + timedelta(days=32)).replace(day=1) - timedelta(minutes=1)
    if begun > now:
        return {}
    return {"start": f"{begun:%Y-%m-%d %H:%M}", "end": f"{min(over, now):%Y-%m-%d %H:%M}"}


#: "Has it been worse than this before?", "has it ever been this bad?"
_BEEN_WORSE_RE = re.compile(
    r"\b(?:has|have|had|was|were)\s+(?:it|that|they|this|the\s+\w+)\s+(?:ever\s+)?(?:been\s+)?"
    r"(?:\w+\s+){0,2}?(?:worse|this\s+(?:bad|high|low)|(?:as|so)\s+(?:bad|high|low))\b"
    r"|\b(?:is|was)\s+(?:this|that|it)\s+the\s+worst\b",
    re.IGNORECASE,
)


def asks_if_worse(question: str) -> bool:
    """Whether a follow-up asks if a reading was ever further off than it is now."""
    return bool(_BEEN_WORSE_RE.search(question or ""))


def what_worse_means(question: str, before: Sequence[Dict[str, Any]]) -> str:
    """Which way 'worse' lies, from the word somebody used for how the place feels, or "".

    "Has it been worse than this before?", after "why is it so dry?", was answered with the
    hours the room had been damper.
    """
    if not asks_if_worse(question):
        return ""
    for turn in reversed(list(before)):
        if turn.get("role") != "user":
            continue
        for quantity, way, rx in _FEELS:
            word = rx.search(str(turn.get("content") or ""))
            if word:
                lies = "higher" if way > 0 else "lower"
                return (
                    f"The person called it {word.group(0).lower()}, so 'worse' here means a "
                    f"{lies} {quantity} than now. Answer from has_been_{lies}_than_the_newest_in_"
                    "this_period, with the figure, and say over which period."
                )
    return ""


def lookups(question: str, now: Optional[datetime] = None) -> List[Tuple[str, Dict[str, Any]]]:
    """The two lookups behind "why is it so ... there?", or none when the place is not said."""
    said = said_of(question)
    place = place_of(question) if said else ""
    if not said or not place:
        return []
    if now is None:
        from orchestrator.services.requested_interval import building_local_now

        now = building_local_now()
    of = {"place": place, "quantity": said[0]}
    if _USUALLY_RE.search(question or ""):
        hours = next(
            (h for p, h in _PARTS.items() if re.search(rf"\b{p}s?\b", question, re.IGNORECASE)),
            None,
        )
        then = {"from_time": hours[0], "to_time": hours[1]} if hours else {}
        return [("what_is_usual", {**of, **then}), ("what_is_usual", dict(of))][: 1 + bool(then)]
    when = period_of(question, now)
    return [("compare_with_usual", {**of, **when}), ("what_else_changed", {**of, **when})]


CONTEXT = (
    "The person asks why a place is as they say it is. First say whether its reading bears that "
    "out: the reading, what is usual there at those hours and the recommended range. When it "
    "does not, say that plainly and give no reason for what is not so; somebody may still feel "
    "it, so name what they can do: ask for another room, or for a report to the building team. "
    "When it does, name what stands under 'differs' as possible reasons, with their figures. "
    "What stands under 'cannot_be_the_reason' is none. With nothing under 'differs', say that "
    "the records do not give the reason. Work orders and alarms are no reason for a reading."
)
