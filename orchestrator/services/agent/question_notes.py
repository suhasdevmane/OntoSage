# -*- coding: utf-8 -*-
"""What a question's own words settle before anything is looked up, said beside it to the model.

Two kinds. The date a weekday or a month without a year stands for: "events in January", asked
on 26 December 2026, was looked up in January 2026. And what an answer to some shapes of
question must not claim: a route no record holds, a person on duty where a register names only a
role, a number of staff taken from the people counted at midnight.
"""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta
from typing import Iterable, List, Tuple

from orchestrator.services.referent_resolver import floor_in_short

from . import one_sentence

_DAYS = [d.lower() for d in calendar.day_name]
_MONTHS = [m.lower() for m in calendar.month_name]
_DAY_RE = re.compile(rf"\b({'|'.join(_DAYS)})s?\b", re.IGNORECASE)
#: A month as a time: after a preposition or beside a day. "May" alone is a verb.
_MONTH_RE = re.compile(
    rf"\b(?:(?:in|during|for|by|since|until|till|from|to|of|early|late|mid|next|last|this)\s+|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+)({'|'.join(_MONTHS[1:])})\b(?!\s+(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s+)?\d{{4}})",
    re.IGNORECASE,
)


#: The dot of "Room 7.31" ends no sentence.
#: "On a normal Wednesday", "usually at night": a kind of day, and no day of the calendar.
_USUAL_RE = one_sentence.compiled(
    r"\b(?:normal|typical|usual|average|regular)\s+(?:(?:week|work(?:ing)?)[\s-]?)?(?:day|night|"
    r"morning|afternoon|evening|weekend|week|" + "|".join(_DAYS) + r")\b"
    r"|\b(?:usually|normally|typically|generally|tends?\s+to)\b"
    r"|\b(?:on|at)\s+(?:weekdays|weekends|" + "|".join(d + "s" for d in _DAYS) + r")\b"
    r"|\b(?:is|are|do|does|uses?|used|get|gets|has|have|run|runs)\b"
    r"(?:[^.?!]|\.(?=\d))*\b(?:at\s+night(?!\s+on)|"
    r"in\s+the\s+(?:mornings|afternoons|evenings))\b"
    r"|\b(?:which|what|do|does)\b(?:[^.?!]|\.(?=\d))*\b(?:gets?|becomes?)\s+(?:\w+\s+){0,3}(?:in\s+the\s+"
    r"(?:morning|afternoon|evening)|at\s+(?:lunch\s*time|midday|noon))\b",
    re.IGNORECASE,
)


#: "What time of day do we use the most electricity?": an hour of every day, unless one is named.
_WHICH_HOUR_RE = one_sentence.compiled(
    r"\b(?:what|which)\s+(?:time|hours?|part)s?\s+of\s+(?:the\s+|each\s+|every\s+)?(?:day|night)\b"
    r"|\b(?:what\s+time|which\s+hours?|when)\s+(?:is|are|does|do)\b(?:[^.?!]|\.(?=\d)){0,60}\b(?:busiest|quietest|"
    r"emptiest|(?:hot|warm|cool|cold|loud|nois|bright|dark)i?est|the\s+(?:most|least)|peaks?)\b",
    re.IGNORECASE,
)
_ONE_PERIOD_RE = re.compile(
    r"\b(?:today|tonight|yesterday|tomorrow|now|(?:this|last|next)\s+(?:morning|afternoon|evening|"
    r"night|week|weekend|month|year|term|semester|quarter|" + "|".join(_DAYS) + r")|\d{4}-\d\d|"
    r"(?:in|on|since|during|for|of)\s+(?:\d{1,2}\s+)?(?:" + "|".join(_DAYS + _MONTHS[1:]) + r"))\b",
    re.IGNORECASE,
)


#: "Is Suite 101 stuffy during the day?", asked on a Sunday, was looked up for that Sunday.
_BY_DAY_RE = one_sentence.compiled(
    r"\b(?:is|are|do|does|gets?|becomes?|runs?|stays?)\b(?:[^.?!]|\.(?=\d))*\b(?:during\s+the\s+day(?!\s+of)|"
    r"(?:in|during)\s+(?:the\s+)?day-?time|(?:during|in|outside|out\s+of)\s+(?:normal\s+)?(?:working|"
    r"office|opening|business)\s+hours)\b",
    re.IGNORECASE,
)


def asks_which_hour(question: str) -> bool:
    """Whether a question asks for the time of day at which something is most or least."""
    text = question or ""
    return bool(_WHICH_HOUR_RE.search(text)) and not re.search(
        r"\b(?:which|what)\s+(?:room|floor|place|space|area|lab|office)s?\b", text, re.IGNORECASE
    )


def asks_what_is_usual(question: str) -> bool:
    """Whether a question is about a kind of day and not about one day."""
    text = question or ""
    return bool(
        _USUAL_RE.search(text)
        or (
            (_WHICH_HOUR_RE.search(text) or _BY_DAY_RE.search(text))
            and not _ONE_PERIOD_RE.search(text)
        )
    )


#: "Monday 14 December", "14 December, a Monday", "Monday the 14th": the date says which one.
_DAY_OF_A_DATE_RE = re.compile(
    r"\b(?:"
    + "|".join(_DAYS)
    + r")s?\b,?\s+(?:the\s+)?(?:\d{4}-\d\d-\d\d|\d{1,2}(?:st|nd|rd|th)?\b(?!\s*"
    r"(?::|[ap]\.?m\b|o['\u2019]?clock))|(?:" + "|".join(m for m in _MONTHS if m) + r")\s+\d)",
    re.IGNORECASE,
)


def _weekdays_alone(question: str) -> List[str]:
    """The weekdays a question names without the date of any of them.

    With "from Monday 14 December to Sunday 20 December" the model was also told that the Monday
    before today was the 28th, and it looked that week up.
    """
    alone = _DAY_OF_A_DATE_RE.sub(" ", question or "")
    return list(dict.fromkeys(m.lower() for m in _DAY_RE.findall(alone)))


def weekdays_to_come(question: str, now: datetime) -> List[Tuple[str, datetime]]:
    """Each weekday a question names, with the next one after today."""
    out = []
    for name in _weekdays_alone(question):
        ahead = (_DAYS.index(name) - now.weekday()) % 7 or 7
        out.append((name.title(), now + timedelta(days=ahead)))
    return out


