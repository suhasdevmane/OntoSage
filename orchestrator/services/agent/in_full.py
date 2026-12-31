# -*- coding: utf-8 -*-
"""A follow-up said in full, before anything is looked up for it.

"Is there another one close by?", after a toilet was reported out of order, was answered with the
next planned closure of the building. "Which are still open?", after the accidents, with one of
six. "How much of it gets recycled?", with how full the bins are. On three sets of conversations
nobody had prepared for, under half of the turns were good, and most of the bad ones were short
follow-ups: the model had to work out what "it" is and choose a lookup in one step, and every
lookup made before it is asked (the known shapes, the search by meaning) saw the few words alone.

The pipeline has always rewritten such a turn for its lanes, but after the loop had looked. Here
the loop gets the same help first. The words in full are used to look things up and are shown to
the model beside the words as typed; they never replace them, so a wrong reading can be seen.

Whatever goes wrong here, the turn goes on with the words as typed.
"""

from __future__ import annotations

import asyncio
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from shared.utils import get_logger

logger = get_logger(__name__)

#: Seconds this may take. A turn is slower by at most this much when the gateway is busy.
_TIME_LIMIT_S = 12.0
#: How much of the answers before is shown. A list is picked from by its place or its words.
_LAST_ANSWER = 1400
_ANSWER_BEFORE = 300
_TURNS = 3

#: Words that stand for something said before. A message of a few words may leave its subject out
#: and hold none of them ("which floor was coldest").
_LEANS_RE = re.compile(
    r"\b(?:it|its|that|those|these|they|them|their|one|ones|another|others?|same|either|neither|"
    r"latter|former|else|then|instead|enough|"
    r"this(?!\s+(?:morning|afternoon|evening|week|weekend|month|term|quarter|year|building)\b)|"
    r"(?<!is\s)(?<!are\s)(?<!was\s)(?<!were\s)there(?!\s+(?:is|are|was|were|any)\b))\b",
    re.IGNORECASE,
)
_FEW_WORDS = 9
#: Words that join a message to the turn before it.
_GOES_ON_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|right|well|yes|no)\W+)?(?:and|but|so|also|what\s+about|how\s+about|what\s+if)\b",
    re.IGNORECASE,
)
#: Asked of the assistant's own answer or work, where the words as typed say it all.
_OF_THE_ANSWER_RE = re.compile(
    r"^\W*(?:thanks?|thank\s+you|ok(?:ay)?|great|cheers|yes|no|hi|hello|bye)\b\W*$"
    r"|\bhow\s+do\s+you\s+know\b|\bare\s+you\s+(?:sure|certain)\b|\bhow\s+(?:sure|certain)\b"
    # "Is anything late from last month?", after the bookings of today, became "late bookings".
    r"|^\W*(?:is|are)\s+(?:there\s+)?(?:anything|something)\s+(?:\w+\s+){0,2}?(?:late|overdue|due|"
    r"behind)\b(?!.*\b(?:there|it|that|those|them|these)\b)",
    re.IGNORECASE,
)

#: The wording of the pipeline's own rewriter (``dialogue_agent.rewrite_to_standalone``). Read
#: side by side on 66 follow-ups, it left about 5 wrong or half said and one written for this step
#: about 17 ("why that building?", "is the coldest floor unusual for the building?"), and it was
#: the faster one (3 s against 4 s; at worst 8 s against 20 s).
_ASK = (
    "You rewrite a user's latest message into a fully self-contained question for a "
    "smart-building assistant.\n\nConversation so far:\n{turns}\n\n"
    'Latest user message: "{question}"\n\n'
    "Rewrite the latest message so it can be understood with NO prior context. Resolve "
    'references such as "there", "that", "it", "those", "the same", "again" to the concrete '
    "entity (room, floor, zone, sensor, system, or time period) mentioned earlier. When the last "
    'answer picked out one of many (the quietest room, the oldest job), "it" and "in there" are '
    "that one, the first it named, and never the whole building. Preserve the "
    "user's intent and any NEW details they added. Keep time expressions exactly as the "
    'conversation wrote them ("today", "yesterday", "last week", "this morning"): never turn them '
    "into calendar dates and never add a year. If the message is already self-contained, return "
    "it unchanged. Return ONLY the rewritten question - no quotes, labels, or explanation."
)