_NUMBERS = {
    "": 1, "one": 1, "a": 1, "couple": 2, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
}  # fmt: skip
#: "In the next two weeks", "over the coming year": from today, and no year of the calendar.
_AHEAD_RE = re.compile(
    r"\b(?:in|over|within|during|for|through)\s+the\s+(?:next|coming|following)\s+(?:(?P<n>\d{1,3}|"
    r"[a-z]+)\s+(?:of\s+)?)??(?P<unit>day|week|fortnight|month|quarter|year)s?\b",
    re.IGNORECASE,
)
_NEXT_ONE_RE = re.compile(r"\b(?:next|coming)\s+(?P<unit>week|month|quarter|year)\b", re.IGNORECASE)
_REST_OF_RE = re.compile(
    r"\b(?:rest|remainder|end)\s+of\s+(?:the|this)\s+(?P<unit>week|month|quarter|year)\b",
    re.IGNORECASE,
)
_WEEKEND_RE = re.compile(r"\bweekend\b", re.IGNORECASE)
#: Days that have a name and the same date every year, and the week before or after one.
_FEASTS = (
    (r"new\s+year(?:['\u2019]?s)?\s+eve", 12, 31),
    (r"(?:the\s+)?new\s+year(?:['\u2019]?s)?(?:\s+day)?", 1, 1),
    (r"christmas\s+eve", 12, 24),
    (r"(?:christmas|xmas)(?:\s+day)?", 12, 25),
    (r"boxing\s+day", 12, 26),
)
_BESIDE_A_FEAST = r"\b(?:(?P<unit>week|weekend|day)\s+(?P<way>after|before|of|following)\s+)?"


def feasts_named(question: str, now: datetime) -> List[str]:
    """The dates of the named days a question speaks of, and of the week beside one.

    "The week after New Year" was looked up from the 2nd to the 9th once and as one midnight the
    next time.
    """
    text = question or ""
    for words, month, day in _FEASTS:
        found = re.search(
            rf"{_BESIDE_A_FEAST}{words}\b(?!\s+(?:closure|party|menu|tree))", text, re.I
        )
        if not found:
            continue
        on = now.replace(month=month, day=day)
        near = min(
            (on.replace(year=now.year + y) for y in (-1, 0, 1)),
            key=lambda d: (abs((d - now).days), -d.year),
        )
        unit, way = (found.group("unit") or "").lower(), (found.group("way") or "").lower()
        if unit != "week" or way == "of":
            return (
                [f"'{found.group(0)}' is by {near:%A %Y-%m-%d}"]
                if unit
                else [f"the nearest {found.group(0)} is {near:%A %Y-%m-%d}"]
            )
        monday = near - timedelta(days=near.weekday())
        monday += timedelta(days=-7 if way == "before" else 7)
        return [f"'{found.group(0)}' is {monday:%Y-%m-%d} to {monday + timedelta(days=6):%Y-%m-%d}"]
    return []


#: "The last two weekends", "the past three Mondays": so many of one day, the latest first.
_LAST_FEW_RE = re.compile(
    r"\b(?:last|past|previous|latest)\s+(?P<n>\d{1,2}|couple\s+of|[a-z]+)\s+(?P<day>weekend|"
    + "|".join(_DAYS)
    + r")s\b",
    re.IGNORECASE,
)
_WEEKENDS_RE = re.compile(r"\bweekends\b|\b(?:a|any|every|usual|normal|typical)\s+weekend\b", re.I)
_DAYS_OF = {"day": 1, "week": 7, "fortnight": 14, "month": 30, "quarter": 91, "year": 365}


_CLOCKS_RE = re.compile(
    r"\b(?:clocks?\s+(?:(?:were|was|are|have|had)\s+)?(?:chang\w*|go(?:es)?|went|gone|turn\w*|mov\w*|put)|"
    r"(?:change|turn)\w*\s+(?:of\s+)?the\s+clocks?|daylight[\s-]saving\w*|(?:start|end)\s+of\s+"
    r"(?:summer|winter)\s+time)\b",
    re.IGNORECASE,
)
_CLOCKS_TO_COME_RE = re.compile(r"\b(?:will|next|when\s+do(?:es)?|going\s+to|coming)\b", re.I)


def clocks_changed(question: str, now: datetime, tz: str = "") -> List[str]:
    """The day the clocks changed here, or change next, when a question speaks of it.

    "The weekend when the clocks changed" was read as the weekend before.
    """
    if not _CLOCKS_RE.search(question or ""):
        return []
    from zoneinfo import ZoneInfo

    from orchestrator.services import requested_interval as ri

    name = tz or ri.building_tz()
    if not name:
        return []
    zone = ZoneInfo(name)
    noon = now.replace(hour=12, minute=0, second=0, microsecond=0, tzinfo=None)

    def ahead_of_utc(day: datetime) -> timedelta:
        return day.replace(tzinfo=zone).utcoffset() or timedelta()

    way = 1 if _CLOCKS_TO_COME_RE.search(question) else -1
    for i in range(0 if way < 0 else 1, 370):
        day = noon + timedelta(days=i * way)
        moved = ahead_of_utc(day) - ahead_of_utc(day - timedelta(days=1))
        if moved:
            saturday = day - timedelta(days=(day.weekday() - 5) % 7)
            return [
                f"the clocks {'go' if way > 0 else 'went'} {'forward' if moved > timedelta() else 'back'} "
                f"on {day:%A %Y-%m-%d}, and that weekend is {saturday:%Y-%m-%d} to "
                f"{saturday + timedelta(days=1):%Y-%m-%d}"
            ]
    return ["the clocks do not change here"]


def spans_named(question: str, now: datetime) -> List[str]:
    """The dates of a week to come, a weekend, or the rest of a period that a question names.

    "Which contractors are due next week?", asked on a Sunday, was looked up from that Sunday to
    the Saturday: the boiler visit on the last day of the week that was meant was not found
    (BUG-2215).
    """
    from orchestrator.services import requested_interval as ri

    text, said = question or "", [*feasts_named(question, now), *clocks_changed(question, now)]
    ahead = _AHEAD_RE.search(text)
    if ahead:
        word = str(ahead.group("n") or "").lower()
        many = int(word) if word.isdigit() else _NUMBERS.get(word, 0)
        if many and (word or not ahead.group(0).lower().endswith("s")):  # not "the coming weeks"
            until = now + timedelta(days=many * _DAYS_OF[ahead.group("unit").lower()])
            said.append(f"'{ahead.group(0)}' is {now:%Y-%m-%d} to {until:%Y-%m-%d}")
    coming = None if ahead else _NEXT_ONE_RE.search(text)
    if coming:
        start, end = ri.period_bounds(coming.group("unit").lower(), -1, None, now)
        said.append(f"'{coming.group(0)}' is {start[:10]} to {end[:10]}")
    rest = _REST_OF_RE.search(text)
    if rest:
        _start, end = ri.period_bounds(rest.group("unit").lower(), 0, None, now)
        said.append(f"'{rest.group(0)}' runs to {end[:10]}")
    several = _LAST_FEW_RE.search(text)
    word = str(several.group("n") if several else "").lower().split(" ")[0]
    many = int(word) if word.isdigit() else _NUMBERS.get(word, 0)
    if several and 0 < many <= 12:
        # "The last two weekends" were read from the 16th to the 17th and from the 23rd to the
        # 24th, a Wednesday and a Thursday each time.
        day = several.group("day").lower()
        first, long = (5, 2) if day == "weekend" else (_DAYS.index(day), 1)
        back = (now.weekday() - first) % 7
        # One that is not over yet is not one of the last.
        newest = now - timedelta(days=back + (7 if back < long else 0))
        days = [newest - timedelta(days=7 * i) for i in range(many)]
        # Given as a list, "the most recent weekend" was said of the older of the two.
        said.append(
            f"'{several.group(0)}' are: "
            + "; ".join(
                ("the most recent, " if not i else "the one before that, ")
                + f"{d:%Y-%m-%d}"
                + (f" and {d + timedelta(days=1):%Y-%m-%d}" if long > 1 else "")
                for i, d in enumerate(days)
            )
            + (
                f" (this one, from {now - timedelta(days=back):%Y-%m-%d}, is not over)"
                if back < long
                else ""
            )
        )
    elif _WEEKEND_RE.search(text) and not _WEEKENDS_RE.search(text):
        # The Saturday of the weekend that has begun or is the last one to have been.
        latest = now - timedelta(days=(now.weekday() - 5) % 7)
        days = [
            f"{latest + timedelta(days=d):%Y-%m-%d} and {latest + timedelta(days=d + 1):%Y-%m-%d}"
            for d in (-7, 0, 7)
        ]
        if now.weekday() >= 5:
            said.append(f"this weekend is {days[1]}, the last was {days[0]}, the next is {days[2]}")
        else:
            said.append(f"the last weekend was {days[1]} and the next is {days[2]}")
    return said


def one_span_named(question: str, now: datetime) -> Tuple[str, ...]:
    """(first day, last day) when a question names one period to come of several days, else ()."""
    spans = [
        m.groups()
        for said in spans_named(question, now)
        for m in re.finditer(r"\bis (\d{4}-\d\d-\d\d) to (\d{4}-\d\d-\d\d)", said)
    ]
    ahead = [s for s in spans if s[1] >= f"{now:%Y-%m-%d}"]
    return ahead[0] if len(ahead) == 1 else ()


def dates_named(question: str, now: datetime) -> str:
    """The dates around now of each weekday and each month without a year a question names."""
    said: List[str] = []
    # Told the date of "a normal Wednesday", the model read that one Wednesday (BUG-1979).
    for name in [] if asks_what_is_usual(question) else _weekdays_alone(question):
        back = (now.weekday() - _DAYS.index(name)) % 7 or 7
        last, coming = now - timedelta(days=back), now + timedelta(days=7 - back)
        if back == 7:
            said.append(f"today is a {name.title()}; the one before was {last:%Y-%m-%d} and the "
                        f"next is {now + timedelta(days=7):%Y-%m-%d}")  # fmt: skip
        else:
            said.append(
                f"the {name.title()} before today was {last:%Y-%m-%d} and the next is {coming:%Y-%m-%d}"
            )
    for name in dict.fromkeys(m.lower() for m in _MONTH_RE.findall(question or "")):
        month = _MONTHS.index(name)
        if month == now.month:
            said.append(f"{name.title()} is this month, {now:%Y-%m}")
            continue
        ahead = now.year + (month < now.month)
        said.append(
            f"the next {name.title()} is {ahead}-{month:02d} and the last was {ahead - 1}-{month:02d}"
        )
    spans = [] if asks_what_is_usual(question) else spans_named(question, now)
    if not said and not spans:
        return ""
    which = "What is still to come means the next one, what has happened the one before. "
    return f"Dates: {'; '.join(spans + said)}. {which if said else ''}Say the date you used."


#: What fails again and again, which no status says and only a count of the log shows.
_COMES_BACK_RE = re.compile(
    r"\b(?:keep(?:s|ing)?\s+(?:having|getting|failing|breaking)|(?:same|repeat(?:ed|ing|"
    r"edly)?|recurr\w+)\s+(?:\w+\s+){0,2}(?:faults?|problems?|issues?|failures?|jobs?|"
    r"complaints?|defects?|alarms?)|(?:faults?|problems?|issues?|failures?)\s+(?:\w+\s+)"
    r"{0,3}(?:recur\w*|repeat\w*|come\s+back|keep\w*))\b",
    re.IGNORECASE,
)


_USUAL_NOTE = (
    "This asks what is usual, which one day or one night does not show. For a reading use "
    "what_is_usual and say over how many days. For how long or how often jobs, bookings or "
    "outages are, use query_events over the last months. Opening hours and rules are in the "
    "building's description."
)

#: "Where are the fire exits?" was answered with "leave by the nearest one", and with no place.
_WHERE_IS_IT_RE = re.compile(
    r"^\W*(?:(?:and|so|ok(?:ay)?|hi|hello)\W+)*where(?:['\u2019]?s|\s+is|\s+are)\s+(?:the|your|our|all|any)\b",
    re.IGNORECASE,
)
_WHERE_IS_IT_NOTE = (
    "It asks where something is: give the room, the floor or the spot. A text that speaks of the "
    "thing and does not say where it is, is no answer: then begin by saying that the building's "
    "records do not say where it is, and add only what helps to find it."
)


_NOTES: Tuple[Tuple["re.Pattern[str]", str], ...] = (
    (
        re.compile(
            r"\bhow\s+(?:do|can|would|should|could)\s+(?:i|we|they|visitors?|someone)\s+(?:get|go|"
            r"walk)\s+(?:to|from|there|up|down)\b"
            r"|\bdirections\s+(?:to|from)\b|\broute\s+(?:to|from)\b"
            # "The way to the lecture hall", and not "is there a way to reduce the lighting?".
            r"|\bway\s+(?:to|from)\s+(?:(?:the|my|our|your|an?|any|here|there|rooms?|floors?|levels?|"
            r"reception|\d)\b|(?:get|go|walk)\s+(?:to|from|there|here|up|down|in(?:to)?|out)\b|reach\b)"
            # "How far is it from reception to 5.16?" is answered in minutes, which are recorded.
            r"|\bhow\s+far\s+(?:(?:away\s+)?is\s+it\s+(?:from|to|between)\b|(?:away\s+)?is\s+"
            r"(?:the\s+|room\s+|floor\s+)?(?:[\w.-]+\s+){1,3}from\s+(?:here\b|(?:the\s+|my\s+|room\s+)?"
            r"(?:\w+\s+)?(?:\d+\.\d|floors?\b|levels?\b|entrance|reception|lifts?\b|stairs?\b|door)))"
            r"|\bhow\s+(?:long|many\s+minutes)\s+(?:[\w']+\s+){0,5}?(?:walk|get)\s+(?:from|to|up\s+to|"
            r"down\s+to|between)\s+(?:the\s+|room\s+)?(?:\w+\s+)?(?:\d+\.\d|floors?\b|levels?\b|"
            r"entrance|reception|rooms?\b|top\b|roof\b)",
            re.IGNORECASE,
        ),
        "No record here holds the turns of a corridor or a distance in metres. Give the floor, the stairs or lift that "
        "lead to it, and the walking time and step-free route when a register holds them. Never "
        "describe a turn, a side or a landmark that no lookup gives. When the lift on the way is "
        "out of service now, say so and give the way without it.",
    ),
    (
        re.compile(
            r"\bhow\s+many\s+(?:people|staff|employees|students|persons)\s+(?:\w+\s+)?"
            r"(?:work|study|are\s+(?:based|employed)|belong)\b",
            re.IGNORECASE,
        ),
        "This asks how many belong to the building, not how many are counted in it now. When no "
        "record gives that number, say so first. The count of people now may follow, called that "
        "and with its time.",
    ),
    (
        re.compile(
            r"\bwho(?:'s|\u2019s|\s+is|\s+are)\s+(?:the|our|your|on)\s+(?:[\w-]+\s+){0,3}?"
            r"(?:first[\s-]+aiders?|wardens?|marshals?|on\s+(?:call|duty)|duty)\b",
            re.IGNORECASE,
        ),
        "A register that names the role in charge of a function does not name the person on duty. "
        "If no rota is recorded, say so, and give the contact and the place the building "
        "publishes for it.",
    ),
    (
        re.compile(
            r"\b(?:boiling|roasting|sweltering|baking|freezing|arctic|an?\s+(?:oven|sauna|fridge|"
            r"freezer|icebox))\b(?!\s+(?:water|point|tap))",
            re.IGNORECASE,
        ),
        "'Boiling' and 'freezing' are how the person felt, not temperatures of 100 or 0 degrees. "
        "Read the temperature for the time they mean and judge it against the recommended range: "
        "say how warm it was at most, and for how much of the time it was outside the range.",
    ),
    (
        one_sentence.compiled(
            r"\b(?:sav(?:e|ed|ing)s?|cut|cutting|reduc(?:e|ed|ing)|lower(?:ed)?)\b[^.?!]{0,40}\b(?:energy|"
            r"electricity|power|water|gas|money|cost|costs|bills?)\b",
            re.IGNORECASE,
        ),
        "Whether something saved energy is known only from a comparison: the days since it began "
        "beside the same weekdays of the weeks before it (compare, or compare_with_usual). Give "
        "both figures and the difference. If one side has readings for a part only, say so and "
        "draw no conclusion from its total.",
    ),
    (_WHERE_IS_IT_RE, _WHERE_IS_IT_NOTE),
)