#: "What about the emergency exits?": the question before it, asked of another thing.
_OF_ANOTHER_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|right|well|and|but|so|then)\W+){0,2}(?:what|how)\s+about\s+"
    r"(?P<of>[^?!.;]{3,80}?)(?:\s+(?:then|too|though|as\s+well))?\s*[?.!]*\s*$",
    re.IGNORECASE,
)
#: Asked for a message of that form only. The wording above gave one in three of them back as they
#: were typed, and "What about the emergency exits?", after whether doors can be locked from one
#: place, was answered with where an exit is (28 December 2026).
_ASK_OF_ANOTHER = (
    "In a conversation with a smart-building assistant the user asked:\n{asked}\n\n"
    'They now say: "{question}"\n\n'
    "They want to know the same about {of}. Write the question they mean in full: the last "
    "question above, with {of} in place of what it was about, changed only so far that it makes "
    "sense for {of}. Say what 'it' or 'that' stands for. Return ONLY that question."
)

Generate = Callable[[str], Awaitable[str]]


def on() -> bool:
    """Whether follow-ups are read in full (``AGENT_FOLLOW_UPS_IN_FULL``)."""
    from shared.config import settings

    return bool(getattr(settings, "AGENT_FOLLOW_UPS_IN_FULL", False))


#: "And what's due this week?": all that is, and not only what the turn before was about. Said in
#: full it became "what cleaning tasks are due this week?", and the rest was left out.
_NOTHING_BEFORE_IT_RE = re.compile(
    r"^\W*(?:(?:and|also|ok(?:ay)?|so|right|now)\W+)*what(?:['\u2019]?s|\s+is|\s+else\s+is)\s+(?:due|coming\s+up|"
    r"planned|scheduled|overdue)\s+(?:today|tomorrow|(?:this|next)\s+(?:week|month)|soon)\W*$",
    re.IGNORECASE,
)


def leans(question: str, history: Sequence[Dict[str, Any]]) -> bool:
    """Whether a message may need the turns before it to be understood."""
    text = (question or "").strip()
    if not text or not any(t.get("role") == "user" for t in history):
        return False
    if _OF_THE_ANSWER_RE.search(text):
        return False
    few = len(text.split()) <= _FEW_WORDS
    return few or bool(_LEANS_RE.search(text) or _GOES_ON_RE.search(text))


def _plain(text: Any) -> str:
    """Text with one kind of space, hyphen and quote, as models write several."""
    out = re.sub(r"[\u00a0\u2000-\u200b\u202f]", " ", str(text or ""))
    out = re.sub(r"[\u2010-\u2014]", "-", out)
    return " ".join(out.replace("\u2019", "'").replace("\u2018", "'").split())


#: Numbers said in words, as people say them. "The second floor" said in full as "floor 2" names
#: the same floor, and was thrown away as a number nobody had given.
_IN_WORDS = {
    word: str(n)
    for n, words in enumerate(
        (
            ("ground", "zero"),
            ("one", "first"),
            ("two", "second", "both", "twice"),
            ("three", "third"),
            ("four", "fourth"),
            ("five", "fifth"),
            ("six", "sixth"),
            ("seven", "seventh"),
            ("eight", "eighth"),
            ("nine", "ninth"),
            ("ten", "tenth"),
        )
    )
    for word in words
}


def _numbers(text: str) -> set:
    return set(re.findall(r"\d+(?:\.\d+)*", _plain(text)))


def _numbers_told(text: str) -> set:
    """The numbers in a text, those said in words among them."""
    words = re.findall(r"[a-z]+", _plain(text).lower())
    return _numbers(text) | {_IN_WORDS[w] for w in words if w in _IN_WORDS}


#: "The biggest one": which of them that is, only their fields can say.
THE_MOST_ONE_RE = re.compile(
    r"\b(?:biggest|largest|smallest|most\s+(?:expensive|valuable|important|costly)|cheapest|dearest|"
    r"costliest|priciest|best|worst)\s+(?:ones?\b|of\s+(?:them|those|these)\b)",
    re.IGNORECASE,
)


def usable(question: str, full: str, history: Sequence[Dict[str, Any]]) -> str:
    """The message in full, or "" when it says what nobody said or is no message at all."""
    said = _plain(full).strip("\"'` ")
    said = re.sub(r"^(?:last\s+)?message\s*:\s*", "", said, flags=re.IGNORECASE)
    if not said or len(said) > 60 + 3 * max(len(question), 80):
        return ""
    if said.rstrip("?.! ").lower() == _plain(question).rstrip("?.! ").lower():
        return ""
    told = " ".join([question, *(str(t.get("content") or "") for t in history)])
    if not _numbers(said) <= _numbers_told(told):
        return ""  # a year, a room or a limit that stands nowhere in the conversation
    if not _numbers(question) <= _numbers_told(said):
        return ""  # the room the person named was changed for another
    if THE_MOST_ONE_RE.search(question) and not _numbers(said) <= _numbers_told(question):
        # "The supplier for the biggest one" became that of a contract the model had chosen, of
        # eight whose size no record holds (BUG-2391).
        return ""
    return said


_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_A_TIME = (
    rf"(?:\d{{4}}-\d\d-\d\d|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}(?:\s+\d{{4}})?|"
    rf"{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?|\d{{1,2}}(?::\d\d)?\s*[ap]\.?m\b|"
    rf"\d{{1,2}}:\d\d|\b(?:last|this|next|past)\s+(?:night|week|weekend|month|morning|afternoon|evening|"
    rf"year|{_DAY})\b|\b(?:yesterday|today|tonight|tomorrow|now|{_DAY})\b|\bat\s+the\s+moment\b)"
)
_WHEN_RE = re.compile(_A_TIME, re.IGNORECASE)
_THE_PERIOD_RE = re.compile(
    rf"(?:\b(?:on|from|between|at|during|over|in)\s+)?{_A_TIME}(?:.{{0,14}}?{_A_TIME})*",
    re.IGNORECASE,
)
#: "Wrong room, it's Room 2.14 I need": the question before stands, but for the place.
_PUTS_RIGHT_RE = re.compile(
    r"\bwrong\s+(?:room|place|floor|one|lab|office)\b|\bi\s+(?:meant?|should\s+have\s+said)\b|"
    r"\bnot\s+(?:that|the|room)\b|\binstead\b|\brather\s+than\b|\bmake\s+(?:that|it)\b",
    re.IGNORECASE,
)


def with_its_period(question: str, full: str, history: Sequence[Dict[str, Any]]) -> str:
    """A question put right, with the time of the question before it when that was left out.

    "Wrong room, it's RM166 I need", after an average on 9 August from ten to eleven, was said in
    full without the day, and the reading of this minute was given.
    """
    if not full or not _PUTS_RIGHT_RE.search(question):
        return full
    if _WHEN_RE.search(question) or _WHEN_RE.search(full):
        return full
    for turn in reversed([t for t in history if t.get("role") == "user"][-_TURNS:]):
        period = _THE_PERIOD_RE.search(_plain(turn.get("content")))
        if period:
            return f"{full.rstrip(' ?.!')}, {period.group(0).strip()}?"
    return full