#: The cause is asked of something no sensor here records.
#: "How AC cools the room": the cooling tower was said to cool the chilled water further, and the
#: unit to mix water with air.
_HOW_COOLING_WORKS_RE = one_sentence.compiled(
    r"\bhow\s+(?:(?:do(?:es)?|is|are|can)\s+)?(?:the\s+|our\s+|this\s+)?(?:\w+\s+){0,3}?"
    r"(?:a\.?c\.?|air[\s-]*con\w*|cooling|chillers?|hvac|air\s+handling\s+units?|ahus?)\b"
    r"[^.?!]{0,30}\b(?:works?|cools?|operates?|functions?|make\w*|keeps?)\b"
    r"|\bhow\s+(?:is|are|do(?:es)?)\s+(?:the\s+|this\s+|our\s+)?(?:building|rooms?|offices?|floors?|labs?)\s+"
    r"(?:get\s+|kept\s+)?(?:cooled|cool|air[\s-]*conditioned)\b",
    re.IGNORECASE,
)
_NOTHING_MEASURES_IT_RE = re.compile(
    r"^(?=.*\b(?:why|what(?:['’]?s|\s+is)\s+(?:causing|making|wrong|that)|cause|reason)\b)"
    r".*\b(?:flicker\w*|smell\w*|stinks?|odou?rs?|leak\w*|drip\w*|buzz\w*|humming|rattl\w*|"
    r"squeak\w*|bang(?:s|ing)|damp|mould|draught\w*|vibrat\w*)\b",
    re.IGNORECASE | re.DOTALL,
)


def nothing_measures_it(question: str) -> bool:
    """Whether the cause of a flicker, a smell or a leak is asked, which no reading gives."""
    return bool(_NOTHING_MEASURES_IT_RE.search(question or ""))


_VERDICT_IN_LAW_RE = one_sentence.compiled(
    r"\b(?:compl(?:y|ies|iant|iance|ying)|conform\w*)\b(?:[^.?!]|\.(?=\d)){0,40}\b(?:regulations?|"
    r"laws?|legislation|legal(?:ly)?|statut\w+|requirements?)\b"
    r"|\bis\s+(?:the|this|our)\s+(?:building|site)\s+(?:\w+\s+)?(?:compliant|legal)\b",
    re.IGNORECASE,
)