#: "Same comparison for the week before", "the same figures for October".
_SAME_AGAIN_RE = re.compile(
    r"\b(?:the\s+)?same\s+(?P<what>comparison|thing|question|figures?|numbers?|breakdown|split|check|"
    r"calculation|analysis)\b(?:.*?\b(?:for|in|on|over|of)\s+(?P<when>(?:the\s+)?.+?))?[?.!\s]*$",
    re.IGNORECASE,
)
_SETS_BESIDE_RE = re.compile(
    r"\b(?:compar\w+|versus|vs|than|against|differ\w*|rather|between)\b", re.IGNORECASE
)
_SPAN = r"(?:hour|day|week|weekend|month|quarter|term|year)"
_THE_ONE_BEFORE_RE = re.compile(
    rf"^(?:the\s+)?(?:(?P<a>{_SPAN})\s+before(?:\s+(?:that|it))?|(?:previous|preceding)\s+(?P<b>{_SPAN}))$",
    re.IGNORECASE,
)


def the_same_again(question: str, full: str, history: Sequence[Dict[str, Any]]) -> str:
    """ "The same comparison for another period", as the question it repeats with that period.

    "Same comparison for the week before", two questions after the comparison, was said in full as
    "Same comparison for the week before last week", and no lookup knew what to compare (BUG-2353).
    """
    again = _SAME_AGAIN_RE.search(_plain(full)) or _SAME_AGAIN_RE.search(_plain(question))
    if not again or not again.group("when"):
        return full
    when = again.group("when").strip()
    asked = [_plain(t.get("content")) for t in history if t.get("role") == "user"]
    asked = [a for a in asked if _THE_PERIOD_RE.search(a) and not _SAME_AGAIN_RE.search(a)]
    if again.group("what").lower() == "comparison":
        asked = [a for a in asked if _SETS_BESIDE_RE.search(a)]
    if not asked:
        return full
    before = _THE_PERIOD_RE.search(asked[-1])
    earlier = _THE_ONE_BEFORE_RE.match(when)
    if earlier:
        span = (earlier.group("a") or earlier.group("b")).lower()
        first = re.sub(r"^(?:on|in|over|during|from|at)\s+", "", before.group(0), flags=re.I)
        if span not in first.lower() and not (span == "day" and "day" in first.lower()):
            return full  # "the month before", after a week, is a month nobody has named
        when = f"the {span} before {first}"
    elif not (_WHEN_RE.search(when) or re.search(rf"\b(?:{_MONTH}|{_SPAN})\b", when, re.I)):
        return full  # "the same for floor 3" changes the place, and the model says that well
    elif re.match(rf"{_MONTH}\b", when, re.I) and not re.match(
        r"(?:in|on|over)\s", before[0], re.I
    ):
        when = f"in {when}"
    return f"{asked[-1][: before.start()]}{when}{asked[-1][before.end():]}"


#: "Show me a chart of that whole week", after the 16th of December.
_THAT_SPAN_RE = re.compile(
    r"\b(?:(?P<by>for|in|on|over|during|of)\s+)?(?:that|the\s+same)\s+(?:whole\s+|entire\s+|full\s+)?"
    r"(?P<span>week|month)\b(?!\s+(?:before|after|later|earlier))",
    re.IGNORECASE,
)
#: A month as people write it, and no word that only begins like one ("maybe 4").
_MONTH_NAME = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_ONE_DAY_RE = re.compile(
    rf"\b(?P<y1>\d{{4}})-(?P<m1>\d\d)-(?P<d1>\d\d)|"
    rf"\b(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<m2>{_MONTH_NAME})\b\.?(?:,?\s+(?P<y2>\d{{4}}))?|"
    rf"\b(?P<m3>{_MONTH_NAME})\s+(?P<d3>\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(?P<y3>\d{{4}}))?",
    re.IGNORECASE,
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _days_in(text: Any, today: date) -> List[date]:
    """The days a text names by their date; one without a year is the one nearest to today."""
    out: List[date] = []
    for m in _ONE_DAY_RE.finditer(_plain(text)):
        month = m["m1"] or m["m2"] or m["m3"]
        number = int(month) if month.isdigit() else _MONTHS.index(month[:3].lower()) + 1
        year = m["y1"] or m["y2"] or m["y3"]
        years = [int(year)] if year else [today.year - 1, today.year, today.year + 1]
        days = []
        for y in years:
            try:
                days.append(date(y, number, int(m["d1"] or m["d2"] or m["d3"])))
            except ValueError:
                continue  # the 31st of a month of thirty days
        if days:
            out.append(min(days, key=lambda d: abs((d - today).days)))
    return out


def that_span(question: str, full: str, history: Sequence[Dict[str, Any]], today: date) -> str:
    """ "That week" with its dates, when the turns before name one day of it.

    After a temperature on 16 December, "a chart of its temperature that whole week" was drawn of
    the last seven days: said in full it was still "that whole week", and nothing told the model
    which. The days a person has named count first, then those of the answer to them. With days of
    two weeks in one of them it is not known which is meant, and nothing is changed.
    """
    said = _THAT_SPAN_RE.search(_plain(question))
    if not said or _days_in(question, today):
        return full
    text = _plain(full) or _plain(question)
    here = _THAT_SPAN_RE.search(text)
    if not here:
        return full  # the model has said which already
    week = said["span"].lower() == "week"
    turns = [t for t in history if t.get("role") in ("user", "assistant")]
    ordered: List[Dict[str, Any]] = []
    for i in range(len(turns) - 1, -1, -1):  # each question before its answer, the newest first
        if turns[i]["role"] == "user":
            ordered += [turns[i], *(t for t in turns[i + 1 : i + 2] if t["role"] == "assistant")]
    for turn in ordered[: 2 * _TURNS]:
        days = _days_in(turn.get("content"), today)
        if not days:
            continue
        first = {d - timedelta(days=d.weekday()) if week else d.replace(day=1) for d in days}
        if len(first) > 1:
            return full
        start = first.pop()
        if week:
            end = start + timedelta(days=6)
            when = f"from {start:%A} {start.day} {start:%B %Y} to {end:%A} {end.day} {end:%B %Y}"
        else:
            when = f"in {start:%B %Y}"
        return f"{text[: here.start()]}{when}{text[here.end():]}"
    return full


def _today() -> date:
    """The day it is in the building."""
    from shared.config import settings

    try:
        return datetime.now(ZoneInfo(settings.BUILDING_TIMEZONE)).date()
    except (KeyError, ValueError, OSError):  # an unknown timezone is reported elsewhere
        return datetime.now(timezone.utc).date()


def _turns(history: Sequence[Dict[str, Any]]) -> str:
    """The last few turns, the newest answer at more length than those before it."""
    kept = list(history)[-2 * _TURNS :]
    answers = [i for i, t in enumerate(kept) if t.get("role") == "assistant"]
    lines = []
    for i, turn in enumerate(kept):
        text = _plain(turn.get("content"))
        if turn.get("role") == "user":
            lines.append(f"User: {text[:400]}")
        else:
            most = _LAST_ANSWER if answers and i == answers[-1] else _ANSWER_BEFORE
            lines.append(f"Assistant: {text[:most]}")
    return "\n".join(lines)


async def _by_the_model(prompt: str) -> str:
    from orchestrator.llm_manager import TaskType, llm_manager

    return str(await llm_manager.generate(prompt, task_type=TaskType.REWRITE) or "")


async def _of_another(question: str, history: Sequence[Dict[str, Any]], generate: Generate) -> str:
    """ "What about X?" as the question before it asked of X, or "" for any other message."""
    form = _OF_ANOTHER_RE.match(_plain(question))
    asked = [_plain(t.get("content"))[:300] for t in history if t.get("role") == "user"]
    if not form or not asked:
        return ""
    lines = "\n".join(f"- {a}" for a in asked[-2:])
    prompt = _ASK_OF_ANOTHER.format(asked=lines, question=_plain(question), of=form.group("of"))
    try:
        return str(await asyncio.wait_for(generate(prompt), timeout=_TIME_LIMIT_S) or "")
    except Exception as exc:
        logger.warning(f"[agent.in_full] not asked of another: {type(exc).__name__}")
        return ""


#: "Why is that?", "who do I ask then?", "how do you know?": of the answer before, whatever it was.
_ASIDE_RE = re.compile(
    r"^\W*(?:(?:and|but|ok(?:ay)?|so|right|well)\W+)*(?:why\b.{0,40}|how\s+come\b.{0,40}|"
    r"who\s+(?:do|should|can|would)\s+(?:i|we)\s+(?:ask|contact|call|tell|speak|talk)\b.{0,30}|"
    r"(?:are\s+you\s+sure|how\s+(?:do\s+you\s+know|sure\s+are\s+you)|thanks?|thank\s+you)\b.{0,30})$",
    re.IGNORECASE,
)


#: "It's half past nine at night.", after who can let somebody in: the hour belongs to that
#: question. Said in full by the model it was "what is the status at half past nine at night?".
_IT_IS_THEN_RE = re.compile(
    r"^\W*(?:(?:and|but|well|oh)\W+)?it(?:['\u2019]?s|\s+is)\s+(?:(?:now|already|only|just|nearly|almost|"
    r"about|gone|past|after|before|a|the)\s+)*(?:(?:half|quarter)\s+(?:past|to)\s+\w+|\w+\s+o['\u2019]?clock|"
    r"\d{1,2}(?:[:.]\d\d)?\s*(?:am|pm)|\d{1,2}:\d\d|midnight|midday|noon|late|night|evening|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|weekend|bank\s+holiday|holidays?)"
    r"(?:\s+(?:at\s+night|in\s+the\s+\w+|now|today|tonight|already|on\s+an?\s+\w+|\w+day|night|evening|"
    r"morning|afternoon)){0,2}\W*$",
    re.IGNORECASE,
)
#: "Add how it compares with a normal week.", to a summary: the summary again, with that in it. By
#: itself it was read for this week, and the summary was of the last.
_ADD_TO_IT_RE = re.compile(
    r"^\W*(?:(?:please|now|and|can\s+you|could\s+you|also)\W+)*(?:add|include|put\s+in|mention)\s+(?:in\s+|also\s+)?"
    r"(?P<what>(?:how|what|why|when|which|who|the|a\s+(?:line|sentence|note|comparison))\b.{4,120}?)\W*$",
    re.IGNORECASE,
)
_WRITTEN_RE = re.compile(
    r"\b(?:summar\w+|report|overview|brief\w*|write|draft|email|e-mail|note\s+(?:for|to)|paragraph|"
    r"describe|explain|list)\b",
    re.IGNORECASE,
)
#: Asked of the form of the answer before it: the question it is about stands further back.
_OF_THE_FORM_RE = re.compile(
    r"^\W*(?:(?:please|now|and|can\s+you|could\s+you)\W+)*(?:(?:make|keep|say|put|write|give\s+me|cut|do)\s+"
    r"(?:it|that|this)|shorten|simplify|rephrase|reword|translate)\b.{0,60}$|"
    r"^\W*(?:shorter|simpler|longer|again)\b.{0,30}$",
    re.IGNORECASE,
)


#: "Does the first one have a screen?", after a list of rooms: asked to say it in full the model
#: took the second (31 December 2026).
_NTH = {"first": 0, "top": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1}
_NTH_RE = re.compile(
    rf"\bthe\s+(?P<nth>{'|'.join(_NTH)})\s+(?:one|of\s+(?:those|them|these)|on\s+(?:the|your)\s+list)\b",
    re.IGNORECASE,
)
_A_LINE_OF_A_LIST_RE = re.compile(r"^\s*(?:[-*\u2022]|\d{1,2}[.)])\s+(?P<text>\S.*)$", re.MULTILINE)
_LONGEST_NAME = 60


def _name_of(line: str) -> str:
    """The name a line of a list begins with, without what is told of it; "" when it has none."""
    text = _plain(re.sub(r"[*_`]", "", line))
    name = re.split(r"\s+-\s+|\s*[:(;]|,\s|\.\s", text, maxsplit=1)[0].strip(" .")
    return name if 0 < len(name) <= _LONGEST_NAME else ""


def of_the_list(question: str, history: Sequence[Dict[str, Any]]) -> str:
    """The message with "the first one" as the name that stands first in the list before it."""
    asked = _NTH_RE.search(question or "")
    told = [str(t.get("content") or "") for t in history if t.get("role") == "assistant"]
    if not asked or not told:
        return ""
    names = [_name_of(m.group("text")) for m in _A_LINE_OF_A_LIST_RE.finditer(told[-1])]
    at = _NTH[asked.group("nth").lower()]
    if len(names) < 2 or not all(names) or len(set(names)) != len(names) or at >= len(names):
        return ""
    full = _plain(question[: asked.start()] + names[at] + question[asked.end() :])
    return "" if _LEANS_RE.search(full.replace(names[at], " ")) else full


def joined(question: str, history: Sequence[Dict[str, Any]]) -> str:
    """The question before, with what this message adds to it, or "" when it adds nothing."""
    asked = [_plain(t.get("content")) for t in history if t.get("role") == "user"]
    text = _plain(question)
    if not asked or not text:
        return ""
    if _IT_IS_THEN_RE.match(text):
        return f"{asked[-1]} {text}"[:400]
    more = _ADD_TO_IT_RE.match(text)
    if not more:
        return ""
    while len(asked) > 1 and _OF_THE_FORM_RE.match(asked[-1]):
        asked.pop()
    if not _WRITTEN_RE.search(asked[-1]):
        return ""
    return f"{asked[-1].rstrip(' .?!')}, and say {more.group('what')}."[:400]


def of_another_time(question: str, history: Sequence[Dict[str, Any]]) -> Sequence[Dict[str, Any]]:
    """The turns that "what about last week?" goes on from: not the "why is that?" between them.

    After how many people are in the meeting room, upstairs, and why, it was said in full as "why
    was that upstairs last week?", and an outage of the network was the answer.
    """
    form = _OF_ANOTHER_RE.match(_plain(question))
    if not form or not _THE_PERIOD_RE.fullmatch(form.group("of").strip()):
        return history
    kept = list(history)
    while True:
        last = next((i for i in range(len(kept) - 1, -1, -1) if kept[i].get("role") == "user"), -1)
        earlier = any(t.get("role") == "user" for t in kept[: max(last, 0)])
        if not earlier or not _ASIDE_RE.match(_plain(kept[last].get("content"))):
            return kept
        kept = kept[:last]


async def read(
    question: str,
    history: Sequence[Dict[str, Any]],
    generate: Optional[Generate] = None,
) -> str:
    """The message in full, or "" when it stands by itself or could not be read."""
    if not on() or not leans(question, history) or _NOTHING_BEFORE_IT_RE.match(question or ""):
        return ""
    with_it = joined(question, history) or of_the_list(question, history)
    if with_it:
        logger.info(f"[agent.in_full] {question!r} -> {with_it!r} (joined)")
        return with_it
    history = of_another_time(question, history)
    prompt = _ASK.format(turns=_turns(history), question=_plain(question))
    try:
        said = await asyncio.wait_for((generate or _by_the_model)(prompt), timeout=_TIME_LIMIT_S)
    except Exception as exc:  # a help, never a reason to fail a turn
        logger.warning(f"[agent.in_full] not read: {type(exc).__name__}: {str(exc)[:120]}")
        return ""
    if not usable(question, said, history) or _OF_ANOTHER_RE.match(_plain(said)):
        said = await _of_another(question, history, generate or _by_the_model) or said
    full = with_its_period(question, usable(question, said, history), history)
    full = the_same_again(question, full, history)
    full = that_span(question, full, history, _today())
    refused = "" if full else f" (the model said {_plain(said)[:160]!r})"
    logger.info(f"[agent.in_full] {question!r} -> {full or 'as typed'!r}{refused}")
    return full


def in_words(full: str) -> str:
    """What the model is told of it."""
    if not full:
        return ""
    return (
        f'With the turns before it, this message most likely asks: "{full}". Look up and answer '
        "that, unless the conversation plainly says otherwise."
    )