_NOTES += (
    (
        # "What could be left running there?" was answered with the kWh of the floor (BUG-2378).
        one_sentence.compiled(
            r"\bwhat\b[^.?!]{0,40}\b(?:left|still|kept|staying|stays)\s+(?:running|on|switched\s+on)\b"
            r"|\bwhat(?:['\u2019]s|\s+is|\s+could\s+be|\s+might\s+be)\s+(?:using|drawing|eating|burning)\b",
            re.IGNORECASE,
        ),
        "A meter counts what a floor or the building uses and tells no machine apart. Look for "
        "what is recorded of the equipment there: its operating regime, its running hours, its "
        "state. Name only what a row says runs at those hours. When no row says it, begin with "
        "that: nothing recorded says what is left on there. The usual figure may follow.",
    ),
    (
        # "How full does it get?", asked on a Sunday, was answered "0 people" (BUG-2342).
        re.compile(
            r"\bhow\s+(?!far\b|long\b|soon\b|often\b|do\b|does\b|many\s+(?:steps|stairs)\b)[\w-]+\s+(?:do|does|will|"
            r"would|can|could)\s+(?:it|they|that|this|we|(?:the\s+|our\s+)?[\w. -]{2,30}?)\s+(?:\w+ly\s+|ever\s+)?get\b"
            r"(?!\s+(?:to|from|there|here|into|out|a\b|an\b|"
            r"in\b(?!\s+(?:the\s+)?(?:morning|afternoon|evening|summer|winter|spring|autumn|term|week))))",
            re.IGNORECASE,
        ),
        "This asks how far it goes over time, and not how it is now. Read a period: the highest and "
        "when it was, from read_period over the last few weeks, and what is usual at its busiest "
        "hour from what_is_usual. Where a capacity or a limit is recorded, set the figure beside it.",
    ),
    (
        # "Is any inspection overdue because of that?" was answered yes, with six inspections
        # said to be required by an incident that no record joins to them.
        re.compile(
            r"\b(?:because\s+of|due\s+to|as\s+a\s+result\s+of|caused\s+by|explains?|"
            r"(?:what(?:['\u2019]s|\s+is)\s+)?driving)\b",
            re.IGNORECASE,
        ),
        "This asks whether one thing is the reason of another. Say that it is only when a record "
        "or a comparison names the two together. Otherwise give what is recorded of each, and "
        "say that nothing recorded joins them.",
    ),
    (
        # "How old is it?" of a warranty from December 2024 was told as "a little over one year".
        re.compile(r"\bhow\s+old\b|\bwhat\s+age\b", re.IGNORECASE),
        "For an age use 'so_long_ago' in the rows, which is worked out, and say which date it is "
        "counted from: a warranty, a contract or a record may begin later than the thing itself.",
    ),
    (
        # "Is this building compliant with every regulation?" was answered "no", as a verdict in
        # law, from two overdue tests.
        _VERDICT_IN_LAW_RE,
        "The records say what was checked, what is due and what is overdue. They do not say that a "
        "law is met or broken, and neither do you: say first that no record here certifies it. "
        "Then give what is recorded as overdue, defective or missing, as things to put right.",
    ),
    (
        # "Designed to BREEAM Excellent" was given as the certificate itself.
        re.compile(r"\b(?:certificat\w+|certified|accredit\w+)\b", re.IGNORECASE),
        "A standard that something was designed to, a target or a rating aimed at is no "
        "certificate. Say that one is held only when a record names it for the very thing asked "
        "about. Otherwise say first that none is recorded for it, then what is recorded.",
    ),
    (
        # "How many people does floor 4 hold?" was answered "40 people, as counted at 11:54".
        re.compile(
            r"\bhow\s+many\s+(?:people|persons|students|staff|visitors|of\s+us)\s+(?:does|do|can|"
            r"could|will|would|may)\s+(?:[\w.'-]+\s+){0,6}?(?:hold|fit|take|seat|accommodate|sit|"
            r"house)\b|\bhow\s+many\s+(?:people\s+)?(?:can|could|will|would|may)\s+(?:fit|sit|be\s+"
            r"(?:seated|accommodated|allowed))\b",
            re.IGNORECASE,
        ),
        "This asks how many there is room for, not how many are counted there now. Give the "
        "capacity that is recorded. When only some of the rooms have one, give the sum as that of "
        "those rooms and say how many have none. A count of people now is not an answer to it.",
    ),
    (
        _HOW_COOLING_WORKS_RE,
        "How such plant works in general: a chiller makes water cold. A cooling tower, where there "
        "is one, carries the chiller's own heat away to the outside air: it does not cool the "
        "chilled water further. An air handling unit blows air over a coil that the cold water runs "
        "through, so air and water never mix, and ducts bring that air to the rooms. A split or "
        "fan-coil unit does the same in the room itself. Name only plant that this building's "
        "records hold, and say which rooms or floors it serves when they say so.",
    ),
    (
        _NOTHING_MEASURES_IT_RE,
        "No sensor here records a flicker, a smell, a leak or a rattle, so no reading gives its "
        "cause: never offer the number of people, the temperature or another reading as one. Look "
        "for an unfinished work order, an outage or an alarm at that place. If one fits, give it. "
        "If none does, say that nothing recorded explains it, and give whom to report it to.",
    ),
    (
        re.compile(
            r"\b(?:is|are)\s+(?:it|they|the\s+[\w\s-]{2,40}?|this\s+\w+)\s+(?:still\s+)?safe\b"
            r"|\bsafe\s+to\b",
            re.IGNORECASE,
        ),
        "No record can promise that something is safe, so never say that it is. Never say that it "
        "is unsafe either, unless a record says those words: whoever is responsible for safety here "
        "decides that. Say what the records show, each with its date: the last status, an outage, a "
        "fault or an alarm that is open, a check that is overdue, a closure. Say so when the newest "
        "of them is weeks old. If nothing is recorded as wrong, say exactly that, and whom to ask.",
    ),
    (
        _COMES_BACK_RE,
        "What comes back is found by counting, and not in a status: the jobs of each room and "
        "trade in work_order_log, with query_tables. Name the rooms with the most jobs of one "
        "trade, how many, and from when to when. The log gives the trade of a job and not what "
        "was wrong: say so. No other register is needed.",
    ),
    (
        one_sentence.compiled(
            r"\b(?:contractors?|engineers?|suppliers?|who)\b[^.?!]*\bon[\s-]site\b", re.IGNORECASE
        ),
        "A contract in force does not show that anybody is here. Look for permits and planned "
        "services whose own dates fall in the period, and for a closure. If there is none, say "
        "that no record shows who is on site then, and name contractors only as those who would "
        "be called.",
    ),
)


#: "Is that up to date?", "how recent are these figures?": of what was looked up, not of a check.
_HOW_CURRENT_RE = re.compile(
    r"\b(?:is|are|was|were)\s+(?:that|this|it|those|these|they|(?:the|your|this|that|these|those)\s+"
    r"(?:\w+\s+)?(?:data|figures?|numbers?|information|records?|registers?|totals?|list))\s+"
    r"(?:\w+\s+){0,2}(?:up[\s-]to[\s-]date|current|recent|out\s+of\s+date|fresh)\b(?!\s+\w+ly\b)"
    r"|\bhow\s+(?:up[\s-]to[\s-]date|recent|current|fresh)\s+(?:is|are|was|were)\b",
    re.IGNORECASE,
)


def asks_how_current(question: str) -> bool:
    """Whether a question asks how recent the figures or the records are."""
    return bool(_HOW_CURRENT_RE.search(question or ""))


#: "Are the lights being left on?", "which lights are still on at night?"
_LIGHTS_LEFT_ON_RE = one_sentence.compiled(
    r"\blights?\b(?:[^.?!]|\.(?=\d)){0,40}\b(?:left|still|stay(?:s|ing)?|kept|burning)\s+(?:\w+\s+)?on\b"
    r"|\blights?\b(?:[^.?!]|\.(?=\d)){0,30}\bon\s+(?:at\s+night|overnight|all\s+night|when\s+(?:nobody|no\s+one|"
    r"empty|it['\u2019]?s\s+empty))\b"
    r"|\b(?:leav(?:e|es|ing)|left)\s+(?:the\s+|their\s+)?lights?\s+on\b",
    re.IGNORECASE,
)


_NOBODY = (
    r"(?:nobody|no[\s-]one|no\s+people|without\s+(?:people|anyone|anybody)|empty|unoccupied|vacant|"
    r"not\s+(?:in\s+use|occupied|being\s+used)|unused)"
)
#: "Are the lights on in rooms with nobody in them?": two readings of every room at once.
_LIT_AND_EMPTY_RE = one_sentence.compiled(
    rf"\b(?:lights?|lighting|lit)\b[^.?!]{{0,60}}\b{_NOBODY}\b|\b{_NOBODY}\b[^.?!]{{0,40}}\b(?:lights?|"
    r"lighting|lit)\b",
    re.IGNORECASE,
)
_AT_NIGHT_RE = re.compile(
    r"\b(?:night|nights|overnight|usually|often|ever|always)\b", re.IGNORECASE
)
#: Half of the least that is recommended for a desk. A lamp or the sun gives it; dusk does not.
LIT_LUX = 150


#: "Do you turn off the lights when nobody is there?": who switches them, and not which are on.
_WHO_SWITCHES_RE = re.compile(
    r"\b(?:do|does|can|could|will|would)\s+(?:you|it|they|the\s+(?:building|system|lights?|lighting|"
    r"\w+\s+lights?))\s+(?:\w+\s+){0,3}(?:turn|switch|dim|shut|go|power)\w*\b",
    re.IGNORECASE,
)


def asks_for_lit_and_empty(question: str) -> bool:
    """Whether a question asks which rooms have light and nobody in them now."""
    text = question or ""
    return (
        bool(_LIT_AND_EMPTY_RE.search(text))
        and not _AT_NIGHT_RE.search(text)
        and not _WHO_SWITCHES_RE.search(text)
    )


#: "Which rooms have nobody in them but the window open?"
_OPEN_AND_EMPTY_RE = one_sentence.compiled(
    rf"\b(?P<a>windows?|doors?)\b[^.?!]{{0,40}}\bopen(?:ed)?\b[^.?!]{{0,60}}\b{_NOBODY}\b|"
    rf"\b{_NOBODY}\b[^.?!]{{0,60}}\b(?P<b>windows?|doors?)\b[^.?!]{{0,30}}\bopen\b|"
    rf"\b{_NOBODY}\b[^.?!]{{0,60}}\bopen\s+(?P<c>windows?|doors?)\b|"
    rf"\bopen\s+(?P<d>windows?|doors?)\b[^.?!]{{0,60}}\b{_NOBODY}\b",
    re.IGNORECASE,
)


def open_and_empty(question: str) -> str:
    """ "window contact" or "door contact" when rooms with one open and nobody there are asked for."""
    found = _OPEN_AND_EMPTY_RE.search(question or "")
    if not found or _AT_NIGHT_RE.search(question):
        return ""
    return f"{next(g for g in found.groups() if g).lower().rstrip('s')} contact"


def asks_if_lights_stay_on(question: str) -> bool:
    """Whether a question asks if lights are on when they need not be."""
    return bool(_LIGHTS_LEFT_ON_RE.search(question or ""))


_NOTES += (
    (
        _HOW_CURRENT_RE,
        "How current something is, is the date of its newest row or reading beside today's. Give "
        "that date and how long ago it is, and say that nothing later is recorded. That every row "
        "of a period was counted says nothing about it.",
    ),
    (
        _LIT_AND_EMPTY_RE,
        f"No sensor tells whether a lamp is on. A room above {LIT_LUX} lux is lit, by its lamps or by "
        "daylight: say so, with how many rooms are lit and empty now and which they are. A room "
        "with nobody in it for a moment is empty as well.",
    ),
    (
        _LIGHTS_LEFT_ON_RE,
        "A rule or a control that should switch lights off does not show that they are off. Give "
        "the light level late at night beside the level by day, and the rooms where it is highest. "
        "A level well above zero at night means that some light is on there: say that, and that a "
        "reading does not show which light it is or who left it on.",
    ),
    (
        re.compile(r"\b(?:smell(?:s|y|ing)?|odou?rs?|stinks?|stinky)\b", re.IGNORECASE),
        "No sensor here measures a smell. Humidity, CO2 and TVOC may be given as what is measured "
        "near it, called that: they do not show that a smell is there, how strong it is, or where "
        "it is worse.",
    ),
    (
        re.compile(
            r"^\W*(?:(?:ok(?:ay)?|and|so|then|now|please|(?:can|could|would|will)\s+you)\W+)*"
            r"(?:chase|ring|phone|nudge|remind|notify|call|contact|message|e-?mail)\s+"
            r"(?!(?:out|sign|centre|center|point)\b)(?:\w+\s+){0,4}?"
            r"(?:up|for\s+me|them|him|her|us|the\s+\w+|estates|maintenance)\b",
            re.IGNORECASE,
        ),
        "This asks you to get in touch with somebody, which you cannot do. Say that first and "
        "plainly. Then say who is recorded as responsible, and that a report can be logged here "
        "for the building team if that would help.",
    ),
)


#: The form an answer is asked for in, and how it is said to the model.
_ONE_PIECE_RE = re.compile(
    r"\b(?:one|a|1|single|short)[\s-]+(?:single\s+|short\s+)?(?P<of>paragraph|sentence)\b",
    re.IGNORECASE,
)
_IN_BRIEF_RE = re.compile(r"\b(?:briefly|in\s+brief|in\s+short|in\s+a\s+nutshell)\b", re.IGNORECASE)
_AS_TABLE_RE = re.compile(r"\b(?:as|in)\s+a\s+table\b", re.IGNORECASE)
_LIST_OR_TABLE_RE = re.compile(r"(?m)^\s*(?:[-*\u2022|#]|\d+[.)]\s)")


def form_asked(question: str) -> str:
    """The form a question asks its answer to have, in words for the model, or ""."""
    piece = _ONE_PIECE_RE.search(question or "")
    if piece:
        return (
            f"The answer is to be one {piece.group('of').lower()} of running text: no list, no "
            "heading, no table. Choose the three or four facts that matter most."
        )
    if _AS_TABLE_RE.search(question or ""):
        return "The answer is to be a table in Markdown, with one row for each thing."
    if _IN_BRIEF_RE.search(question or ""):
        return "The answer is to be brief: two sentences at most."
    return ""


def not_in_the_form(question: str, answer: str) -> str:
    """What is wrong with the form of an answer that was asked for in one piece, or ""."""
    piece = _ONE_PIECE_RE.search(question or "")
    if not piece:
        return ""
    of, parts = piece.group("of").lower(), len(re.split(r"\n\s*\n", (answer or "").strip()))
    if parts == 1 and not _LIST_OR_TABLE_RE.search(answer or ""):
        return ""
    return f"one {of} was asked for: say the same as one {of} of running text, without a list"


_NOT_SAID_RE = re.compile(r"\b(?:no|not|none|without|unknown)\b|n['\u2019]t\b", re.IGNORECASE)


_NOTES += (
    (
        # "Which rooms weren't used at all?" was answered with every room nobody had booked.
        one_sentence.compiled(
            r"\b(?:rooms?|labs?|laborator(?:y|ies)|offices?|spaces?|areas?|floors?)\b[^.?!]{0,40}\b(?:used|"
            r"unused|occupied|unoccupied|empty|busiest|busy|quietest)\b|\b(?:un)?used\s+(?:rooms?|"
            r"labs?|spaces?)\b|^\W*(?:and\s+)?which\s+(?:ones?\s+)?(?:were|was|are|is|have|has)(?:n['\u2019]t|"
            r"\s+not)?\s+(?:been\s+)?used\b",
            re.IGNORECASE,
        ),
        "Whether a room was used is shown by the people counted in it: rank_places of people for "
        "that period, statistic 'highest', gives the busiest first and says in which rooms nobody "
        "was counted. A booking shows what was planned: a room without one is 'not booked', never "
        "'not used'.",
    ),
    (
        # "What was running that night?" was answered with the electricity of each hour.
        re.compile(
            r"\bwhat(?:['\u2019]s|\s+is|\s+was|\s+were|\s+are)?\s+(?:still\s+|left\s+|all\s+)?(?:running|"
            r"switched\s+on|left\s+on|on)\b(?!\s+(?:the|my|a|an|floor|level|today|show|offer|site|"
            r"[a-z]+day|\d))|\bwhat\s+(?:equipment|plant|machines?)\s+(?:is|was|were|are|ran|runs)\b",
            re.IGNORECASE,
        ),
        "This asks which equipment ran. A meter counts a floor or the building and names no "
        "machine. For that time read what the building records of its machines ('fan state' is the "
        "share of the time the fans were on), give the electricity beside it, and say that "
        "nothing recorded shows which other equipment was on.",
    ),
)


def left_out(question: str, answer: str) -> str:
    """What an answer had to say and did not: a count of now given as the number of staff."""
    if not _NOTES[1][0].search(question or "") or not re.search(r"\d", answer or ""):
        return ""
    if not re.search(
        r"\b(?:now|current(?:ly)?|moment|counted|in\s+the\s+building)\b", answer, re.I
    ):
        return ""  # a number of staff from a record
    if _NOT_SAID_RE.search(answer):
        return ""
    return (
        "it gives the people counted now, and the question is how many belong here. Say first that "
        "no record gives that number, and then the count now, called that"
    )


def asks_the_way(question: str) -> bool:
    """Whether a question asks how to walk to a place."""
    return bool(_NOTES[0][0].search(question or ""))


#: One count for each room and kind of job: more than two in the log is "again".
WHAT_COMES_BACK = (
    "SELECT place, trade, COUNT(*) AS jobs, MIN(started) AS first, MAX(started) AS last "
    "FROM work_order_log GROUP BY place, trade "
    "HAVING COUNT(*) > 2 ORDER BY jobs DESC"
)


_UNWELL_RE = re.compile(
    r"\b(?:feel(?:s|ing)?\s+(?:\w+\s+)?(?:unwell|ill|sick|faint|dizzy|poorly)|(?:is|was|am|i'm|has)\s+"
    r"(?:\w+\s+)?(?:unwell|faint\w*|dizzy|injured|collapsed|unconscious|bleeding|hurt)|"
    r"(?:cut|burn(?:t|ed)?|scald\w*|hurt)\s+(?:my|his|her|their)|chest\s+pains?|panic\s+attack|"
    r"first[\s-]aid(?:er)?)\b",
    re.IGNORECASE,
)


def somebody_is_unwell(question: str) -> bool:
    """Whether a person needs help first. "I feel unwell" was told that the building is closed."""
    return bool(_UNWELL_RE.search(question or "")) and not re.search(
        r"\b(?:room|air|co2|temperature)\b", question, re.IGNORECASE
    )


_WEARS_OUT_RE = re.compile(
    r"\b(?:need(?:s|ing)?\s+(?:to\s+be\s+)?(?:replac\w+|renew\w+)|(?:end\s+of|reach\w*\s+the\s+end\s+"
    r"of)\s+(?:its|their)?\s*life|life\s+expired|worn\s+out|(?:be|get)\s+replaced|"
    r"(?:on|near)\s+(?:its|their)\s+last\s+legs|past\s+(?:its|their)\s+best|(?:its|their)\s+way\s+out)\b",
    re.IGNORECASE,
)


def asks_what_wears_out(question: str) -> bool:
    """Whether a question asks which equipment will have to be replaced."""
    return bool(
        _WEARS_OUT_RE.search(question or "")
        and re.search(r"\b(?:what|which|any|equipment|plant|assets?)\b", question, re.IGNORECASE)
        and not re.search(r"\b(?:batter\w+|filters?|bulbs?|lamps?)\b", question, re.IGNORECASE)
    )


def asks_what_comes_back(question: str) -> bool:
    """Whether a question asks which places have the same trouble again and again."""
    return bool(
        _COMES_BACK_RE.search(question or "")
        and re.search(r"\b(?:which|what|where|any|list|show)\b", question, re.IGNORECASE)
        and not re.search(r"\d|\balarms?\b|\bsensors?\b", question)
    )


_FOR_ITS_SIZE_RE = re.compile(
    r"\bfloors?\b(?=.*(?:\bfor\s+(?:its|their)\s+(?:size|area)|\bper\s+(?:square|sq|m2\b|m\u00b2)|"
    r"\befficien\w+|\benergy\s+intensi\w+))(?!.*\brooms?\b)",
    re.IGNORECASE | re.DOTALL,
)


def asks_floors_for_their_size(question: str) -> bool:
    """Whether a question compares the floors by what they use for their size."""
    return bool(
        _FOR_ITS_SIZE_RE.search(question or "")
        and re.search(r"\b(?:which|what|rank|compare|most|least|best|worst)\b", question, re.I)
        and not re.search(r"\b(?:water|heat\w*|gas|rooms?)\b", question, re.IGNORECASE)
    )


_EMISSIONS_NOTE = (
    "For what was emitted, read the building's electricity for the period with read_period: the "
    "result gives the emissions in kg CO2e, worked out with the building's own carbon factor. A "
    "target register holds what is aimed at and not what was emitted."
)

#: "How much CO2 did the solar arrays avoid?" was told that no factor is on record, and read for
#: the factor the register of targets.
_AVOIDED_NOTE = (
    "For the emissions that the building's own generation avoided, read with read_period what was "
    "generated in the period, once for each array or generator: each result gives its kg CO2e, "
    "worked out with the building's own carbon factor, and that is what it avoided. Call for all "
    "the periods and arrays at once, and say which periods hold no reading."
)
_AVOIDED_RE = re.compile(
    r"\b(?:avoid\w*|sav(?:e[ds]?|ings?)|offset|displace[ds]?)\b(?=.*\b(?:solar|pv|photovoltaics?|panels?|"
    r"arrays?|turbines?|generat\w+)\b)|\b(?:solar|pv|photovoltaics?|panels?|arrays?|turbines?|"
    r"generat\w+)\b(?=.*\b(?:avoid\w*|sav(?:e[ds]?|ings?)|offset|displace[ds]?)\b)",
    re.IGNORECASE | re.DOTALL,
)


def _asks_what_was_emitted(question: str) -> bool:
    from orchestrator.services.utility_cost import asks_for_carbon

    return asks_for_carbon(question) and not re.search(
        r"\b(?:targets?|goals?|polic(?:y|ies)|plans?|strateg\w*|pledge\w*)\b", question, re.I
    )


#: "The next emptying is on 22 September", said on 26 December from a register nobody updated.
#: "The next oldest is from 3 August" is an order of rows, and no date to come.
_NEXT_SAID_RE = re.compile(
    # "An alarm of 11 July, resolved the next day": that day was the day after, and is none to come.
    r"\b(?:next(?!\s+(?:to|day|morning|afternoon|evening|night|(?:old|long|high|low|larg|small|bigg|few|great|warm|cool|cold|hott|near|clos|"
    r"busi|quiet|full|empti|short|cheap|lat|earli)est|most|least|best|worst|readings?|values?|records?|"
    r"entr(?:y|ies)|rows?)\b)|upcoming|will\s+be|"
    r"is\s+due|are\s+due)\b",
    re.I,
)
#: "Nothing is due now": no date is given as one to come (BUG-2364).
_NONE_IS_DUE_RE = re.compile(
    r"\b(?:nothing|none|no(?:\s+[\w-]+){1,3})\s+(?:(?:of\s+\w+\s+)?(?:is|are))\s+(?:currently\s+)?due\b",
    re.IGNORECASE,
)
_SAID_GONE_RE = re.compile(
    r"\b(?:overdue|passed|past|was\s+due|were\s+due|missed|late|out\s+of\s+date|not\s+been\s+updated|"
    r"already|gone\s+by|ago)\b",
    re.IGNORECASE,
)


#: What is asked for is a time to come: "when is it next due?", "is anything coming up?"
_WHAT_COMES_RE = re.compile(
    r"\b(?:when|next|due|upcoming|coming|scheduled|planned|will|until|till|soon|still\s+to|overdue|"
    r"late|expir\w*|run(?:s|ning)?\s+out|ends?)\b",
    re.IGNORECASE,
)


def asks_what_comes(question: str) -> bool:
    """Whether a question asks for a day to come, so that one gone by is not its answer."""
    return bool(_WHAT_COMES_RE.search(question or ""))


def asks_for_a_verdict_in_law(question: str) -> bool:
    """Whether a question asks if the law or a regulation is met."""
    return bool(_VERDICT_IN_LAW_RE.search(question or ""))


def said_gone(text: str) -> bool:
    """Whether a text already says that a date is behind us."""
    return bool(_SAID_GONE_RE.search(text or ""))


def next_is_gone(answer: str, dates: Iterable[str], today: str) -> str:
    """Dates an answer gives as still to come that are all behind us, in words, or ""."""
    answer = _NONE_IS_DUE_RE.sub(" ", answer or "")
    said = _NEXT_SAID_RE.search(answer)
    # Up to the end of the paragraph that says 'next': "other bins are overdue" further
    # down says nothing of the seven listed as the next ones.
    until = re.search(r"\n\s*\n", (answer or "")[said.end() :]) if said else None
    first = (answer or "")[: said.end() + until.start()] if until else answer or ""
    if not said or _SAID_GONE_RE.search(first):
        return ""
    held = sorted(dates)
    if not held or held[-1] >= today:
        return ""
    return _dates_gone(held[-1], today)


def _dates_gone(latest: str, today: str) -> str:
    return (
        f"it gives {latest} and earlier as dates still to come, and today is {today}. Say that "
        "these dates have passed and that the record shows nothing later, and give what the "
        "record says of how often it is done, if it says it"
    )


#: "I need CO2 data for a paper" was looked up as the CO2 of the paper that is recycled here.
_FOR_A_PIECE_OF_WORK_RE = re.compile(
    r"\bfor\s+(?:a|an|my|our|the|this|his|her|their)\s+(?:[\w-]+\s+){0,2}?(?:paper|thesis|dissertation|"
    r"report|project|study|assignment|coursework|essay|article|presentation|talk|meeting|class|"
    r"seminar|lecture|board|slides?)\b(?!\s+(?:rooms?|spaces?|areas?|suites?|theatres?|halls?|"
    r"recycling|towels?|bins?|stock))",
    re.IGNORECASE,
)


def what_it_is_for(question: str) -> str:
    """The words that say what an answer is wanted for, as a note to the model, or ""."""
    said = _FOR_A_PIECE_OF_WORK_RE.search(question or "")
    if not said:
        return ""
    return (
        f"'{said.group(0)}' says what the person wants the answer for. It names no place and "
        "nothing in the building: do not look it up. Look up what they need for it."
    )


def quiet_of_people(question: str, quantity: str) -> str:
    """ "When does it get quiet?", after a look at the people counted, is about them, or ""."""
    if not re.search(r"people|occup", quantity or "", re.IGNORECASE):
        return ""
    if not re.search(r"\bquiet(?:er|est|ens?)?\b", question or "", re.IGNORECASE):
        return ""
    if re.search(r"\b(?:noise|noisy|sound|loud|decibels?|dB)\b", question or "", re.IGNORECASE):
        return ""
    return (
        "The turn before was about how many people there are, so 'quiet' here means few people. "
        "Look up people and not noise, and give the hours when the fewest are counted."
    )


def cautions(question: str) -> str:
    """What the answer to a question of this shape must not claim, or ""."""
    switched = bool(_WHO_SWITCHES_RE.search(question or ""))
    said = [
        text
        for shape, text in _NOTES
        if shape.search(question or "") and not (switched and shape is _LIT_AND_EMPTY_RE)
    ]
    floor = floor_in_short(question)
    said += [f"The floor the question names is floor {floor}."] if floor is not None else []
    said += [what_it_is_for(question)] if what_it_is_for(question) else []
    said += [_USUAL_NOTE] if asks_what_is_usual(question) else []
    if _asks_what_was_emitted(question or ""):
        said.append(_AVOIDED_NOTE if _AVOIDED_RE.search(question) else _EMISSIONS_NOTE)
    return "\n\n".join(said)


#: "What's running at night?", "is anything left on overnight?"
_RUNS_AT_NIGHT_RE = one_sentence.compiled(
    r"\b(?:what(?:['\u2019]?s|\s+is|\s+are|\s+(?:equipment|plant|machines?|systems?)(?:\s+is|\s+are|\s+stays?)?)|"
    r"(?:is|are)\s+(?:there\s+)?(?:any\s?thing|something|any\s+(?:equipment|plant|machines?|systems?)))\s+"
    r"(?:still\s+|always\s+|being\s+|left\s+|kept\s+)*(?:running|runs?|on|switched\s+on|using\s+(?:power|"
    r"electricity|energy))\b[^.?!]{0,30}\b(?:at\s+night|overnight|(?:during|through)\s+the\s+night|every\s+"
    r"night|out\s+of\s+hours|after\s+hours|when\s+(?:we|it|the\s+building)(?:['\u2019]re|['\u2019]s|\s+are|\s+is)\s+"
    r"(?:closed|shut|empty))\b",
    re.IGNORECASE,
)


#: "What uses the most energy when the building is empty?"
_USES_MOST_AT_NIGHT_RE = one_sentence.compiled(
    r"\b(?:what|which\s+(?:equipment|plant|machines?|systems?|things?|devices?))\s+(?:\w+\s+)?"
    r"(?:uses?|using|consumes?|consuming|draws?|drawing|takes?|taking)\s+(?:up\s+)?(?:the\s+)?"
    r"(?:most|so\s+much|all\s+(?:the|that|this))\b[^.?!]{0,40}\b(?:at\s+night|overnight|out\s+of\s+hours|"
    r"after\s+hours|(?:when|while)\s+(?:(?:we|it|the\s+building)(?:['\u2019]re|['\u2019]s|\s+are|\s+is)\s+)?"
    r"(?:closed|shut|empty|unoccupied)|(?:when|while)\s+(?:nobody|no\s?-?\s?one))\b",
    re.IGNORECASE,
)


#: "What happens to the building's energy use overnight?" was answered with a month of closed hours
#: and the holiday it was asked in.
_USE_AT_NIGHT_RE = one_sentence.compiled(
    r"\b(?:what\s+happens\s+(?:to|with)|how\s+(?:does|do|is|are))\b[^.?!]{0,50}\b(?:energy|electricity|"
    r"power)\b[^.?!]{0,40}\b(?:overnight|at\s+night|(?:during|through)\s+the\s+night|every\s+night)\b",
    re.IGNORECASE,
)


def asks_what_runs_at_night(question: str) -> bool:
    """Whether the question is what is left running, or uses most, when nobody is in."""
    said = question or ""
    return any(
        shape.search(said)
        for shape in (_RUNS_AT_NIGHT_RE, _USES_MOST_AT_NIGHT_RE, _USE_AT_NIGHT_RE)
    )
