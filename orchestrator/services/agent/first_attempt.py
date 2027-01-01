"""The tool loop answers first, in the lanes where it was measured to do better.

Plan of 24 December 2026, v3, step S5. Off unless ``AGENT_FIRST_ENABLED``.

The pipeline picks one lane from the wording of a question and the lane answers or refuses. The
loop looks things up until it can answer. On the keyed benchmark's development questions the loop
was right more often and three to five times faster, so for the lanes listed in
``AGENT_FIRST_LANES`` it is asked first and the lane is the fallback. Everything that decides
whether a question may be answered at all still runs before it: the dialogue step's referent gate,
the privacy and control lanes (they are other lanes), and the access policy inside every lookup.

THE LANE STILL ANSWERS WHEN THE LOOP DOES NOT. An answer is sent only when the same check the
second attempt uses accepts it: at least one lookup ran and every figure is in a lookup's result.

A FOLLOW-UP IS GIVEN WHAT THE TURN BEFORE LOOKED UP, not a rewritten question. The model rewrite
turned "and the light level there?" into a question without its hours in four runs of four
(BUG-1756). The loop gets the words as typed, the last turns, and the last lookups as data
(``loop.focus``), kept on the conversation's own state and used only when the turn just before
this one was answered here.

IT MAY START BEFORE THE LANE IS KNOWN (``AGENT_FIRST_EARLY``). Reading the question took longer
than answering it (median 30.6 s of a 49 s answer, CAVEAT-1783), and the loop needs nothing the
reading produces. So the two run side by side and the answer is used only once the lane is known
and is one the loop answers first for. A turn that goes elsewhere (a privacy refusal, an action, a
report, a chart) drops it unread; every lookup in it asked the access policy as any lookup does.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import unicodedata
from calendar import day_name, monthrange
from datetime import datetime, timedelta
from typing import Any, Awaitable, Dict, FrozenSet, List, Optional, Sequence, Tuple

from orchestrator.services.privacy import whereabouts
from shared.utils import get_logger

from . import (
    abilities,
    another_period,
    arrivals_air_alerts,
    asked_once,
    at_hours,
    booked_empty,
    by_hour,
    by_meaning,
    catalogue,
    days_ahead,
    drawn,
    in_full,
    instruments,
    issues,
    judgement,
)
from . import loop as agent_loop
from . import (
    one_engine,
    one_sentence,
    one_use,
    open_days,
    out_of_hours,
    question_notes,
    quiet_places,
    reasons,
    room_needs,
    running,
    savings,
    second_attempt,
    spikes,
    tariffs,
    upstairs,
    wasted,
    way_out,
    whose,
    why_so,
)
from .toolbox import SEARCH, TOOL_NAMES

logger = get_logger(__name__)

#: On the bus: this turn's attempt. Cleared every turn.
RESULT_KEY = "agent_first_result"
#: On the conversation: what the last turn answered here had looked up. Kept between turns.
FOCUS_KEY = "agent_focus"
#: On the bus: the focus the turn before left, for this turn only.
EARLIER_KEY = "agent_earlier_focus"
#: On the bus: the step that reads the question asked back, of its own accord and by no rule.
ASKED_BACK_KEY = "asked_back_by_the_reading"

#: The lane is still to come when the loop does not answer, so it gets less time than alone.
TIME_LIMIT_S = 90.0

#: And the lane asked after it, in seconds. The weighing lane waits up to five minutes for one
#: model call, and "which floor has the most free desks?" ended with the request's own timeout and
#: no answer at all (BUG-2010).
#: So may one that asks the model for a paragraph: "how can I change the temperature?" waited 278 s
#: for one call and ended at the request's own limit (BUG-2071).
_LANE_LIMIT_S = {"deliberate": 100.0, "general_guidance": 90.0, "general_knowledge": 90.0}
#: And the whole turn, once the loop has been asked. Four more steps after it took 320 s, one of
#: them 182 s for a single call: nobody waits six minutes to hear that the air is dry.
_TURN_LIMIT_S = 240.0
#: What a step still gets when the turn is as good as over: time to fail in, and no more.
_LEAST_S = 20.0
#: Steps that are no lane: they start the turn, or end it.
_NOT_A_LANE = frozenset({"dialogue", "agent_first", "response"})

_COUNTS: Dict[str, int] = {
    "asked": 0,
    "accepted": 0,
    "handed_to_the_lane": 0,
    "started_early": 0,
    "dropped_unread": 0,
    "answered_before_reading": 0,
    "waited_for_the_reading": 0,
}

#: Attempts begun before the lane was known: conversation -> the running attempt. Not on the bus,
#: which is stored as JSON.
_EARLY: Dict[str, "asyncio.Task[Dict[str, Any]]"] = {}
#: What the records say about an order that is sure to be refused, looked up while it is classified.
_BESIDE: Dict[str, "asyncio.Task[Dict[str, Any]]"] = {}
#: When each of them began.
_BEGUN: Dict[str, float] = {}
#: How long an attempt runs with nothing beside it before the question is classified as well.
ALONE_S = 20.0

#: Asked for something a lookup cannot make. The lane that makes it is asked instead.
_MAKES_SOMETHING_RE = re.compile(
    r"\b(?:chart|charts|graph|graphs|plot|plots|plotted|visuali[sz]e|visuali[sz]ation|"
    r"heat\s?map|histogram|export|download|spreadsheet|csv|excel|pdf|forecast|predict|"
    r"prediction|floor\s?plan|map\s+of)\b|"
    # Not "which plugs still have a standby power draw?", which went to a lane that found nothing.
    r"\bdraw\s+(?:me|it|that|this|them|an?(?!\s+lot)|the(?!\s+(?:most|least|highest|lowest|power|"
    r"current)))\b|"
    # Not "who can see the dashboard?", which is a question.
    r"\b(?:build|make|create|generate|give|show|open|prepare|produce|set\s+up)\b(?:\s+[\w'-]+){0,4}\s+"
    r"dashboards?\b|"
    # "Can I have yesterday's readings for floor 2 as a file?" was told that no file can be given.
    r"\b(?:as|in|into|to)\s+(?:an?\s+)?(?:\w+\s+)?file\b|\bfile\s+(?:of|with|containing)\b|"
    # "How do I report a fault?" and "which incidents were reported?" ask for no document: 49 of
    # the 55 bank questions with the word.
    # "How does the building track reports?" builds none.
    r"\b(?:generate|create|produce|make|write|prepare|give|send|compile|build(?!ing)|draft|want|need|get|"
    r"show|provide)\w*\s+(?:\w+\s+){0,5}reports?\b|\breports?\s+(?:on|of|about|for|showing|"
    r"summari\w+)\b|^\W*(?:an?\s+)?(?:\w+\s+){0,3}reports?\W*$|"
    # What the person has saved is kept by its own lane, which also lists and deletes it.
    r"\bmy\s+(?:\w+\s+){0,2}(?:preferences?|settings?|personali[sz]ation)\b",
    re.IGNORECASE,
)


#: "What does the building report on?" asks what it reports, and orders no report. "I need to report
#: something: who do I get in touch with?" has something to tell, and got one line of a manual.
_REPORTS_AS_A_VERB_RE = re.compile(
    r"\b(?:do(?:es)?\s+(?:[\w-]+\s+){1,4}?|(?:sensors?|systems?|buildings?|meters?|they|it)\s+)"
    r"reports?\s+(?:on|about|for|of)\b|\bto\s+report\s+(?!on\b|about\b|back\b|to\b)(?=\w)",
    re.IGNORECASE,
)


def _makes_something(question: str) -> bool:
    """Whether it asks for a thing to be made: a chart, a file, a report, a plan, a forecast."""
    if _WHO_TO_CONTACT_RE.search(question or ""):
        # "Who should I talk to if I want to see the latest report?" asks for a person.
        return False
    return bool(_MAKES_SOMETHING_RE.search(_REPORTS_AS_A_VERB_RE.sub("says", question or "")))


def _for_a_lane_that_makes_it(question: str) -> bool:
    """Whether something is asked for that neither a lookup nor ``drawn`` makes."""
    if abilities.whether_it_makes_them(question):
        return False
    if drawn.TO_BE_INSTALLED_RE.search(question or ""):
        return False  # "do I need to download something to use this?" asks for no file
    return _makes_something(question) and not drawn.asked(question)


#: Where a lookup lane's question is sent. A lane name alone does not say the turn is a lookup:
#: a parked question, a report waiting for its place, a locked source and a floor plan are all
#: sent elsewhere by a rule while the turn keeps its lane name.
_LOOKUP_NODES = frozenset({"sparql", "sql", "analytics"}) | second_attempt.ELIGIBLE_LANES


#: "Where is" of a thing, with no number a floor or a room would have, and no plan asked for.
_WHERE_IS_A_THING_RE = re.compile(
    r"^(?!.*(?:\d|\b(?:floor|level|plan|map|layout|room)\b)).*\bwhere\b", re.IGNORECASE | re.DOTALL
)


_GOES_ON_RE = re.compile(r"^\W*(?:and|but|so|or|then|(?:what|how)\s+(?:about|if))\b", re.IGNORECASE)


def _goes_on_from_the_weighing(question: str, bus: Dict[str, Any]) -> bool:
    """Whether a few words go on from an answer the weighing lane gave, and not the loop."""
    return bool(_GOES_ON_RE.match(question or "")) and not bus.get(EARLIER_KEY)


#: Told how a place feels, in a word a sensor there can bear out: "It feels stuffy in here".
_FELT_RE = one_sentence.compiled(
    r"\b(?:it(?:['’]?s|\s+is|\s+feels|\s+seems)|i(?:['’]?m|\s+am|\s+feel)|"
    r"we(?:['’]?re|\s+are|\s+feel)|feels|(?:room|office|lab|space|place)(?:\s+\S+)?\s+(?:is|feels|"
    r"seems))\b[^.?!,;]{0,30}?\b(?:stuffy|hot|warm|boiling|cold|freezing|chilly|cool|noisy|loud|"
    r"dark|dim|bright|glar\w+|humid|dry)\b",
    re.IGNORECASE,
)

_SAID_HOW_IT_FEELS = (
    "The person is telling you how a place feels. Look up the newest reading of that place for "
    "what they feel, and say whether the reading and its recommended range agree with them. Do "
    "not tell them they are wrong, and do not tell them to change the building's equipment. End "
    "with what you can do for them: find a room that suits better now, or record a report for "
    "the building team if they ask for one."
)


def says_how_it_feels(question: str) -> bool:
    """Whether a condition is stated, not asked about, that a sensor could bear out.

    The advice lane took 235 s over "It feels stuffy in here, I'm in room 3.08" and told the
    person to adjust the dampers, against a limit no source gives; one lookup settles it.
    """
    text = question or ""
    return bool(_FELT_RE.search(text)) and "?" not in text and not _WANTS_DONE_RE.search(text)


#: "It feels stuffy in the afternoons", "it's always cold in here": of a time that comes back.
_COMES_BACK_RE = re.compile(
    r"\b(?:(?:in|during)\s+the\s+(?:morning|afternoon|evening)s?(?!\s+of)|at\s+night|"
    r"overnight|(?:every|each|most)\s+(?:single\s+)?(?:day|morning|afternoon|evening|night)s?|always|"
    r"usually|all\s+the\s+time|constantly|after\s+lunch|by\s+(?:the\s+end\s+of\s+the\s+day|lunchtime|"
    r"midday|noon))\b",
    re.IGNORECASE,
)
_FEELS_SO_AGAIN_CONTEXT = (
    "The person says how a place feels at a time that comes back. What settles it is what is usual "
    "there through the day: what_is_usual for that place, whose usual_by_hour lets the hours they "
    "name be set beside the rest of the day. Say whether it is higher or lower then, with both "
    "figures, and how it stands to the recommended range. The newest reading, of another hour, "
    "settles nothing. A sensor measures one thing and a person feels several, so never tell them "
    "that they imagine it: say what the readings show and what they do not cover."
)


def _feels_so_again(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What is usual in a room through the day, for what somebody feels there day after day.

    "It feels stuffy in the afternoons, am I imagining it?" was settled by the reading of the
    night before, 426 ppm, with "the room is not currently stuffy" (BUG-2346).
    """
    felt = _FELT_RE.search(question or "")
    again = _COMES_BACK_RE.search(question or "")
    room = _IN_A_ROOM_RE.search(question or "")
    if not felt or not again or not room or _WANTS_DONE_RE.search(question):
        return []
    said = felt.group(0).lower()
    of = [q for q, stem in _FEELING_READ_FROM if re.search(stem, said)]
    when = again.group(0).lower()
    late = "night" in when
    until = "22:00" if "evening" in when else "18:00"
    hours = {"from_time": "00:00" if late else "08:00", "to_time": "23:59" if late else until}
    what = {"place": room.group("room"), "days": "weekdays", **hours}
    return [("what_is_usual", {**what, "quantity": q}) for q in of]


#: "Is that normal for this building?", "is it the same everywhere?"
_FOR_THE_BUILDING_RE = one_sentence.compiled(
    r"\b(?:normal|usual|typical|common|the\s+same|like\s+(?:this|that)|just\s+(?:me|us|mine|ours))\b"
    r"[^.?!]{0,30}\b(?:building|everywhere|elsewhere|other\s+(?:rooms|offices|floors)|here)\b",
    re.IGNORECASE,
)
_IS_IT_SO_HERE_CONTEXT = (
    "The person asks whether what they feel in a room of theirs is usual in this building, and has "
    "not said which room it is. The first half can be answered: say what is usual in the building at "
    "the hours they name, with its figure, and what is usual on each floor, and whether that is "
    "inside the recommended range. That is of the building and not of their room, so do not say "
    "whether theirs is normal. End by asking which room it is, so that it can be set beside this."
)


def _is_it_so_here(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What is usual in the building at the hours at which somebody's own unnamed room feels so.

    "My office is freezing in the mornings, is that normal for this building?" was asked back
    "which office?" and nothing else, when half of it is about the building (BUG-2387).
    """
    from orchestrator.services import usual_place

    text = question or ""
    felt, again = _FELT_RE.search(text), _COMES_BACK_RE.search(text)
    if not felt or not again or not _FOR_THE_BUILDING_RE.search(text):
        return []
    if not usual_place.unsaid(text) or _WANTS_DONE_RE.search(text):
        return []
    said = felt.group(0).lower()
    of = [q for q, stem in _FEELING_READ_FROM if re.search(stem, said)][:1]
    hours = at_hours.hours_said(text) or (("00:00", "06:00") if "night" in text.lower() else ())
    then = dict(zip(("from_time", "to_time"), hours))
    each = {"days": "weekdays", **then}
    return [
        ("what_is_usual", {**each, "quantity": q, **where})
        for q in of
        for where in ({"place": "the building"}, {"of": "floors"})
    ]


#: "Why?" and nothing more: about the answer just given, whose lookups the loop holds.
_BARE_WHY_RE = re.compile(
    r"^\W*(?:(?:and|but|so|ok(?:ay)?)\W+)?(?:why|how\s+come|what(?:['’]?s|\s+is)\s+(?:the\s+reason|"
    r"causing\s+(?:it|that|this)))(?:\s+(?:is|was|are|were|did|does|has)\s+(?:that|it|this|they))?"
    r"(?:\s+(?:so\s+)?\w+)?\W*$",
    re.IGNORECASE,
)
#: "What is the likely reason for the change?": the same, in more words. A reason FOR something
#: the question names itself ("... for the closure of the café") is another question.
_CHANGE = (
    r"(?:the\s+)?(?:change|drop|fall|rise|increase|decrease|reduction|difference|jump|spike|peak)"
)
_REASON_RE = re.compile(
    rf"\b(?:reasons?|causes?|explanation)\b(?:\s+(?:for|of|behind)\s+(?:that|this|it|{_CHANGE}))?\W*$|"
    rf"\bwhat\s+(?:caused|explains|is\s+causing|(?:might|could|can|may|would)\s+(?:have\s+)?"
    rf"(?:caused?|explain(?:ed)?))\s+(?:that|this|it|{_CHANGE})"
    rf"\W*$|\bwhy\s+(?:is|was|are|were|did|does|has|have)(?:n['\u2019]?t)?\s+(?:it|that|this|they|those|"
    rf"these|{_CHANGE})\b"
    r"(?:\s+\w+){0,4}\W*$",
    re.IGNORECASE,
)
#: "How sure are you?" said of the answer just given.
_HOW_SURE_RE = re.compile(
    r"^\W*(?:(?:and|but|so|ok(?:ay)?)\W+)?(?:how\s+(?:sure|certain|confident)\s+are\s+you|"
    r"are\s+you\s+(?:sure|certain)|how\s+do\s+you\s+know(?:\s+(?:that|this|it))?|"
    r"(?:what|how\s+many\s+(?:sensors?|readings?|rooms?|days?|records?|rows?))\s+(?:is|was|are|were)\s+"
    r"(?:that|this|it|those|these)\s+(?:based|worked\s+out|taken|calculated)\s+(?:on|from))"
    r"(?:\s+(?:about|of)\s+(?:that|this|it))?\W*$",
    re.IGNORECASE,
)
#: "How long for?" said of a limit that something went over.
_HOW_LONG_RE = re.compile(
    r"^\W*(?:(?:and|but|so|ok(?:ay)?)\W+)?(?:for\s+)?how\s+long(?:\s+(?:for|was|were|did|has|have)\b"
    r"(?:\s+(?:that|this|it|they|those|each|last|been|go|stay|remain|on|above|below|over|under|so|"
    r"like\s+that|for)){0,5})?\W*$"
    r"|^\W*(?:(?:and|but|so)\W+)?(?:for\s+)?how\s+many\s+(?:hours|minutes)\s+(?:was|were|did|has|"
    r"have)\s+(?:it|that|they|those|each(?:\s+of\s+them)?|the\s+(?:worst|highest|lowest|hottest|"
    r"warmest|coldest|first|top)(?:\s+(?:one|room|place))?)\s+(?:been\s+|go\s+|stay\s+)?"
    r"(?:above|below|over|under|past|so|like\s+that)(?:\s+(?:it|that|the\s+(?:limit|range)))?\W*$",
    re.IGNORECASE,
)
_HOW_LONG_CONTEXT = (
    "The person asks for how long, of the places your last answer named. The lookup that named "
    "them has been repeated below: give the hours it states for each of them "
    "(about_hours_above). An average over the building does not answer this. Where no place "
    "was past the limit, say that none was, and which came nearest and how near."
)
_SINCE_WHEN_RE = one_sentence.compiled(
    r"^\W*(?:(?:and|but|so)\W+)?(?:since\s+when\b[^.?!]{0,30}|when\s+did\s+(?:it|that|this)\s+(?:start|"
    r"begin|happen|get\s+(?:like\s+(?:that|this)|(?:so|this|that)\s+\w+)))\W*$",
    re.IGNORECASE,
)
#: "Would it be better on another floor?" was answered from the lowest room of two of six floors.
_ANOTHER_FLOOR_RE = re.compile(
    r"\b(?:another|(?:a\s+)?different|any\s+other|the\s+other|other|every|each|all\s+the)\s+"
    r"(?:floors?|levels?|stor(?:e?y|ies|eys))\b",
    re.IGNORECASE,
)
#: "Are any meeting rooms over their capacity?" was answered no from three rooms of twenty.
_OVER_CAPACITY_RE = re.compile(
    r"\b(?:over|above|beyond|exceed(?:s|ing|ed)?|at|past)\s+(?:\w+\s+){0,2}(?:capacity|seating|limit\s+of\s+"
    r"people)\b|\bover-?\s?(?:crowded|full|capacity|occupied)\b|\btoo\s+(?:many\s+people|full|crowded)\b"
    r"|\bmore\s+people\s+than\b",
    re.IGNORECASE,
)
_SEVERAL_ROOMS_RE = one_sentence.compiled(
    r"\b(?:any|which|what|how\s+many|are|list|all)\b[^.?!]{0,30}\b(?:rooms|room|labs?|laboratories|"
    r"laboratory|offices?|spaces?|areas?)\b|\banywhere\b|\bsomewhere\b",
    re.IGNORECASE,
)
#: "What is costing us the most?" went on from a search that had shown three cost lines.
_COSTS_MOST_RE = one_sentence.compiled(
    r"\b(?:what|which|where)\b[^.?!]{0,40}\b(?:cost(?:s|ing)?|spend(?:ing)?|spent)\b[^.?!]{0,20}\bmost\b"
    r"|\b(?:biggest|largest|highest|main|top)\s+(?:\w+\s+)?(?:costs?|expenses?|spend(?:ing)?|outlays?)\b"
    r"|\bwhere\s+(?:does|is|did|has)\s+(?:all\s+)?(?:the|our)\s+(?:money|budget)\s+(?:go|going|gone)\b",
    re.IGNORECASE,
)
#: "Is there step-free access from the car park?" was answered no from a fault on one floor.
_STEP_FREE_RE = re.compile(
    r"^\W*(?:\w+\W+){0,2}?(?:is|are|do|does|can|could|where(?:['\u2019]s)?)\b(?=(?:\W+[\w'\u2019-]+){1,14}\W*$)"
    r".*\b(?:step[\s-]?free|wheelchairs?|level\s+access|disabled\s+(?:access|entrance|parking)|"
    r"mobility\s+(?:scooter|aid|impair\w+)|accessible\s+(?:entrances?|routes?|access|way\s+in|toilets?))\b",
    re.IGNORECASE,
)
_SINCE_WHEN_CONTEXT = (
    "The person asks since when it has been as your last answer said. Its readings by the hour "
    "over the last two days are below. In recommended_range, outside_it_without_a_break_since is "
    "since when a reading has been outside its range: begin with that one. A reading that was "
    "never outside its range has not been raised at all: say so in those words."
)
_SAME_ON_CONTEXT = (
    "The person asks whether what your last answer said also holds on other days. Compare the "
    "same thing that answer gave (the hour, if it was an hour; the figure, if it was a figure) "
    "between the two lookups below: say yes or no first, then that thing for each kind of day, "
    "in full sentences with its figures."
)
_HOW_SURE_CONTEXT = (
    "The person asks how sure your last answer is. Its lookups have been repeated below. Say "
    "what the answer rests on: which sensor or record, at what time or over how many readings, "
    "and what that does not show."
)
_WHY_CONTEXT = (
    "The person asks why, of your last answer. Its lookups have been repeated below. If that "
    "answer was a choice or an order of things, give the fields that decided it. If it was a "
    "reading, answer from 'what_else_changed': name what is under 'differs', with both its "
    "figures, as a possible reason. With nothing under 'differs', say that the records do not "
    "give the reason. Work orders and alarms are no reason for a reading. If it was about jobs, "
    "faults or orders, give the reason their own record states (a note, parts awaited), and when "
    "it states none say that the records give no reason: a low priority or a missing date is "
    "none. If that answer named "
    "none (nothing fitted, or the building is closed), say that you named none, and why. Do not "
    "search for the words of the answer as a name."
)

#: "Is that a lot?", "what does that feel like?": how to judge the figure just given.
_JUDGE_IT_RE = re.compile(
    r"^\W*(?:is|was|are|were)\s+(?:that|this|it|those|they)\s+(?:really\s+|very\s+|quite\s+|considered\s+)?"
    r"(?:a\s+lot|high|low|good|bad|ok|okay|normal|usual|unusual|much|healthy|safe|loud|expensive|"
    r"acceptable|comfortable|enough|sufficient|adequate|on\s+(?:target|track)|"
    r"(?:as|what|where)\s+(?:it|they|that)\s+should\s+be|too\s+\w+)(?:\s+(?:for\s+(?:a|an|this|the)\s+)?[\w\s-]{1,40})?\W*$"
    r"|^\W*what\s+does\s+(?:that|this|it)\s+(?:mean|feel\s+like|tell\s+(?:me|us))\b[^?]{0,30}\W*$"
    # "Is that above the limit?", of a usual afternoon, was answered with the reading of now.
    r"|^\W*(?:is|was|are|were)\s+(?:that|this|it|those|they)\s+(?:above|over|below|under|within|"
    r"inside|outside|beyond)\s+(?:the\s+|its\s+|our\s+|any\s+|what\s+)?(?:[\w-]+\s+){0,2}(?:limits?|"
    r"range|targets?|guidelines?|guidance|standards?|threshold|maximum|minimum|recommended|allowed)\W*$"
    # "Is that going up?" compares it with the time before.
    r"|^\W*(?:is|are|was|were|has|have)\s+(?:that|this|it|those|they)\s+(?:still\s+|been\s+){0,2}"
    r"(?:going\s+(?:up|down)|gone\s+(?:up|down)|ris(?:ing|en)|fall(?:ing|en)|(?:in|de)creas(?:ing|ed)|"
    r"getting\s+(?:better|worse|higher|lower|more\s+\w+|less\s+\w+)|improv(?:ing|ed)|climbing|"
    r"chang(?:ing|ed)|more|less)(?:\s+(?:than|over|since)\b[^?]{0,40})?\W*$",
    re.IGNORECASE,
)
#: "Can I trust them for a study?", of what was just given.
_CAN_TRUST_RE = re.compile(
    r"\b(?:trust|rely\s+on|reliable|dependable|(?:accurate|good|precise)\s+enough|believe)\b",
    re.IGNORECASE,
)
_CAN_TRUST_CONTEXT = (
    "The person asks whether what you just gave can be relied on. Give no new readings. Say what "
    "is recorded that bears on it: accuracy, calibration, how often they read, days without a "
    "reading, a fault. Then a plain judgement: what it is good enough for, and what it is not "
    "while that is not recorded."
)
_JUDGE_IT_CONTEXT = (
    "The person asks how to judge the figure of your last answer. Its lookup has been repeated "
    "below, with what is usual there or what the same length of time before it was. Say in plain "
    "words whether it is high, low or as usual: first by its recommended_range, if it has one, and "
    "then against the usual figure or the time before. Asked whether it is usual, normal or going "
    "up, the usual figure or the time before comes first: a range says nothing of that. Where a "
    "target, limit or requirement for this very thing was found, compare with it and give both. If "
    "nothing of these is there, say that no target or limit is held for it."
)


def _asks_to_judge_it(question: str, earlier: Sequence[Dict[str, Any]]) -> bool:
    return bool(earlier) and bool(_JUDGE_IT_RE.match(_as_it_begins(question)))


#: The lookups whose figure is a reading, judged by its range and by what is usual.
_READING_TOOLS = frozenset(
    {"read_now", "read_period", "read_over_time", "rank_places", "compare", "compare_with_usual",
     "what_is_usual", "what_else_changed", "do_they_move_together", "find_spikes", "is_it_running"}
)  # fmt: skip


def _to_judge_it_by(last: Dict[str, Any], full: str = "") -> List[Tuple[str, Dict[str, Any]]]:
    """The last lookup again, and the one that says whether its figure is out of the ordinary."""
    tool, given = str(last.get("tool") or ""), dict(last.get("arguments") or {})
    again = [(tool, given)]
    place, quantity = given.get("place"), given.get("quantity")
    if tool == "rank_places" and quantity:
        # Of an order of places it is about the one that came first, which only the words in full
        # name: "is the temperature on floor 1 unusual?"
        first = re.search(r"\bfloor\s+-?\d+\b|\broom\s+\d+\.\d+\b", full, re.IGNORECASE)
        if not first:
            return again
        tool = "read_period" if given.get("start") and given.get("end") else "read_now"
        place = first.group(0)
    if tool not in _READING_TOOLS:
        # "Is that enough?", of what is recycled: a register holds the amounts, and another the
        # target. The rows alone were read out a second time.
        about = full or " ".join(str(given.get(k) or "") for k in ("register", "text", "name"))
        return [*again, (SEARCH, {"text": f"target or required level: {about.strip()}"})]
    if tool not in ("read_now", "read_period") or not place or not quantity:
        return again
    asked = {"place": place, "quantity": quantity}
    if tool == "read_now":
        return [*again, ("compare_with_usual", asked)]
    try:
        first, end = (
            datetime.fromisoformat(str(given.get(k) or "").replace(" ", "T"))
            for k in ("start", "end")
        )
    except ValueError:
        return again
    if (end - first).days < 7:
        window = {"start": given["start"], "end": given["end"]}
        return [*again, ("compare_with_usual", {**asked, **window})]
    sides = [
        {"place": place, "start": f"{a:%Y-%m-%d %H:%M}", "end": f"{b:%Y-%m-%d %H:%M}"}
        for a, b in ((first, end), (first - (end - first), first - timedelta(minutes=1)))
    ]
    return [*again, ("compare", {"quantity": quantity, "sides": sides})]


#: "Put that in two sentences for the board", "can you say it in simpler words?"
_SAY_IT_AGAIN_RE = re.compile(
    r"^\W*(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?(?:put|say|give\s+me|write|explain|make|turn|"
    r"rephrase|reword|shorten|simplify|repeat|summari[sz]e|sum\s+up|translate)\s+"
    r"(?:(?:all\s+(?:of\s+)?)?(?:that|this|it|those)|(?:the|your)\s+(?:last\s+)?answer)\b(?!\s+(?:room|floor|"
    r"sensor|place|building|week|month|year|day|time)\b)[^?\d]{0,70}\W*$",
    re.IGNORECASE,
)
_SAY_IT_AGAIN_CONTEXT = (
    "The person asks for your last answer in another form, not for anything new. Its lookups have "
    "been repeated below. Say the same thing with the same figures in the form asked for, look "
    "nothing else up, and leave out nothing that limits it."
)


def _says_it_again(question: str, earlier: Sequence[Dict[str, Any]]) -> bool:
    """Whether the turn asks for the answer just given in other words."""
    return bool(earlier) and bool(_SAY_IT_AGAIN_RE.match(_as_it_begins(question)))


#: "How is the building doing?", "anything I should know about today?"
_OVERVIEW_RE = one_sentence.compiled(
    r"\bhow(?:['’]?s|\s+is|\s+are)\s+(?:the\s+|this\s+|our\s+)?(?:whole\s+)?(?:building|place|things|"
    r"everything)\s+(?:doing|performing|running|looking|going|today|now|right\s+now)\b|"
    r"\b(?:summary|overview|snapshot|round-?up|status)\s+(?:of|on|for)\s+(?:how\s+)?(?:the\s+|this\s+|"
    r"our\s+)?(?:whole\s+)?building\b|\bbuilding\s+(?:summary|overview|snapshot)\b|"
    r"\banything\s+(?:wrong|unusual|urgent|broken|faulty|out\s+of\s+(?:order|action|service)|not\s+working|"
    r"i\s+should\s+know|(?:that\s+)?needs?\s+(?:my\s+)?attention)\b|"
    r"\b(?:biggest|main|top|worst|most\s+(?:urgent|pressing|serious))\s+(?:\w+\s+)?(?:problems?|issues?|"
    r"concerns?|faults?)\s+(?:(?:are\s+)?(?:in|with|across|at|facing)\s+(?:the|this|our)\s+building|"
    r"(?:do\s+)?we\s+have|today|now|right\s+now|at\s+the\s+moment)\b|"
    # "In one line, is the building healthy?" was "yes", with 56 jobs unfinished (BUG-2405).
    r"\bis\s+(?:the|this|our)\s+(?:whole\s+)?(?:building|place|site)\s+(?:(?:un)?healthy|(?:in\s+)?(?:good|bad|"
    r"poor|reasonable)\s+(?:shape|health|condition|order|state|nick)|ok(?:ay)?|all\s?right|well|behaving|"
    r"(?:running|doing|working|performing)\s+(?:ok(?:ay)?|well|fine|normally|smoothly|properly|as\s+it\s+"
    r"should))\s*(?:today|now|right\s+now|at\s+the\s+moment|overall)?\s*(?=[?.!]|$)|"
    r"\bwhat\s+(?:worries|concerns|bothers|would\s+worry)\s+you\b|"
    r"\bwhat\s+should\s+(?:i|we)\s+(?:(?:be\s+)?worr(?:y|ied)\s+about(?![^.?!]*\b(?:first|next|most)\b)|(?:ask|raise\s+with|take\s+up\s+with|"
    r"chase)\s+(?:up\s+)?(?:with\s+)?(?:the\s+|our\s+)?(?:facilities|estates?|maintenance|building|site)\b)",
    re.IGNORECASE,
)
#: "Give me a quick status before my 9 o'clock meeting" was answered for the hours until nine: no
#: bookings, no alarms. Of one thing ("a quick update on the lift") it is no overview.
_BRIEF_ME_RE = re.compile(
    r"^\W*(?:[\w']+\W+){0,6}?(?:quick|brief|short|morning|daily|general|overall|current|status)\s+(?:status|"
    r"update|overview|summary|briefing|run-?\s?down|round-?\s?up|catch-?\s?up|recap)\b"
    r"(?!\s+(?:of|on|about|for|from)\b(?!\s+(?:the\s+|this\s+|our\s+)?(?:whole\s+|entire\s+)?(?:building|site|day|"
    r"morning|everything|things|me|us|today|my\s+\w+)\b))"
    r"|\b(?:brief|catch|bring)\s+(?:me|us)(?:\s+up(?:\s+to\s+(?:speed|date))?)?(?=\W*$|\s+(?:before|please|on\s+"
    r"(?:the\s+building|today|everything)))"
    r"|\bwhat\s+(?:do|should|must)\s+(?:i|we)\s+(?:need\s+to\s+)?know\s+(?:today|this\s+morning|before|right\s+"
    r"now|about\s+(?:the|this)\s+building)\b",
    re.IGNORECASE,
)


def _wants_an_overview(question: str) -> bool:
    """Whether a question asks how the building as a whole is."""
    return bool(_OVERVIEW_RE.search(question or "") or _BRIEF_ME_RE.search(question or ""))


#: "Three things I should know about how the building ran last week", "how did we do yesterday?"
_HOW_IT_WENT_RE = re.compile(
    r"\bhow\s+(?:the\s+|this\s+|our\s+)?(?:whole\s+)?(?:building|place|site)\s+(?:ran|run|performed|did|"
    r"was\s+(?:run|doing|performing)|has\s+been|went|behaved|coped)\b|"
    r"\bhow\s+(?:did|has|was|were)\s+(?:the\s+|this\s+|our\s+)?(?:whole\s+)?(?:building|place|site|we)\s+"
    r"(?:run|perform|do|doing|been(?:\s+(?:running|doing|performing))?|go|behave|cope)\b(?!\s+(?:with|for|on)\b)|"
    r"\b(?:summary|overview|recap|highlights|round-?\s?up|run-?\s?down|key\s+(?:points|facts|things)|main\s+"
    r"(?:points|things)|sum\s+up|summari[sz]e)\s+(?:of\s+|for\s+|from\s+|on\s+)?(?:the\s+)?(?:last|this|past|"
    r"yesterday|week|month)\b",
    re.IGNORECASE,
)
#: "Give me the building's performance in three sentences": how it runs, with no period named.
_PERFORMANCE_RE = re.compile(
    r"\b(?:building|site)(?:['\u2019]?s)?\s+(?:overall\s+|general\s+)?performance\b(?!\s+(?:certificate|"
    r"rating|gap|target|standard|contract|review|indicator)s?\b)|\bperformance\s+of\s+(?:the|this|our)\s+"
    r"(?:whole\s+)?(?:building|site)\b|\bhow(?:['\u2019]?s|\s+is|\s+well\s+(?:is|does))\s+(?:the|this|our)\s+"
    r"(?:building|site)\s+perform(?:ing)?\b",
    re.IGNORECASE,
)
_HOW_IT_WENT_CONTEXT = (
    "This asks how the building as a whole ran over a period. What it used, day by day and against "
    "the weeks before, and what was logged then, has been looked up below. Give the few points "
    "that matter most, as many as are asked for and otherwise three or four, each a sentence with "
    "its figure and what it means: more or less than usual and by how much, the day that stands "
    "out, what broke or fell due. Something that was as usual is worth one of them. Leave out a "
    "lookup that found nothing."
)


def _how_it_went(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What says how a building ran in a period: its meters against the usual, and its logs.

    "Give me three things I should know about how the building ran last week" was sent to the lane
    that writes reports, whose five steps took longer than anybody waits (BUG-2329).
    """
    from orchestrator.services.requested_interval import building_local_now

    of_no_time = _PERFORMANCE_RE.search(question or "") and not _names_a_period(question)
    if _makes_something(question):
        return []
    if not of_no_time and not _HOW_IT_WENT_RE.search(question or ""):
        if not _PERFORMANCE_RE.search(question or ""):
            return []
    now = building_local_now()
    when = why_so.period_of(question, now)
    if of_no_time:
        # The seven days that are over: what is asked is how it does, and today is not done.
        first, last = now - timedelta(days=7), now - timedelta(days=1)
        when = {"start": f"{first:%Y-%m-%d} 00:00", "end": f"{last:%Y-%m-%d} 23:59"}
    if not when or when["start"][:10] == f"{now:%Y-%m-%d}":
        return []
    whole = {"place": "the building", **when}
    if _PERFORMANCE_RE.search(question or ""):
        # One building of three has no meter that still reads, and its air says how it does.
        beside = ("electricity", "water", "CO2", "temperature")
        return [
            *(("compare_with_usual", {"quantity": q, **whole}) for q in beside),
            ("what_changed", {"since": when["start"], "until": when["end"]}),
        ]
    first, last = (datetime.fromisoformat(when[k].replace(" ", "T")) for k in ("start", "end"))
    every = "day" if last - first > timedelta(days=2) else "hour"
    return [
        ("compare_with_usual", {"quantity": "electricity", **whole}),
        ("compare_with_usual", {"quantity": "water", **whole}),
        ("read_over_time", {"quantity": "electricity", "every": every, **whole}),
        ("read_over_time", {"quantity": "people", "every": every, **whole}),
        ("what_changed", {"since": when["start"], "until": when["end"]}),
    ]


#: Whether what is written is what happens: "does the building actually do that?"
_DOES_IT_REALLY_RE = one_sentence.compiled(
    r"\b(?:does|do|did|is|are|was|were|has|have)\b[^.?!]{1,60}?\b(?:actually|really|in\s+(?:practice|reality|"
    r"fact)|in\s+real\s+life)\b(?!\s+(?:cold|warm|hot|stuffy|bad|good|important|necessary|needed|safe))",
    re.IGNORECASE,
)
_DOES_IT_REALLY_CONTEXT = (
    "The person asks whether what is written is what happens. A document says what is meant to "
    "happen and is no proof of it, so never answer yes from it. Read the sensor that would show it, "
    "for the time and the hours it is about (what_is_usual at night, read_period, the status of a "
    "machine), and say what the readings show beside what is written. Where nothing is measured "
    "that would show it, say that it cannot be checked from here."
)


_IT_WAS_READ_CONTEXT = (
    "The first lookup is what the sensors show in the hours when nobody is there. Give its lowest "
    "and highest figure beside the one that is written, and say whether they agree."
)
#: What a thing said of a building would be seen in: the words for it, and the quantity.
_SEEN_IN = (
    (
        r"heat\w*|cool\w*|temperatures?|set-?\s?back|thermostats?|set-?\s?points?|\u00b0\s?[cf]",
        "temperature",
    ),
    (r"lights?|lighting", "light level"),
)
_NOBODY_THERE_RE = re.compile(
    r"\b(?:nobody|no\s+one|empty|unoccupied|at\s+night|over\s?night|closed|shut|out\s+of\s+hours|"
    r"everyone\s+(?:has\s+)?(?:gone|left|leaves))\b",
    re.IGNORECASE,
)


def _what_would_show_it(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The readings of the hours a building is empty, when it is asked what it really does then.

    "Does the building actually do that?", of a set point of 64 F for nobody there, was answered
    yes from the note that says it should.
    """
    if not _DOES_IT_REALLY_RE.search(question or "") or not _NOBODY_THERE_RE.search(question):
        return []
    met = [q for said, q in _SEEN_IN if re.search(rf"(?<!\w)(?:{said})(?!\w)", question, re.I)]
    hours = {"days": "every day", "from_time": "00:00", "to_time": "05:00"}
    return [("what_is_usual", {"quantity": q, "of": "rooms", "top": 25, **hours}) for q in met[:1]]


#: "Which rooms are hardly ever used?", "what is our least used space?"
_ONE_DAY_RE = re.compile(
    r"\b(?:today|tonight|yesterday|now|this\s+(?:morning|afternoon|evening|week|month)|last|on\s+[a-z]+day|"
    r"(?:in|since|during)\s+[a-z]+|\d{4})\b",
    re.IGNORECASE,
)
_USE_OVER_TIME_RE = one_sentence.compiled(
    r"\b(?:rooms?|spaces?|areas?|labs?|laboratories|offices?|floors?)\b[^.?!]{0,30}\b(?P<few>(?:hardly|scarcely|barely)"
    r"(?:\s+ever)?|rarely|seldom|never|under-?\s?used|under-?\s?utili[sz]ed|(?:the\s+)?least|not\s+(?:often|much))\b"
    r"(?=[^.?!]{0,20}\b(?:use[ds]?|occupied|utili[sz]ed|visited|busy)\b|\W*$)"
    r"|\b(?P<few2>least|under-?)\s*(?:used|occupied|utili[sz]ed|visited|busy)\s+(?:meeting\s+|teaching\s+)?(?:rooms?|"
    r"spaces?|areas?|labs?|offices?|floors?)\b"
    r"|\b(?:rooms?|spaces?|areas?|labs?|laboratories|offices?|floors?)\b[^.?!]{0,30}\b(?:used|occupied|visited)\s+the\s+"
    r"most\b(?=\W*$)|\bmost[-\s](?:used|occupied|visited)\s+(?:rooms?|spaces?|areas?|labs?|offices?|floors?)\b",
    re.IGNORECASE,
)
_WHICH_FLOOR_WAS_USED_RE = re.compile(
    r"\b(?:which|what)\s+(?:floor|level|storey)\s+(?:was|is|has\s+been|got|gets|had|has)\s+(?:the\s+)?"
    r"(?:(?P<most>busiest|fullest|most\s+(?:used|occupied|crowded|people|visited)|used\s+(?:the\s+)?most|"
    r"occupied\s+(?:the\s+)?most)|(?P<least>emptiest|least\s+(?:used|occupied|busy)|(?:fewest|least)\s+"
    r"people|used\s+(?:the\s+)?least))\b",
    re.IGNORECASE,
)


def _which_floor_was_used(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The floors by the people on them, over the one period such a question names.

    "Which floor was used most yesterday?" was read as the highest single room of two floors, and
    each was one person (BUG-2385).
    """
    from orchestrator.services.requested_interval import building_local_now

    said = _WHICH_FLOOR_WAS_USED_RE.search(question or "")
    when = why_so.period_of(question, building_local_now()) if said else {}
    if not said or not when:
        return []
    order = "highest first" if said.group("most") else "lowest first"
    asked = {"quantity": "people", "of": "floors", "order": order, "statistic": "average"}
    return [("rank_places", {**asked, **when})]


#: "Give me an overview of this building" asks what it is before how it is today.
_WHAT_IT_IS_RE = re.compile(
    r"\b(?:overview|summary|introduction|description|profile)\s+(?:of|to|on|for)\s+(?:the\s+|this\s+|our\s+|"
    r"your\s+)?(?:whole\s+)?(?:building|site)\s*(?:please\s*)?[.?!]*$|\bbuilding\s+(?:overview|profile|description)\b",
    re.IGNORECASE,
)
_WHAT_IT_IS = (
    "It asks what the building is as well: begin with what it is used for, its year, floors, rooms "
    "and area, from about_this_building, in one or two points, and then how it is now."
)
_OVERVIEW_CONTEXT = (
    "This asks about the building as a whole, not one quantity. What it needs has been looked up "
    "below. Answer in short points, as many as the question asks for and otherwise at most six, "
    "what matters most first: equipment people depend on that is out of use (a lift, an "
    "entrance), the high-priority alarms, the open incidents, then how many work orders are "
    "unfinished and how many of them are high priority. Name the things and not only how many "
    "there are. Give readings only if they were looked up. Where a line has "
    "'but_the_status_records_say', say what each record says, with its date."
)
_IS_IT_WELL_RE = re.compile(
    r"\bis\s+(?:the|this|our)\s+(?:whole\s+)?(?:building|place|site)\s+\w", re.IGNORECASE
)
_IS_IT_WELL_CONTEXT = (
    "It asks for a verdict: begin with one that fits what is listed. With things out of use or "
    "work unfinished it is 'mostly, but', never a plain yes. Asked for one line, write one. Checks "
    "of fire, water, lifts or electricity that are past their day are said with their number."
)
#: Of the questions above, those that ask only what is wrong.
_ASKS_WHAT_IS_WRONG_RE = re.compile(
    r"\b(?:wrong|problems?|issues?|concerns?|faults?|urgent|attention|broken|faulty|out\s+of|not\s+"
    r"working)\b",
    re.IGNORECASE,
)
#: "Which sensors can I not rely on?", with either word first.
_BAD = (
    r"(?:unfit|unreliable|faulty|broken|failed|failing|suspect|suspicious|(?:un|dis)?trust(?:ed|"
    r"worthy)?|rel(?:y|ied)\s+(?:up)?on|stuck|silent|off-?line|dead|stale|frozen|drift(?:ing|ed)?|"
    r"stopped|not\s+(?:working|reporting|sending)|out\s+of\s+calibration|"
    # "Which sensors have gone quiet?" was read as the sensors of noise.
    r"(?:gone|went|going|fallen)\s+(?:quiet|silent|dark|dead|missing))"
)
_INSTRUMENTS = r"(?:sensors?|meters?|loggers?|detectors?|data\s+streams?)"
#: A recorded state is named, so the question is a filter on the register that holds it.
_NAMES_A_STATE = (
    r"^(?!.*(?:\b(?:state|status|marked|recorded|listed|register)\b|[\"\u201c\u2018]|(?<!\w)'))"
)
_BAD_SENSORS_RE = one_sentence.compiled(
    rf"{_NAMES_A_STATE}.*\b(?:which|what|any|how\s+many|list|show)\b.*(?:\b{_INSTRUMENTS}\b[^.?]{{0,60}}\b{_BAD}\b|"
    rf"\b{_BAD}\s+(?:[\w-]+\s+){{0,2}}{_INSTRUMENTS}\b)",
    re.IGNORECASE,
)
#: Trouble with what is measured: the readings beside their ranges say more than any log.
_TROUBLE_WITH_RE = re.compile(
    r"\b(?:problems?|issues?|trouble|concerns?|(?:something|anything)\s+wrong)\s+with\s+(?:the\s+|our\s+)?"
    r"(?P<what>air(?:\s+quality)?|co2|temperatures?|humidity|noise(?:\s+levels?)?)\b",
    re.IGNORECASE,
)
#: "Are all the sensors working?" was told that no record holds the phrase "sensors working".
_ARE_THEY_WORKING_RE = one_sentence.compiled(
    rf"^\W*(?:is|are|do|does)\s+(?!there\b)(?:(?:all|any|every|each)\s+)?(?:of\s+)?(?:(?:the|your|our)\s+)?"
    rf"(?:(?P<of>[\w.]+(?:\s+[\w.]+)?)\s+)?{_INSTRUMENTS}\b(?:[^.?!]|\.(?=\d)){{0,40}}?\b(?:work(?:ing)?|"
    r"ok(?:ay)?|fine|healthy|report(?:ing)?|on-?line|up|send(?:ing)?|alive|functioning|active|down|"
    r"off-?line|dead|stuck|silent|broken|faulty)\b",
    re.IGNORECASE,
)
#: "Do I have any water leaks?" was answered yes, from the name of a function: "water leaks found".
#: "How do I report a leak?" asks for a desk.
_ANY_LEAKS_RE = one_sentence.compiled(
    r"^(?!.*\b(?:how\s+(?:do|can|should|would|to)|whom?)\b).*"
    r"\b(?:any|(?:is|are|was|were)\s+there|(?:do|did|have)\s+(?:i|we|you)|got)\b[^.?!]{0,30}\bleak(?:s|ing|ages?)?\b",
    re.IGNORECASE,
)
#: "Are there any areas where temperature control is not working properly?" was answered no, from
#: the readings of one floor.
_CONTROL_FAILS_RE = one_sentence.compiled(
    r"\b(?:areas?|rooms?|places?|spaces?|zones?|floors?|parts?|any\s?where|some\s?where)\b[^.?!]{0,25}?\b"
    r"(?P<what>temperature|heating|cooling|air[\s-]?con\w*|hvac|climate|ventilation|humidity)\b"
    r"(?:\s+(?:control|system|level|setting)s?)?[^.?!]{0,20}?(?:\bnot\s+(?:being\s+)?(?:work\w*|properly|"
    r"controlled|right|ok(?:ay)?)|n['\u2019]t\s+(?:work\w*|right|ok(?:ay)?)|\b(?:poor\w*|fault\w*|fail\w*|"
    r"broken|struggl\w*|ineffective|unstable|malfunction\w*|wrong)\b)"
    r"|\b(?:areas?|rooms?|places?|spaces?|zones?|floors?|parts?)\b[^.?!]{0,20}?\b(?:have|has|with|get|"
    r"suffer\w*\s+from)\s+(?:\w+\s+)?(?:poor|faulty|broken|bad|failing|ineffective|inadequate|"
    r"insufficient|unreliable)\s+(?P<thing>temperature|heating|cooling|air[\s-]?con\w*|hvac|climate|"
    r"ventilation|humidity)\b",
    re.IGNORECASE,
)
_CONTROLS = (
    "heating, cooling, ventilation, air handling, thermostat, damper, valve, chiller, boiler"
)
#: "What should the ideal VOC and PM2.5 be?" was looked for in the documents, and the range that is
#: recommended comes with a reading.
_AN_IDEAL_RE = one_sentence.compiled(
    r"^(?!.*\b(?:which|where|who|(?:what|any)\s+(?:rooms?|floors?|areas?|places?|zones?|spaces?))\b)"
    r"(?=.*\b(?:what|how\s+(?:much|high|low|warm|cold|loud|bright))\b)"
    r"(?=.*\b(?:ideal\w*|recommended|optim(?:al|um)|healthy|safe|acceptable|good|best|advised|"
    r"right(?!\s+now))\b).*$",
    re.IGNORECASE,
)
_IDEAL_OF = (
    ("co2", r"co2|co\u2082|carbon\s+dioxide"),
    ("tvoc", r"t?vocs?|volatile\s+organic\s+\w+"),
    ("nitrogen dioxide", r"no2|nitrogen\s+dioxide"),
    ("ozone", r"ozone|o3"),
    ("carbon monoxide", r"carbon\s+monoxide"),
    ("formaldehyde", r"formaldehyde"),
    ("pm2.5", r"pm\s?2[.,]?5|fine\s+(?:dust|particles)"),
    ("pm10", r"pm\s?10"),
    ("temperature", r"temperatures?|(?<!not )warm"),
    ("humidity", r"humidity"),
    ("noise", r"noise|sound\s+levels?|decibels?|loud"),
    ("illuminance", r"light(?:ing)?\s+levels?|illuminance|lux|brightness|bright"),
)
#: "Can we automate an annual review?" was promised a review that starts itself on its due date.
_AUTOMATE_RE = re.compile(
    r"\b(?:can|could|is\s+it\s+possible|possible)\b[^.?!]{0,30}\bautomat(?:e|ed|ing)\b",
    re.IGNORECASE,
)


#: "Is this building safe to occupy right now?", "is it safe to be upstairs?": of the building or a
#: floor, and not of a thing in it.
_IS_IT_SAFE_HERE_RE = re.compile(
    r"\b(?:is|are)\s+(?:(?:it|we|people|(?:the|this|our)\s+(?:whole\s+)?(?:b[a-z]{6,8}g|place|site|"
    r"office|campus)|(?:the\s+)?(?:upstairs|downstairs)(?:\s+(?:areas?|part|rooms?|floors?|offices?))?|"
    r"(?:the\s+)?(?:\w+\s+)?floors?(?:\s+\w+)?)\s+)"
    r"(?:\w+\s+){0,2}?safe\b(?!\s+to\s+(?:drink|eat|touch|open|close|switch|turn|plug|move|lift|"
    r"climb|connect|assume|say))",
    re.IGNORECASE,
)
_WHO_DECIDES_SAFETY = "building safety adviser, health and safety contact"
#: "Is the water supply okay?" was answered from one flow reading, with a water point out of
#: service. How warm or how loud it is, is asked of the readings.
_IS_IT_ALL_RIGHT_RE = one_sentence.compiled(
    r"^\W*(?:(?:and|so)\s+)?(?:is|are)\s+(?:(?:the|our|my|all\s+the)\s+)?(?P<what>(?!it\b|this\b|that\b|they\b|"
    r"we\b|you\b|there\b|everything\b|building\b)[a-z][a-z -]{2,30}?)\s+(?:ok(?:ay)?|all\s?right|alright|fine)\b"
    r"(?!\s+(?:to|if|for|that|with|in\s+room)\b)[^\d]*$",
    re.IGNORECASE,
)
_IS_MEASURED_RE = re.compile(
    r"\b(?:temperatures?|humidity|co2|air|noise|sound|light(?:ing)?\s+levels?|levels?|quality|sensors?|meters?|"
    r"readings?|building|place|site|people|warm|cold|spaces?|usage|consumption)\b",
    re.IGNORECASE,
)


def _is_it_all_right(question: str) -> str:
    """The thing that a question asks to be in order ("the water supply"), or ""."""
    found = _IS_IT_ALL_RIGHT_RE.search(question or "")
    what = found.group("what").strip() if found else ""
    return "" if _IS_MEASURED_RE.search(what) else what


def _there(question: str) -> Dict[str, str]:
    """The floors that such a question is about, as what_is_wrong_now takes them."""
    if upstairs.said(question):
        return {"about": "upstairs"}
    floor = catalogue.floor_number(question)
    return {"about": f"floor {floor}"} if floor is not None else {}


def _of_leaks_ideals_and_control(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The records of what is wrong now, or the readings with their ranges, for three questions."""
    text = question or ""
    look = (SEARCH, {"text": text})
    if _IS_IT_SAFE_HERE_RE.search(text) and not _NOT_ABOUT_NOW_RE.search(text):
        return [
            ("find_facility_or_topic", {"text": _WHO_DECIDES_SAFETY}),
            ("what_is_wrong_now", {"about": "fire"}),
            ("what_is_wrong_now", _there(text)),
        ]
    all_right = _is_it_all_right(text)
    if all_right:
        there = " upstairs" if upstairs.said(text) else ""
        return [("what_is_wrong_now", {"about": f"{all_right}{there}"}), look]
    if _ANY_LEAKS_RE.search(text) and not _NOT_ABOUT_NOW_RE.search(text):
        return [("what_is_wrong_now", {"about": "leak, flood"}), look]
    fails = _CONTROL_FAILS_RE.search(text)
    if fails and not re.search(r"\d", text) and not _NOT_ABOUT_NOW_RE.search(text):
        what = (fails.group("what") or fails.group("thing")).lower()
        read = {"ventilation": "co2", "humidity": "humidity"}.get(what, "temperature")
        return [
            ("read_now", {"place": "the building", "quantity": read}),
            ("what_is_wrong_now", {"about": _CONTROLS}),
        ]
    if _AN_IDEAL_RE.search(text) and not _OF_ONE_PLACE_RE.search(text):
        named = [q for q, said in _IDEAL_OF if re.search(rf"(?<!\w)(?:{said})(?!\w)", text, re.I)]
        return [("read_now", {"place": "the building", "quantity": q}) for q in named[:3]]
    if _AUTOMATE_RE.search(text):
        return [("what_can_be_done", {}), look]
    return []


#: Such a question about one room is answered from that room's sensors.
_IN_A_ROOM_RE = re.compile(
    r"\b(?:in|of|at)\s+(?:the\s+)?(?P<room>(?:rooms?\s+)?(?!pm\s?\d|co\s?2\b|"
    r"(?:last|past|next|about|under|over)\s+\d|\d{1,2}\s?[ap]m\b)[a-z]{0,6}[-. ]?\d[\w.]*)(?=\s|[?.!]|$)",
    re.IGNORECASE,
)
#: "Which equipment is out of service?": the status records, the outage log and the alarms each
#: know a part of it.
_THINGS = (
    r"(?:components?|equipment|assets?|systems?|plant|devices?|infrastructure|facilit(?:y|ies)|"
    r"amenit(?:y|ies)|services)"
)
_NOT_IN_USE = (
    r"(?:unavailable|out\s+of\s+(?:service|order|use|action)|down|degraded|off-?line|broken|"
    r"not\s+(?:working|available|operational)|failed|faulty|in\s+fault)"
)
#: The thing follows the question word, and no recorded state is named: "which coordination
#: functions have the system state 'degraded'?" is a filter on one register, and the overview of
#: faults answered it with a projector (BUG-1954).
_OUT_OF_USE_RE = one_sentence.compiled(
    rf"{_NAMES_A_STATE}.*\b(?:which|what|any|are|is|list|show)\s+(?:[\w-]+\s+){{0,2}}(?:{_THINGS}\b[^.?]{{0,60}}"
    rf"\b{_NOT_IN_USE}\b|{_NOT_IN_USE}\s+(?:[\w-]+\s+){{0,2}}{_THINGS}\b)",
    re.IGNORECASE | re.DOTALL,
)
_NOT_ABOUT_NOW_RE = re.compile(
    r"\b(?:why|caus(?:e|es|ed)|history|trends?|yesterday|last|often|usually|was|were|did|had|"
    r"weeks?|months?|years?|costs?|would|could|should|if|procedures?|policy)\b",
    re.IGNORECASE,
)
#: "Who looks after this building?"
_WHO_LOOKS_AFTER_IT_RE = re.compile(
    r"\bwho(?:['\u2019]?s)?\s+(?:is\s+)?(?:(?:looks?|looking)\s+after|runs?|running|manages?|managing|in\s+charge\s+of|"
    r"responsible\s+for|the\s+manager\s+of)\s+(?:the|this|our)\s+(?:whole\s+)?(?:building|place|site)\b",
    re.IGNORECASE,
)
_THE_BUILDING_NOW = (
    ("read_now", {"place": "the building", "quantity": "temperature"}),
    ("read_now", {"place": "the building", "quantity": "CO2"}),
)


#: "Which of those needs attention first?": it picks from what the answer before it named.
_OF_THOSE_RE = re.compile(
    r"\b(?:which|what|who|whose|how|when|where|is|are|any|all|does|do|did|has|have)\b.*"
    r"\b(?:those|these|them)\b|^\W*(?:(?:and|but|so)\W+)?which\s+(?:one\s+)?(?:is|was|needs?|comes?|"
    r"should|would|has|first)\b"
    # "Tell me more about the second one" was read as an order for an alert.
    r"|\bthe\s+(?:first|second|third|fourth|fifth|last|other|top|next)\s+(?:one|two|three)\b",
    re.IGNORECASE,
)
_OF_THOSE_CONTEXT = (
    "'Those' and 'them' are the things your last answer named. Its lookups have been repeated "
    "below: answer about those things, from their fields. Look up more only for what is asked "
    "about them and not there."
)
#: "Which of those is the worst?"
_THE_WORST_RE = re.compile(
    r"\b(?:worst|most\s+(?:serious|urgent|important|critical|pressing)|biggest\s+(?:risk|problem|worry|"
    r"concern)|matters?\s+(?:the\s+)?most)\b",
    re.IGNORECASE,
)
_THE_BIGGEST_CONTEXT = (
    "Which of them is the biggest, the cheapest or the like is for their fields to say: go by a "
    "field that holds a cost, a size or a count, and name it. If no field does, say in one sentence "
    "that the records do not hold it, and give what was asked for each of them, or for the first "
    "five of many. Never choose one yourself."
)
_THE_WORST_CONTEXT = (
    "The person asks which of them is the worst. Where the records give a priority, a risk or a "
    "severity, go by it and say so. Where they give none, name the one that is furthest past its "
    "date, with how many days late it is, say that this is why you name it, and that the records do "
    "not rank them themselves. Name one, and do not list them all again."
)


_THE_NTH_RE = re.compile(
    r"\b(?:the\s+)?(?P<nth>first|second|third|fourth|fifth|last)\s+(?:one|item|thing|point)\b"
    r"|\bnumber\s+(?P<n>[1-9]|one|two|three|four|five)\b(?!\s*\w*\s+of\b)",
    re.IGNORECASE,
)
_NTH = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1,
        "one": 0, "two": 1, "three": 2, "four": 3, "five": 4}  # fmt: skip
_AN_ITEM_RE = re.compile(r"^(?P<in>\s*)(?:[-*\u2022]|\d+[.)])\s+(?P<says>\S.*)$", re.MULTILINE)


def the_one_picked(question: str, answer: str) -> str:
    """The item of the last answer that "the second one" is, as a note to the model, or "".

    "Tell me more about the second one", said of a list of alarms, was read as the second lookup,
    and the whole of it was read out.
    """
    said = _THE_NTH_RE.search(question or "")
    items = [m for m in _AN_ITEM_RE.finditer(answer or "")]
    if not said or not items:
        return ""
    outer = min(len(m.group("in")) for m in items)
    items = [m for m in items if len(m.group("in")) == outer]
    word = (said.group("nth") or said.group("n")).lower()
    at = _NTH[word] if word in _NTH else int(word) - 1
    if at >= len(items):
        return ""
    says = re.sub(r"[*_`]+", "", items[at].group("says")).strip()[:300]
    return (
        f"'{said.group(0).strip()}' is this item of your last answer: \"{says}\". Answer about "
        "that one alone. Look it up by its name or place for what the list did not say."
    )


_WHICH_WOULD_YOU_RE = one_sentence.compiled(
    r"^\W*(?:(?:and|so|ok(?:ay)?)\W+)?which\b[^.?!]{0,30}\b(?:would|should|do)\s+(?:you|i|we)\b",
    re.IGNORECASE,
)


def _picks_from_its_answer(question: str, earlier: Sequence[Dict[str, Any]]) -> bool:
    """Whether a question is about the things the loop's own last answer named."""
    text = question or ""
    return bool(
        any(f.get("tool") in TOOL_NAMES for f in earlier)
        and len(text.split()) <= 14
        and (_OF_THOSE_RE.search(text) or in_full.THE_MOST_ONE_RE.search(text))
        # "Which of those would you fix first?" asks for a view, and orders no repair.
        and (_WHICH_WOULD_YOU_RE.match(text) or not _WANTS_DONE_RE.search(text))
    )


#: "When was the last fire alarm test?" The record is found by that name. Left to choose, the
#: model read the log of activations and gave a false alarm as the last test (BUG-1911).
_THE_LAST_CHECK_RE = one_sentence.compiled(
    r"^\W*when\s+(?:was|is|were|are)\s+(?:the\s+|our\s+)?(?:last|next|latest|most\s+recent)\s+"
    r"(?P<what>[^?.,;]*?\b(?:tests?|inspections?|checks?|services?|servicing|audits?|drills?|"
    r"calibrations?|maintenance|surveys?|reviews?|assessments?|clean(?:ing)?))"
    r"(?:\s+(?:due|done|held|completed|carried\s+out|planned|scheduled))?"
    r"(?:\s+and\s+(?:how|what|who|did|was)\b[^?]*)?\W*$",
    re.IGNORECASE,
)
#: "Are the emergency lights being tested?" was answered yes from one approval, with the monthly
#: test open since October (BUG-2026).
_IS_IT_CHECKED_RE = one_sentence.compiled(
    r"^\W*(?:is|are|has|have|does|do|did)\s+(?:the\s+|our\s+|any(?:one|body)\s+)?"
    r"(?P<what>[^?.,;]{3,60}?)\s+(?:(?:still|really|regularly|actually|properly|ever|get|gets|"
    r"been|being)\s+)*(?:tested|inspected|serviced|checked|maintained|calibrated|audited|surveyed)\b",
    re.IGNORECASE,
)
_POINTS_BACK_RE = re.compile(r"\b(?:its|their|that|this|those|these|it|them)\b", re.IGNORECASE)


def _asks_why(question: str, earlier: Sequence[Dict[str, Any]]) -> bool:
    """Whether the turn asks the reason of what the loop answered just before."""
    text = question or ""
    return any(f.get("tool") in TOOL_NAMES for f in earlier) and bool(
        _BARE_WHY_RE.match(text)
        or (_REASON_RE.search(text) and len(text.split()) <= 12 and not re.search(r"\d", text))
    )


#: "A quieter room" is quieter than the one just spoken of.
_MORE_OR_LESS_RE = re.compile(
    r"\b(quieter|cooler|colder|warmer|hotter|fresher|brighter|darker|emptier|bigger|larger|smaller|"
    r"(?:less|more)\s+(?:busy|noisy|crowded|stuffy|humid|quiet|spacious))\b(?!\s+than\b)",
    re.IGNORECASE,
)


#: What a comparative is read from. Told only what "quieter" was measured against, the model
#: ranked rooms by the CO2 it had just been asked about.
_READ_FROM = (
    ("noise", r"quiet|nois"),
    ("temperature", r"cool|cold|warm|hot"),
    ("CO2", r"fresh|stuffy"),
    ("illuminance", r"bright|dark"),
    ("humidity", r"humid"),
    ("the number of people", r"busy|crowded|empt"),
    ("the size or the seats", r"big|large|small|spacious"),
)


#: What a feeling can be read from. A stuffy room is one with much CO2, or a warm one.
_FEELING_READ_FROM = (
    ("CO2", r"stuffy"),
    ("temperature", r"stuffy|hot|warm|boiling|cold|freezing|chilly|cool"),
    ("noise", r"nois|loud"),
    ("illuminance", r"dark|dim|bright|glar"),
    ("humidity", r"humid|\bdry"),
)


#: The comparatives that a LOW figure makes true: quiet is little noise, fresh is little CO2.
_A_LOW_FIGURE_RE = re.compile(r"quieter|cooler|colder|darker|emptier|fresher|more quiet")
_THE_SAME_FLOOR_RE = re.compile(r"\b(?:same|this|that|my|its)\s+(?:floor|level|storey)\b", re.I)
_A_FLOOR_RE = re.compile(r"\b(?:floor|level)\s+-?\d+\b|\b(?:ground|first|second|third|fourth|fifth|top)\s+floor\b", re.I)  # fmt: skip
_ANOTHER_TIME_RE = re.compile(
    r"\b(?:tomorrow|yesterday|last|this\s+(?:morning|afternoon|evening|week|month)|tonight|at\s+\d|"
    r"usually|normally|on\s+\w+day)\b",
    re.IGNORECASE,
)


def _the_comparison(question: str, earlier: Sequence[Dict[str, Any]]) -> List[Tuple[str, Dict]]:
    """The two lookups "is there a quieter room?" needs: the place's own figure, and the order.

    Left to the model, it read four rooms by their numbers and said that the first had no reading,
    which it had not looked for (BUG-1930).
    """
    more = _MORE_OR_LESS_RE.search(question or "")
    place = one_place_before({EARLIER_KEY: list(earlier)}) if more else ""
    if (
        not place
        or _ANOTHER_TIME_RE.search(question)
        or not re.search(r"\brooms?\b", question, re.I)
    ):
        return []
    word = " ".join(more.group(1).lower().split())
    of = next((quantity for quantity, stem in _READ_FROM if re.search(stem, word)), "")
    if not of or of.startswith("the size"):
        return []
    low = _A_LOW_FIGURE_RE.search(word) or (word.startswith("less") and "quiet" not in word)
    ranking: Dict[str, Any] = {
        "quantity": of,
        "order": "lowest first" if low else "highest first",
    }
    floor = _A_FLOOR_RE.search(question)
    if floor:
        ranking["floor"] = floor.group(0)
    elif _THE_SAME_FLOOR_RE.search(question):
        ranking["floor"] = f"the floor of {place}"
    return [("read_now", {"place": place, "quantity": of}), ("rank_places", ranking)]


#: "What should I fix first?", "the three things to spend money on first": it rests on what is
#: wrong and on what is due, and neither is a word of the question.
_WHAT_FIRST_RE = one_sentence.compiled(
    r"\b(?:what|which|where)\b[^.?!]{0,60}\b(?:(?:should|must|do|would)\s+(?:i|we|you)|"
    r"(?:i|we|you)\s+(?:should|must|(?:need|ought)\s+to))\s+(?:\w+\s+){0,2}"
    r"(?:fix|spend|repair|tackle|prioriti[sz]e|deal\s+with|do|replace|invest|start\s+with|focus\s+on|"
    r"look\s+at|sort|worry\s+about|be\s+worried\s+about|handle|address|check|see\s+to|"
    r"attend\s+to|concentrate\s+on)\b[^.?!]{0,40}\b(?:first|next|most(?:\s+urgently)?)\b|"
    r"\b(?:any\s?thing|something|any\s+(?:jobs|issues|problems))\b[^.?!]{0,30}\b(?:i|we)\s+(?:should|must|"
    r"need\s+to|ought\s+to)\s+(?:\w+\s+)?(?:look\s+at|deal\s+with|do|know|check|see|sort|fix|worry\s+about|"
    r"chase|be\s+aware\s+of)\b[^.?!]{0,20}\b(?:first|today|this\s+morning|before\s+i\s+start)\b|"
    r"\bwhat\b[^.?!]{0,40}\bneeds?\s+(?:(?:my|our|your|the|most|immediate|urgent)\s+)*attention\b|"
    r"\bwhat(?:['\u2019]?s|\s+is|\s+are)\s+(?:the\s+)?most\s+(?:urgent|pressing)\b|"
    r"^\W*what\s+(?:worries|concerns|bothers)\s+you\s+(?:the\s+)?most\b|"
    r"\bwhat\s+should\s+(?:i|we)\s+(?:ask|raise\s+with|say\s+to|bring\s+up\s+with|tell)\s+(?:the\s+|our\s+)?"
    r"(?:facilit\w+|estates|maintenance|building)\s+(?:team|people|manager|staff)\b|"
    r"^\W*where\s+(?:do|should|shall|would)\s+(?:i|we)\s+(?:start|begin)(?:\s+(?:today|tonight|now|first|this\s+"
    r"(?:morning|afternoon|evening|shift|week)))?\W*$",
    re.IGNORECASE,
)
#: A round of the building at the end of a day goes to the rooms that were used.
_A_ROUND_RE = re.compile(
    r"\b(?:tonight|this\s+evening|(?:my|this|our)\s+(?:shift|round))\b", re.IGNORECASE
)


def _used_most_today(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The rooms with the most people today, for "where do I start tonight?".

    It was answered with the bookings of the next day (6.1 of the fourteenth set, BUG-2437).
    """
    if not _A_ROUND_RE.search(question or ""):
        return []
    from orchestrator.services.requested_interval import building_local_now

    now = building_local_now()
    return [("rank_places", {"quantity": "people", "order": "highest first", "statistic": "highest",
                             "start": f"{now:%Y-%m-%d} 00:00", "end": f"{now:%Y-%m-%d %H:%M}"})]  # fmt: skip


#: "Which of those would you fix first?": what they are was said in the answer before.
_SOME_BEFORE_RE = re.compile(
    r"\b(?:those|these|them|of\s+(?:the|your)\s+\w+|that\s+list|(?:two|three|four|five|\d)\s+ones?)\b",
    re.IGNORECASE,
)


_WHAT_FIRST_CONTEXT = (
    "The person asks what comes first. What is past its date and everything recorded as wrong now "
    "have been looked up below. Put what keeps people safe first: a lapsed check of fire, water "
    "hygiene, lifts or electricity, or an alarm of high priority. Then what people need and cannot "
    "use, then high priority work, then the rest. Give the one or the few things asked for, each "
    "with its date or its place and the reason it comes there, and not every line of the lookups. "
    "Where the rooms with the most people today are given, somebody is about to go round the "
    "building: begin with what is out of use and those rooms, and leave paperwork to one line."
)


#: "What temperature is it meant to be?": what is usual is not what is meant.
_MEANT_TO_BE_RE = re.compile(
    r"\bwhat\s+(?P<q>temperature|humidity|co2|noise|light|sound|air\s+quality)(?:\s+levels?)?\s+"
    r"(?:(?:is|are)\s+(?:it|they|we|this|that|the\s+\w+|rooms?|offices?|\w+\s+rooms?)\s+(?:meant|supposed)|"
    r"(?:should|ought)\s+(?:it|they|we|this|that|the\s+\w+|rooms?|offices?))\b"
    r"|\bwhat\s+(?:should|ought)\s+(?:the\s+)?(?P<q2>temperature|humidity|co2|noise|light|sound)\b",
    re.IGNORECASE,
)
_MEANT_TO_BE_CONTEXT = (
    "The person asks what it is meant to be, and not what it is or usually is. Give the "
    "recommended range of the reading below with its source. If a document or a record states a set "
    "point or a limit for this place or for the building, give that first; if none does, say that "
    "no set point is recorded. Add how the place stands to it now in half a sentence."
)


def _what_it_is_meant_to_be(
    question: str, earlier: Sequence[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """What holds the range and the set point of a quantity, for the place talked of.

    "What temperature is it meant to be?" was answered with what floor 0 usually is (BUG-2397).
    """
    said = _MEANT_TO_BE_RE.search(question or "")
    if not said:
        return []
    quantity = " ".join((said.group("q") or said.group("q2")).lower().split())
    quantity = {"light": "illuminance", "sound": "noise", "air quality": "co2"}.get(
        quantity, quantity
    )
    room = _IN_A_ROOM_RE.search(question)
    where = _A_FLOOR_RE.search(question)
    places = [str((f.get("arguments") or {}).get("place") or "") for f in earlier]
    place = (
        room.group("room")
        if room
        else where.group(0) if where else next((p for p in reversed(places) if p), "the building")
    )
    return [
        ("read_now", {"place": place, "quantity": quantity}),
        ("search_documents", {"query": f"{quantity} set point or limit for rooms"}),
    ]


#: "What's getting worse?", of nothing in particular.
_GETTING_WORSE_RE = re.compile(
    r"^\W*(?:(?:and|so|ok(?:ay)?|but)\W+)?(?:what(?:['\u2019]?s|\s+is|\s+has\s+been)|is\s+any\s?thing|"
    r"are\s+any\s+things|has\s+any\s?thing)\s+(?:been\s+)?(?:getting|got(?:ten)?|becoming|going|gone|"
    r"trending)\s+(?:any\s+)?(?:worse|downhill|backwards|the\s+wrong\s+way)\b"
    r"(?:\s+(?:in|at|around|with|here)?\s*(?:the\s+|this\s+|our\s+)?(?:building|site|place|lately|recently|"
    r"here|overall)?)?\W*$",
    re.IGNORECASE,
)
_GETTING_WORSE_CONTEXT = (
    "The person asks what is getting worse in the building, of nothing in particular. How many "
    "alarms, repairs and the rest began in the last four weeks and in the four before, what is "
    "past its date, and the air and the electricity against the weeks before have been looked up "
    "below. Name two or three things that got worse by these figures, the clearest first, each "
    "with both of its figures. A reading that rose and is still inside its recommended range got "
    "no worse: do not name it. If nothing did, say so, and say what is past its date."
)


def _what_is_getting_worse() -> List[Tuple[str, Dict[str, Any]]]:
    """What shows whether a building is getting worse: its logs, its dates, its air, its meter.

    It was answered with "the indoor temperature is getting worse", 22.26 °C for 21.55 °C, which
    is as comfortable, while seven safety checks had lapsed (BUG-2388).
    """
    from orchestrator.services.requested_interval import building_local_now

    now = building_local_now()
    since = f"{now - timedelta(days=28):%Y-%m-%d}"
    four_weeks = {"place": "the building", "start": since, "end": f"{now:%Y-%m-%d %H:%M}"}
    return [
        ("what_changed", {"since": since}),
        ("what_is_due", {"days_ahead": 7}),
        ("compare_with_usual", {"quantity": "CO2", **four_weeks}),
        ("compare_with_usual", {"quantity": "electricity", **four_weeks}),
    ]


#: "How long has the oldest one been open?", said of jobs.
_THE_OLDEST_OPEN_RE = one_sentence.compiled(
    r"\bhow\s+(?:long|old)\b[^.?!]{0,40}\b(?:oldest|longest|earliest)\b|"
    r"\b(?:oldest|earliest|longest[\s-](?:open|running|standing|waiting|outstanding))\b[^.?!]{0,30}\b(?:open|"
    r"jobs?|orders?|repairs?|tickets?|outstanding|unfinished|waiting)\b|"
    r"\b(?:been|stood|waited)\s+(?:open|waiting|outstanding|unfinished)\s+(?:the\s+)?longest\b",
    re.IGNORECASE,
)
_A_JOB_RE = re.compile(
    r"\bwork\s*-?\s*orders?\b|\b(?:jobs?|repairs?|tickets?|maintenance)\b", re.IGNORECASE
)


def _the_longest_open(
    question: str, full: str, earlier: Sequence[Dict[str, Any]] = ()
) -> List[Tuple[str, Dict[str, Any]]]:
    """The jobs that are not finished, whose lookup gives the one that has been open longest.

    "How long has the oldest one been open?" was answered with a job that was finished in August:
    the table was asked for the first row, and nothing said that the row had to be open (BUG-2383).
    """
    from orchestrator.services.requested_interval import building_local_now

    said = f"{question} {full}"
    if not _THE_OLDEST_OPEN_RE.search(question or ""):
        return []
    # "The oldest one", after a list of late checks and of jobs, is either of the two.
    mixed = [f for f in earlier if f.get("tool") in ("what_is_due", "what_is_wrong_now")]
    dues = [("what_is_due", dict(f.get("arguments") or {})) for f in mixed if "due" in f["tool"]]
    if not _A_JOB_RE.search(said) and (not mixed or _OTHER_THAN_A_JOB_RE.search(said)):
        return []
    # Said in full it may name a job, which is one reading of "the oldest one".
    dues = [] if _A_JOB_RE.search(question) else dues[:1]
    now = f"{building_local_now():%Y-%m-%d %H:%M}"
    where = _A_FLOOR_RE.search(said)
    asked = {"kind": "work order", "start": now, "end": now}
    return [*dues, ("query_events", {**asked, "place": where.group(0)} if where else asked)]


_OTHER_THAN_A_JOB_RE = re.compile(
    r"\b(?:alarms?|incidents?|permits?|outages?|contracts?|complaints?|doors?|windows?)\b",
    re.IGNORECASE,
)
_THE_OLDEST_CONTEXT = (
    "The person asks how long the oldest has been open. The job that has been open longest is "
    "'open_the_longest' in the work orders, with its days; a check that is past its date is late, and "
    "not open. Say how long that job has been open, since when, what it is and where. Where late "
    "checks were looked up too, add in one sentence the one furthest past its date."
)


#: "What's on the risk register?": its rows. A search gave their ids and dates and no subject.
_ON_THE_REGISTER_RE = re.compile(
    r"\b(?:what(?:['\u2019]?s|\s+is|\s+do\s+(?:we|you)\s+have)|show\s+(?:me|us)|list|read\s+(?:me|us))\s+"
    r"(?:(?:everything|all|the\s+(?:items|rows|entries|things))\s+)?(?:(?:on|in)\s+)?(?:the|our|your|this\s+"
    r"building['\u2019]?s)\s+(?P<of>[a-z][a-z\s&-]{2,40}?\s+(?:register|log\s?book))\b",
    re.IGNORECASE,
)
_NOT_A_REGISTER_RE = re.compile(r"\b(?:cash|electoral|school|same|other|whole)\b", re.IGNORECASE)

#: "Any rooms I should skip today?", asked by who works from room to room.
_ROOMS_TO_LEAVE_RE = one_sentence.compiled(
    r"\b(?:any|which|what)\s+(?:rooms?|areas?|spaces?|places?|floors?)\b[^.?!]{0,30}\b(?:(?:skip|leave\s+"
    r"(?:out|alone|till\s+later|until\s+later)|miss\s+out)\b|(?:avoid|stay\s+out\s+of|keep\s+out\s+of|"
    r"(?:not|n['\u2019]?t)\s+(?:go\s+(?:into|in)|enter|clean|do))\b[^.?!]{0,20}\b(?:today|tonight|tomorrow|"
    r"this\s+(?:morning|afternoon|evening|shift)|on\s+my\s+(?:round|shift)))\b",
    re.IGNORECASE,
)
_ROOMS_TO_LEAVE_CONTEXT = (
    "The person works from room to room and asks which to leave out today. What is closed or out of "
    "use, what a register says about rooms that are not to be entered or cleaned, and the rooms in "
    "use now have been looked up below. Name the rooms with their reason and, where one is given, "
    "until when. A room somebody is in now is one to come back to, and not one to skip."
)


def _rooms_to_leave(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What says that a room is not to be entered today: closures, registers, who is in it."""
    in_use = {"quantity": "people", "of": "rooms", "order": "highest first", "top": 10}
    now = [] if re.search(r"\btomorrow\b", question, re.I) else [("rank_places", in_use)]
    return [
        ("what_is_wrong_now", {}),
        (SEARCH, {"text": "cleaning tasks suspended, rooms closed, access restricted"}),
        *now,
    ]


#: "I start working here on Monday, what do I need to do first?" was told which shutters are due.
_NEW_HERE_RE = one_sentence.compiled(
    r"\b(?:start(?:s|ed|ing)?|beg[iau]n(?:s|ning)?|join(?:s|ed|ing)?|new|first\s+(?:day|week))\b"
    r"[^.?!]{0,40}\b(?:here|building|job|work(?:ing)?|starter|staff|employee|student|team)\b",
    re.IGNORECASE,
)
#: Somebody who cannot use the stairs, or a way in that needs none.
_WITHOUT_STAIRS_RE = re.compile(
    r"\bwheel\s*chairs?\b|\bstep[\s-]*free\b|\bmobility\b|\bdisabled\b|\bcrutches\b|"
    r"\b(?:can(?:no|['\u2019])t|unable\s+to)\s+(?:use|climb|manage|take)\s+(?:the\s+)?stairs\b|"
    r"\baccessib(?:le|ility)\b",
    re.IGNORECASE,
)
_WAYS_WITHOUT_STAIRS = "lift, step-free entrance"


def with_the_state_of_the_lifts(
    question: str, known: List[Tuple[str, Dict[str, Any]]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """The lookups, and what is out of use of the ways without stairs when one is asked for.

    "A visitor who uses a wheelchair is coming" was told that lifts serve every floor, on a day
    the passenger lift was out of service (BUG-2143). 5 in 100 questions of the bank are such.
    """
    if not _WITHOUT_STAIRS_RE.search(question or ""):
        return known
    if any(tool == "what_is_wrong_now" for tool, _ in known):
        return known
    return [("what_is_wrong_now", {"about": _WAYS_WITHOUT_STAIRS}), *known]


def _than_what(question: str, bus: Dict[str, Any]) -> str:
    """What a comparative without a "than" is measured against, for the model, or "".

    "Is there a quieter room on the same floor?" was answered "Yes: after Room 3.08 itself, the
    next quietest is 3.09", asked from 3.08 (BUG-1912).
    """
    more = _MORE_OR_LESS_RE.search(question or "")
    place = one_place_before(bus) if more else ""
    if not place:
        return ""
    word = " ".join(more.group(1).lower().split())
    of = next((quantity for quantity, stem in _READ_FROM if re.search(stem, word)), "")
    return (
        f"'{word}' is about {of}, whatever was asked about before, and means {word} than {place}. "
        f"Read {place} as well, for the same time (now, unless one is named). Only a "
        f"place whose own figure makes it {word} than {place} counts, and the answer gives both "
        f"figures. If there is none, the answer is no: do not offer the next one."
    )


#: "Who should I contact about the lift?": the building's own topics give the desk and its number,
#: and the register of the lift only the role that looks after it.
_WHO_TO_CONTACT_RE = re.compile(
    r"\bwho(?:m)?\s+(?:should|do|can|could|must|would)\s+(?:i|we)\s+(?:\w+\s+){0,2}(?:contact|call|"
    r"tell|report|speak|talk|ask|phone|ring|e-?mail|inform|notify)\b"
    r"|\bhow\s+(?:do|can|should)\s+(?:i|we)\s+(?:report|contact|raise|log)\b",
    re.IGNORECASE,
)


_AN_ALERT_RE = re.compile(
    r"\b(?:alerts?|notifications?|notif(?:y|ied)|alerted|warned)\b(?!\s+(?:log|history|list)\b)",
    re.IGNORECASE,
)
_AN_ALARM_RE = re.compile(r"\b(?:alarms?|fire|smoke|emergency|went\s+off|gone\s+off)\b", re.I)


def _whom_for_an_alert(question: str, full: str = "") -> bool:
    """Whether it asks whom to contact to have an alert set, which is done in this chat.

    "If I want to set that up, who do I contact?", after a talk about being told when the break
    area is quiet, was sent to the helpdesk with the number to ring.
    """
    from . import watch

    said = f"{question or ''} {full or ''}"
    return bool(
        _WHO_TO_CONTACT_RE.search(question or "")
        and _AN_ALERT_RE.search(said)
        and not _AN_ALARM_RE.search(said)
        and watch.enabled()
    )


_SET_IT_HERE_CONTEXT = (
    "The person asks whom to contact to have an alert set up. Nobody has to be contacted: somebody "
    "who is signed in sets it here, in this chat. Say that first. Then give the sentence to type, "
    'written for the very case they talk of: "alert me when ..." with the place and a figure '
    "(for how full a place is, a number of people and not a percentage). Then say how they are "
    "told, as the look-up below gives it. Give no telephone number and no address."
)


_WHOM_TO_RING_CONTEXT = (
    "The person asks whom to contact. Say first whom to contact and how, for this kind of problem "
    "and at the time they name (the number for nights and weekends is often another one), as the "
    "building's documents or records give it. {danger}If they describe a fault, end with this "
    'sentence and no other of its kind: To have me record it, say "log a fault for it".'
)
#: "Who do I ask then?", of a coffee machine and of the timetable, ended with the emergency services.
_A_DANGER_RE = re.compile(
    r"\b(?:danger\w*|emergenc\w+|unsafe|safe(?:ty)?|fire|smoke|burn\w*|gas|leak\w*|flood\w*|injur\w+|"
    r"hurt|ill|unwell|collaps\w+|faint\w*|trapped|stuck|shock|sparks?|sparking|threat\w*|attack\w*|"
    r"intruder|weapon|alarm)\b",
    re.IGNORECASE,
)


def _whom_to_ring(asked: str) -> str:
    """How "who do I call?" is answered; the emergency services only where there may be a danger."""
    first = "Say that if somebody is in danger the emergency services are rung first. "
    return _WHOM_TO_RING_CONTEXT.format(danger=first if _A_DANGER_RE.search(asked or "") else "")


#: "Is the wifi down on floor 3?", "when will the lift be fixed?": the log of outages and the
#: status records say it. Looked for as a record called "wifi", nothing was found, with an outage
#: of it open on that floor (BUG-1965).
_WORKS_OR_NOT_RE = one_sentence.compiled(
    # "Is that lift working?", said in full, was "is the lift from the ground floor to the second
    # floor working?", and a late inspection was told as "not currently compliant" (BUG-2398).
    r"^\W*(?:is|are)\s+(?:the|any|our|all|that|this|those|these)\s+(?:[\w/-]+\s+){1,12}?(?:down|broken|"
    r"working|faulty|offline|out\s+of\s+(?:order|use|service|action)|fixed|repaired)\b"
    r"|\bwhen\s+(?:will|is|are)\s+(?:the|it|they)\b(?:[^.?!]|\.(?=\d)){0,40}\b(?:fixed|repaired|mended|"
    r"back\s+(?:in|on|up)|working\s+again)\b",
    re.IGNORECASE,
)

#: "What needs doing this week?": every register of tests, services and cleaning holds a part of
#: the answer (FEAT-1966).
_WHAT_IS_DUE_RE = re.compile(
    r"\bwhat\s+(?:else\s+)?needs?\s+(?:doing|to\s+(?:be|get)\s+done)\b"
    r"|\bwhat(?:\s+(?:else\s+)?(?:is|are)|'s|\u2019s)\s+(?:(?:currently|now)\s+)?"
    r"(?:(?:over)?due|outstanding)\b(?!\s+to\b)"
    r"|\b(?:is|are)\s+(?:there\s+)?(?:any(?:thing)?|something)\s+(?:(?:over)?due|late|running\s+late|"
    r"behind(?:\s+schedule)?)\b(?!\s+to\b)"
    r"|\bwhat(?:\s+(?:else\s+)?is|['\u2019]s|\s+else)\s+(?:running\s+)?(?:late|behind\s+schedule)\b"
    r"|\bwhat\s+(?:maintenance|checks?|inspections?|tests?|servicing|work)\s+(?:is|are)\s+"
    r"(?:(?:over)?due|coming\s+up)\b(?!\s+to\b)"
    # "Which assets are overdue for maintenance?" was read from one register's own state field.
    r"|\b(?:which|what|how\s+many)\s+(?:[\w-]+\s+){1,4}?(?:is|are)\s+(?:currently\s+|now\s+)?overdue\b"
    # "Which risk assessments need doing before February?" was searched for, and one that was
    # overdue was left out (BUG-2406).
    r"|\b(?:which|what|any|how\s+many)\s+(?!rooms?\b|floors?\b)(?:[\w-]+\s+){1,4}?(?:needs?\s+(?:doing|"
    r"re-?doing|review\w*|renew\w*|servicing|testing|inspecting|carrying\s+out|to\s+be\s+(?:re-?done|done|"
    r"review\w*|renew\w*|servic\w*|test\w*|inspect\w*|carried\s+out))|(?:(?:is|are|falls?|comes?)\s+due))\b"
    r"(?!\s+to\b)"
    r"|\b(?:which|what|any|how\s+many)\s+(?:[\w-]+\s+){0,3}?(?:checks?|inspections?|tests?|services?|"
    r"examinations?|assessments?|certificates?)\s+(?:have|has)\s+(?:lapsed|expired|been\s+missed|gone\s+past|"
    r"passed\s+(?:their|its))\b"
    # "Which ones are outstanding?" after four fire doors was answered with one (BUG-2449).
    r"|\b(?:which|what|how\s+many)\s+(?!(?:[\w-]+\s+){0,2}?(?:jobs?|orders?|repairs?|faults?|problems?|"
    r"issues?|defects?|tickets?|requests?|actions?|alarms?|invoices?|payments?)\b)(?:[\w-]+\s+){1,4}?(?:is|are)\s+"
    r"(?:still\s+|currently\s+)?(?:outstanding|(?:still\s+)?to\s+be\s+(?:inspected|tested|checked|serviced))\b"
    r"|\bhave\s+(?:all\s+)?(?:(?:of\s+)?(?:the|our)\s+)?(?:[\w-]+\s+){1,4}?been\s+(?:inspected|tested|checked|"
    r"serviced|examined)\b(?=\W*$)"
    # "What needs a statutory inspection in January?" was answered from one register of five, and
    # the lift whose examination was two weeks late was left out.
    r"|\bwhat\s+needs?\s+(?:an?\s+|its\s+|their\s+)?(?:[\w-]+\s+){0,3}?(?:inspections?|examinations?|"
    r"servic(?:e|ing)|test(?:s|ing)?|check(?:s|ing)?|certificat\w+|inspecting|examining)\b",
    re.IGNORECASE,
)
_ONES_BEFORE_RE = re.compile(r"\b(?:ones?|of\s+(?:them|those|these))\b", re.IGNORECASE)
_BEEN_DONE_RE = re.compile(
    r"\bhave\s+(?:all\s+)?(?:(?:of\s+)?(?:the|our)\s+)?(?P<what>(?:[\w-]+\s+){1,4}?)been\s+"
    r"(?:inspected|tested|checked|serviced|examined)\b",
    re.IGNORECASE,
)
_FULL_BINS_RE = one_sentence.compiled(
    r"\b(?:which|what|any|are|is)\b[^.?!]{0,40}\bbins?\b[^.?!]{0,30}\b(?:full\w*|empti\w+|overflow\w*)\b"
    r"|\b(?:full\w*|empti\w+|overflowing)\s+bins?\b",
    re.IGNORECASE,
)
#: "What spare parts are running low?", "what do we need to reorder?": the amounts in the stock.
_RUNNING_LOW_RE = one_sentence.compiled(
    r"\b(?:parts?|spares?|supplies|consumables|stock|materials?|items?|we|cleaning\s+products?)\b"
    r"[^.?!]{0,30}\b(?:running\s+(?:low|out)|low\s+on|out\s+of\s+stock|(?:need(?:s|ed)?\s+)?(?:to\s+)?"
    r"(?:re-?order|re-?stock)(?:ed|ing)?)\b"
    r"|\b(?:low|short)\s+(?:on|of|in)\s+(?:stock|spares?|supplies|parts?)\b|\blow\s+stock\b",
    re.IGNORECASE,
)
#: The kind of work that is due: "overdue for maintenance" was answered with 197 of everything,
#: the waste collection points and the approvals among them.
_DUE_FOR_RE = re.compile(
    r"\b(?:over)?due\s+(?:for\s+)?(?:an?\s+|its\s+|their\s+)?(?P<work>maintenance|servic|inspect|test|"
    r"clean|renewal|review|examin)|\bwhat\s+(?P<asked>maintenance|inspect|test|servic)|"
    r"\bwhat\s+needs?\s+(?:an?\s+|its\s+|their\s+)?(?P<needed>(?:(?!\w+ing\b)[\w-]+\s+){0,2}?(?:inspection|"
    r"examination|servic|test|certificat))",
    re.IGNORECASE,
)
_WHAT_IS_OVERDUE_RE = re.compile(
    r"\b(?:which|what|any|how\s+many)\s+(?P<what>(?:[\w-]+\s+){1,4}?)(?:(?:is|are)\s+(?:currently\s+|now\s+)?"
    r"(?:over)?due|(?:falls?|comes?)\s+due|needs?\s+(?:to\s+be|carrying|(?:re-?)?doing|\w+ing)|"
    r"(?:have|has)\s+(?:lapsed|expired|been\s+missed|gone\s+past|passed)|(?:is|are)\s+(?:still\s+|currently\s+)?"
    r"(?:outstanding|to\s+be\s+\w+ed))\b",
    re.IGNORECASE,
)
_OF_ANY_KIND_RE = re.compile(
    r"^(?:the|of|our|your|my|these|those|this|that|its|assets?|checks?|tests?|inspections?|items?|things?|"
    r"tasks?|jobs?|work|records?|ones?|else|other|building|safety|maintenance|equipment|there)$"
)


def _overdue_of_what(question: str) -> str:
    """The subject in "what fire safety checks are overdue?", or ""."""
    said = _WHAT_IS_OVERDUE_RE.search(question or "") or _BEEN_DONE_RE.search(question or "")
    words = said.group("what").lower().split() if said else []
    return " ".join(words) if any(not _OF_ANY_KIND_RE.match(w) for w in words) else ""


#: "Are there any open faults on that floor?": alarms, outages and status records each hold some.
_OPEN_FAULTS_RE = re.compile(
    r"\b(?:any|which|what|how\s+many|the)\s+(?:open|current|outstanding|active|unresolved)\s+"
    r"(?:faults?|problems?|issues?|defects?)\b"
    # "What faults are open on floor 3?" was answered from two registers of the seven.
    r"|\b(?:any|which|what|how\s+many)\s+(?:faults?|problems?|issues?|defects?)\s+(?:is|are)\s+"
    r"(?:there|(?:still\s+|currently\s+)?(?:open|outstanding|active|unresolved))\b",
    re.IGNORECASE,
)
#: Where a person comes in is the ground floor of the walking times.
_THE_WAY_IN_RE = re.compile(
    r"\b(?:entrance|reception|front\s+door|outside|street)\b", re.IGNORECASE
)
_AN_END_RE = re.compile(
    r"\b\d{1,2}\.\d+\w?\b|\b(?:floor|level)\s+\d{1,2}\b|\b(?:(?:top|ground|first|second|third|"
    r"fourth|fifth|sixth|seventh|eighth|ninth|tenth)|\d{1,2}(?:st|nd|rd|th))\s+(?:floor|level)\b",
    re.IGNORECASE,
)


def _the_two_ends(question: str) -> Dict[str, str]:
    """Where a walk begins and ends, as the question says it; the lookup makes floors of them."""
    ends = list(dict.fromkeys(m.group(0) for m in _AN_END_RE.finditer(question or "")))
    if _THE_WAY_IN_RE.search(question or ""):
        ends = ["0", *ends]
    if len(ends) >= 2:
        return {"fromFloor": ends[0], "toFloor": ends[1]}
    return {"toFloor": ends[0]} if ends else {}


_A_MONTH_RE = re.compile(r"\bmonth\b", re.IGNORECASE)

_AS_OF_NOW_RE = re.compile(
    r"\s*\b(?:right(?:\s+now)?|(?:just\s+)?now|at\s+the\s+moment|currently|today)\s*$",
    re.IGNORECASE,
)
_THAT_PLACE_RE = re.compile(
    r"^(?:for\s+|in\s+|on\s+)?(?:(?:that|this|the\s+same)\s+(?:room|floor|lab|office|place|space|area|"
    r"zone|building\s+part)|there|here|it)$",
    re.IGNORECASE,
)
#: "What air-quality data do you have, and how far back?" asks what there is, not what it reads.
_WHAT_DATA_RE = re.compile(
    r"\bwhat\s+(?P<a>(?:(?!sort|kind|type|other)[\w-]+\s+){0,3}?)(?:(?:sort|kind|type)s?\s+of\s+)?"
    r"(?:data|readings|measurements)\s+(?:do|does|is|are)\s+"
    r"(?:you|we|there|the\s+(?:building|system)|it|available|recorded|collected|stored|held)\b"
    r"(?:\s+(?:have|hold|keep|record|collect|store|available|there)){0,2}"
    r"(?:\s+(?:on|about|for)\s+(?P<b>(?!this|the\s+building)[\w-]+(?:\s+(?!and\b)[\w-]+){0,2}))?"
    r"|\b(?:need|want|after|looking\s+for)\s+(?:some\s+|the\s+|your\s+)?(?P<c>[\w-]+(?:\s+[\w-]+)?)\s+"
    r"(?:data|readings|measurements)\b[^?]{0,60}[.,;:]\s*what\s+(?:have\s+you\s+got|do\s+you\s+have|"
    r"is\s+there)\b"
    r"|\bhow\s+far\s+back\b",
    re.IGNORECASE,
)

#: "What did we spend on maintenance this year?": the cost lines hold it. Looked for among the
#: work orders, which have no cost, it was said not to be recorded (BUG-1973).
_WHAT_WAS_SPENT_RE = one_sentence.compiled(
    r"\b(?:spend|spent|spending|overspen\w+)\b(?:[^.?!]{0,30}?\bon\s+(?:the\s+)?"
    r"(?P<on>(?!time\b|average\b)[\w-]+(?:\s+(?!this\b|last\b|in\b|so\b|per\b|since\b|during\b|for\b|over\b|"
    r"and\b|compared\b)[\w-]+){0,2}))?",
    re.IGNORECASE,
)

#: "Is the building open today?" rests on two records, what is normal and what overrides it, and
#: the second is the one no model thinks to read (BUG-1958). A window or a work order that is
#: open is another question.
_IS_IT_OPEN_RE = re.compile(
    r"\b(?:opening|closing)\s+(?:hours?|times?)\b"
    r"|\b(?:building|site|campus|place|library|reception|floors?(?:\s+\d+)?|you)\s+"
    r"(?:(?:is|are|be|will|now|still|currently|normally|usually|officially)\s+){0,2}"
    r"(?:open|opens|reopens?|closed|closes?|shut|shuts)\b"
    # "Can you open the vents?" is told when the building is open, and that it is closed.
    r"(?!\s+(?:the|a|an|my|our|your|that|this|those|these|it|them|some|all|any|up\s+the)\b)"
    r"(?!\s+(?:plan|loop|work|tickets?|alarms?|faults?|orders?))"
    r"|\bis\s+it\s+(?:open|closed|shut)\b"
    r"(?=\s*\?|\s+(?:again|today|tonight|tomorrow|on|at|over|during|this|for)\b)"
    r"|\b(?:planned|upcoming|any|current)\s+(?:\w+\s+)?closures?\b"
    r"|\bclosures?\s+(?:are\s+)?(?:planned|scheduled|coming)\b"
    r"|\b(?:can|may|could)\s+(?:i|we|anyone|anybody|people|visitors)\s+(?:still\s+|just\s+|simply\s+)?"
    r"(?:(?:come|get|go|walk)\s+(?:straight\s+|right\s+)?in\b(?!\s+(?:there|to|here|touch|contact))|"
    r"enter\s+the\s+building\b)",
    re.IGNORECASE,
)


#: "Which rooms have both a CO2 sensor and an occupancy sensor?": looked up as rooms by their
#: readings, twelve were given as examples of those that had one just then.
_ROOMS_WITH_SENSORS_RE = re.compile(
    r"\b(?:rooms?|places|spaces|zones|floors|labs?|laboratories|offices)\s+(?:on\s+\w+\s+\w+\s+)?"
    r"(?:(?:that|which|do|does)\s+)?(?:have|has|had|with)\s+"
    r"(?P<what>(?:both\s+)?(?:an?\s+|any\s+)?(?:[\w./]+\s+){1,4}sensors?\b"
    r"(?:\s+and\s+(?:an?\s+)?(?:[\w./]+\s+){1,4}sensors?\b)?)",
    re.IGNORECASE,
)

_NOT_HAVING_ONE_RE = re.compile(
    r"\b(?:without|no|not|faulty|broken|working|stuck|offline|silent|dead|failed|failing)\b", re.I
)

#: "How often is temperature recorded?": answered "every hour", from the hourly averages.
_HOW_OFTEN_READ_RE = re.compile(
    r"\bhow\s+(?:often|frequently|regularly|far\s+apart|closely\s+spaced)\s+(?:in\s+time\s+)?"
    r"(?:is|are|do|does)\s+(?:the\s+)?(?P<of>[\w.-]+(?:\s+[\w-]+){0,2}?)"
    r"(?:\s+(?:readings?|data|levels?|sensors?))?\s+(?:being\s+)?"
    r"(?:recorded|measured|logged|sampled|updated|stored|collected|read|report)\b"
    # "How far apart in time are the CO2 readings?", "the sampling rate of the noise sensors"
    r"|\bhow\s+far\s+apart\s+(?:in\s+time\s+)?are\s+(?:the\s+)?(?P<of2>[\w.-]+(?:\s+[\w-]+)?)\s+"
    r"(?:readings|samples|measurements)\b"
    r"|\b(?:sampling\s+(?:rate|interval|frequency)|time\s+resolution|logging\s+interval)\s+"
    r"(?:of|for)\s+(?:the\s+)?(?P<of3>[\w.-]+(?:\s+[\w-]+)?)",
    re.IGNORECASE,
)

#: "How often do they record?", "how often do the sensors in the Marine Lab record?"
_HOW_OFTEN_THERE_RE = re.compile(
    r"\bhow\s+(?:often|frequently)\s+(?:do|does|are|is)\s+(?:(?:the|those|these|your|our)\s+)?"
    r"(?:(?P<what>(?!the\b|sensors?\b)[\w.-]+(?:\s+(?!sensors?\b)[\w-]+)?)\s+)??(?:sensors?|meters?|they|those|these)\s+"
    r"(?:(?:in|on|at|of|for)\s+(?:the\s+)?(?P<place>[\w.-]+(?:\s+[\w.-]+){0,3}?)\s+)?(?:being\s+)?"
    r"(?:record|report|read|measure|log|store|sample|updat|sav|send|take)\w*",
    re.IGNORECASE,
)
#: "Is that going up?", after a figure of some days.
_CHANGING_RE = re.compile(
    r"^\W*(?:(?:and|so|but|ok)\W+)*(?:is|are|has|have)\s+(?:that|it|this|they|those|the\s+(?:number|figure|use))\s+"
    r"(?:been\s+)?(?:(?:going|creeping|trending|gone|crept)\s+(?:up|down)|rising|falling|growing|increasing|"
    r"decreasing|dropping|changing|changed|grown|risen|fallen|increased|decreased)\s*(?:at\s+all|much|"
    r"lately|recently|over\s+time)?\W*$",
    re.IGNORECASE,
)
_CHANGING_CONTEXT = (
    "The two lookups are the last two weeks and the two weeks before them, with the same weekdays in "
    "each. Say whether it went up, went down or stayed about the same, with both figures."
)


def _is_it_changing(
    question: str, earlier: Sequence[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """Two weeks beside the two before, when a figure of some days is asked to have changed.

    "How many people come in on a typical day?" and then "Is that going up?" was answered with no
    reading for today, a Sunday (BUG-2338).
    """
    from orchestrator.services.requested_interval import building_local_now

    if not earlier or not _CHANGING_RE.search(question or ""):
        return []
    last = earlier[-1]
    given = last.get("arguments") or {}
    quantity = str(given.get("quantity") or "")
    # After the figure of one period it is judged by the period before (``_asks_to_judge_it``).
    if last.get("tool") != "what_is_usual" or not quantity:
        return []
    what = {"place": str(given.get("place") or "the building"), "quantity": quantity}
    now = building_local_now()
    return [
        ("read_period", {**what, "start": f"{now - timedelta(days=a):%Y-%m-%d}",
                         "end": f"{now - timedelta(days=b):%Y-%m-%d}"})
        for a, b in ((14, 1), (28, 15))
    ]  # fmt: skip


#: "How accurate are the temperature sensors?", "when was the CO2 sensor in Room 7.31 calibrated?"
_OF_THE_SENSORS_RE = re.compile(
    r"\b(?P<of>[\w.-]+(?:\s+[\w-]+)?)\s+(?:sensors?|probes?|readings?|meters?|data|ones)\b",
    re.IGNORECASE,
)
_NO_QUANTITY_RE = re.compile(
    r"^(?:(?:the|your|our|these|those|this|that|its|all|any|which|what|how|many|are|is|building['\u2019]?s?|"
    r"of|do|does|were|was|trust|calibrated|accurate|reliable)\b\s*)+",
    re.IGNORECASE,
)


def _asks_of_the_sensors(question: str, full: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The lookup of how the sensors are checked, when their accuracy or calibration is asked."""
    text = full or question or ""
    found = _OF_THE_SENSORS_RE.search(text)
    if not instruments.ASKED_RE.search(text) or not (found or "calibrat" in text.lower()):
        return []
    about = _NO_QUANTITY_RE.sub("", found.group("of")).strip() if found else ""
    room = re.search(r"\b(?:room\s+)?\d+\.\d+[a-z]?\b|\bfloor\s+\d+\b", text, re.IGNORECASE)
    kept = {"about": about, "place": room.group(0) if room else ""}
    lookups = [("what_is_measured", {k: v for k, v in kept.items() if v})]
    unreliable = re.search(r"\bunreliable\b", text, re.IGNORECASE)
    if (unreliable or not any(kept.values())) and "calibrat" not in text.lower():
        # "Which readings can I not trust?" is of the dead and the stuck before the uncalibrated.
        lookups.insert(0, ("what_is_wrong_now", {"about": "sensors"}))
    return lookups


_A_PERIOD_RE = re.compile(
    r"\b(?:today|yesterday|tonight|now|last|this|since|past|during|between|january|february|march|"
    r"april|may|june|july|august|september|october|november|december|20\d\d)\b",
    re.IGNORECASE,
)


#: "Is PM2.5 affecting health?", "are the VOC levels safe?", "is the noise harming anyone here?"
_IS_IT_BAD_FOR_US_RE = re.compile(
    r"^\W*(?:is|are|could|can|does|do)\s+(?:the\s+|our\s+|this\s+|these\s+|current\s+)*"
    r"(?P<what>pm\s?2[.,]?5|pm\s?10|pm\s?1|particulates?|dust|t?vocs?|co2|co|no2|formaldehyde|carbon\s+"
    r"(?:dioxide|monoxide)|nitrogen\s+dioxide|(?:indoor\s+)?air\s+quality|(?:indoor\s+)?air|humidity|noise|"
    r"sound|temperatures?|light(?:ing)?)(?:\s+(?:levels?|readings?|values?|concentrations?|here|inside|"
    r"in\s+(?:here|(?:the|this)\s+building)))*\s+(?:(?:at\s+|a\s+|an\s+|be\s+|currently\s+|really\s+|having\s+)*)"
    r"(?:affect\w*|harm\w*|hurt\w*|impact\w*|unhealthy|healthy|dangerous|danger|hazardous|toxic|safe|"
    r"unsafe|bad\s+for|good\s+for|risk|problem|concern|damag\w*|mak(?:e|ing)\s+\w+\s+(?:ill|sick|tired))\b",
    re.IGNORECASE,
)


_OF_ONE_PLACE_RE = re.compile(
    r"\d\.\d\d|\bfloor\b|\boutside\b|\bservers?\b|\b(?:this|my|that|one|the)\s+(?:\w+\s+)?(?:rooms?|office|"
    r"work\w+|lab|area|space|desk|corner|zone)\b",
    re.IGNORECASE,
)


def _is_it_bad_for_us(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The reading, which comes with its limit, for a question of whether it does harm.

    "Is PM2.5 affecting health?" was answered yes, from a document that states the limit, and the
    level in the building was not looked at (28 December 2026).
    """
    asked = _IS_IT_BAD_FOR_US_RE.match(question or "")
    if not asked or _OF_ONE_PLACE_RE.search(question):
        return []
    what = " ".join(asked.group("what").lower().split())
    what = {"air": "air quality", "indoor air": "air quality", "sound": "noise"}.get(what, what)
    what = {"dust": "pm2.5", "particulates": "pm2.5", "particulate": "pm2.5"}.get(what, what)
    read = {"place": "the building", "quantity": what}
    return [("read_now", read), (SEARCH, {"text": question})]


#: "Is the building environment comfortable for working right now?", with no quantity named.
_IS_IT_COMFORTABLE_RE = one_sentence.compiled(
    r"^\W*(?:(?:is|are|how|does)\b|(?:can|could)\s+you\s+(?:tell|say)\b)(?=[^?.!]*\b(?:building|"
    r"environment|conditions?|floor|level|room)\b)[^?.!]*\b(?:un)?(?:comfortable|pleasant)\b",
    re.IGNORECASE,
)
_NAMES_A_CONDITION_RE = re.compile(
    r"\b(?:temperature|heat\w*|warm\w*|cool\w*|cold|hot|humid\w*|co2|air|noise|sound|quiet|loud|light\w*|"
    r"bright\w*|seat\w*|chairs?|furniture|desks?)\b",
    re.IGNORECASE,
)


#: "Is Room 7.31 comfortable?": no "in" before it.
_A_ROOM_BY_NAME_RE = re.compile(
    r"\b(?P<room>rooms?\s+[a-z]{0,6}[-. ]?\d\w*(?:\.\w+)*)", re.IGNORECASE
)


def _the_place_in(question: str) -> str:
    """The room or the floor that a question names, or the building."""
    asked = question or ""
    where = _A_ROOM_BY_NAME_RE.search(asked) or _IN_A_ROOM_RE.search(asked)
    where = where or _A_FLOOR_RE.search(asked)
    return (where.groupdict().get("room") or where.group(0)) if where else "the building"


def _on_the_clock_here() -> datetime:
    from orchestrator.services.requested_interval import building_local_now

    return building_local_now()


def _is_it_comfortable(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What comfort is made of, read together: one of them alone was given as the answer."""
    asked = question or ""
    if not _IS_IT_COMFORTABLE_RE.search(asked) or _NAMES_A_CONDITION_RE.search(asked):
        return []
    place = _the_place_in(asked)
    if place == "the building" and _OF_ONE_PLACE_RE.search(asked):
        return []  # "this room": which one is asked first
    return [
        ("read_now", {"place": place, "quantity": q})
        for q in ("temperature", "humidity", "co2", "noise")
    ]


#: "Is the temperature stable?", "which room has the most consistent CO2?"
_STEADY_RE = re.compile(
    r"\b(?:(?:un)?stable|stability|(?:un)?steady|steadiest|(?:in)?consisten\w+|constant|fluctuat\w+|"
    r"swings?|swinging)\b",
    re.IGNORECASE,
)
_WHAT_IS_STEADY = (
    ("temperature", r"temperatures?|comfort\w*|climate|heating|cooling|warm\w*"),
    ("voltage", r"voltage|power\s+supply|electric\w*\s+supply|supply\s+of\s+(?:power|electricity)"),
    ("humidity", r"humidity"),
    ("co2", r"co2|carbon\s+dioxide|air\s+quality|ventilation"),
    ("noise", r"noise|sound"),
    ("light", r"light(?:ing)?(?:\s+levels?)?"),
)
_WHICH_PLACE_RE = one_sentence.compiled(
    r"\b(?:which|what)\s+(?:\w+\s+){0,2}(?:rooms?|areas?|spaces?|offices?|labs?|zones?|workspaces?)\b|"
    r"\b(?:find|locate|choose|pick|recommend|suggest)\b[^?.!]{0,30}\b(?:room|area|space|office|lab|"
    r"work\s?space|desk|place|somewhere)",
    re.IGNORECASE,
)
_HOW_IT_WORKS_RE = re.compile(
    r"^\W*(?:how|why)\s+(?:do|does|can|could|would|will|to)\b|\b(?:can|could)\s+(?:you|we)\s+(?!find|locate)|"
    r"\bfeatures?\b|^\W*if\b",
    re.IGNORECASE,
)


def _does_it_hold_steady(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """A week of it, for a question of whether something stays the same.

    "Is the cooling maintaining consistent comfort levels?" was answered with the temperature of
    that minute (28 December 2026).
    """
    asked = question or ""
    if not _STEADY_RE.search(asked) or _HOW_IT_WORKS_RE.search(asked):
        return []
    what = next(
        (name for name, words in _WHAT_IS_STEADY if re.search(rf"\b(?:{words})\b", asked, re.I)), ""
    )
    if not what:
        return []
    from orchestrator.services import requested_interval as ri

    today = ri.building_local_now()
    of = {"quantity": what, "start": f"{today - timedelta(days=7):%Y-%m-%d}"}
    of["end"] = f"{today - timedelta(days=1):%Y-%m-%d}"
    if _WHICH_PLACE_RE.search(asked):
        return [("rank_places", {**of, "statistic": "swing", "order": "lowest first"})]
    if _OF_ONE_PLACE_RE.search(asked):
        return []
    return [
        ("read_over_time", {**of, "place": "the building"}),
        ("read_now", {"place": "the building", "quantity": what}),
    ]


def _names_a_period(question: str) -> bool:
    """Whether a question says which time it is about."""
    return bool(_A_PERIOD_RE.search(question or ""))


#: "How big is this building?", which was answered with "which building do you mean?".
_ABOUT_THE_BUILDING_RE = re.compile(
    r"\bhow\s+(?:big|large|old|tall|high)\s+(?:is|was)\s+(?:this|the|our|your)\s+"
    r"(?:whole\s+|entire\s+)?(?:building|site|place)\b"
    r"|\bhow\s+many\s+(?:floors|storeys|stories|levels)\b(?!\s+(?:\w+\s+){0,3}(?:of|have|with|are)\s+"
    r"(?:\w+\s+){0,2}(?:toilets?|sensors?|people|alarms?))"
    r"|\bhow\s+many\s+people\s+(?:(?:can|could|may|is|are|does)\s+)?(?:be\s+|the\s+)?"
    r"(?:allowed|permitted|fit|hold|building\s+hold|in|inside)?\s*(?:to\s+be\s+)?(?:in\s+|inside\s+)?"
    r"(?:the\s+|this\s+)?(?:whole\s+)?building\s+(?:hold|take|at\s+(?:once|a\s+time|one\s+time))\b"
    r"|\b(?:capacity|maximum\s+occupancy)\s+of\s+(?:the|this)\s+(?:whole\s+)?building\b"
    r"|\bwho\s+(?:owns|designed|built|runs|operates)\s+(?:this|the|our)\s+(?:building|site|place)\b"
    r"|\bwhen\s+was\s+(?:this|the|our)\s+(?:building|site|place)\s+(?:built|opened|completed|finished)\b"
    r"|\bwhat(?:'s|\u2019s|\s+is)\s+(?:this|the)\s+building\s+(?:used\s+)?for\b"
    r"|\b(?:tell|know)\s+(?:me\s+)?(?:\w+\s+)?about\s+(?:this|the)\s+building\s*[.?!]*$",
    re.IGNORECASE,
)


#: "What's the unit?", after some readings.
_WHAT_UNIT_RE = re.compile(
    r"\b(?:what(?:'s|\u2019s|\s+is|\s+are)\s+(?:the\s+|its\s+|their\s+)?units?|(?:in\s+)?(?:what|which)\s+units?)"
    r"\b(?!\s+(?:on|in|at|number|\d|serves?|feeds?|supplies))",
    re.IGNORECASE,
)

#: "Are there any gaps?", after a look at some readings, asks of the days nobody read.
_ANY_GAPS_RE = one_sentence.compiled(
    r"\b(?:any|are\s+there|is\s+there|how\s+many|what|which|has\s+it|have\s+you)\b[^.?!]{0,30}"
    r"\b(?:gaps?|missing\s+(?:data|readings?|values?|days?))\b"
    r"|\b(?:is|are)\s+(?:it|they|the\s+(?:\w+\s+){0,2}(?:data|readings?))\s+(?:all\s+)?complete\b"
    r"|\b(?:data|readings?|days?)\s+(?:is\s+|are\s+)?missing\b",
    re.IGNORECASE,
)


def _quantity_before(earlier: Sequence[Dict[str, Any]]) -> str:
    """What the last lookups measured, which "how often is it sampled?" is about, or ""."""
    for f in reversed(list(earlier)):
        said = f.get("arguments") or {}
        about = str(said.get("quantity") or said.get("about") or "").strip()
        if about:
            return about
    return ""


#: What a building pays by the meter, and the quantity its meters count.
_BY_THE_METER = {"energy": "electricity", "electricity": "electricity", "power": "electricity",
                 "gas": "gas", "water": "water"}  # fmt: skip


#: "How many gallons of water did we use last week?"
_HOW_MUCH_USED_RE = one_sentence.compiled(
    r"^\W*(?:(?:and|so|also)\s+)?how\s+(?:much|many)\s+(?:(?P<unit>(?!(?:water|gas|electricity|energy|power)\b)[a-z]+(?:\s+(?:meters?|metres?|feet|"
    r"hours?))?)\s+(?:of\s+)?)?(?P<what>water|gas|electricity|energy|power)?\s*"
    r"(?:did|do|does|have|has|was|were|is|are)\s+(?:(?:we|the\s+(?:whole\s+|entire\s+)?building)\s+)?"
    r"(?:(?P<now>(?:currently\s+|still\s+)?(?:being\s+(?:used|consumed)|using|consuming|going\s+through))|"
    r"(?:been\s+)?(?:used?|consumed?|gone?\s+through|got\s+through|get\s+through))\b"
    r"(?P<rest>(?:\s+by\s+(?:us|the\s+building))?[^.?!]*)",
    re.IGNORECASE,
)
_THE_WHOLE_OF_IT_RE = re.compile(
    r"\b(?:by|in|across|throughout)\s+(?:us|(?:the|our|this)\s+(?:whole\s+|entire\s+)?building)\b",
    re.IGNORECASE,
)
_JUST_NOW_RE = re.compile(
    r"\b(?:right\s+now|now|at\s+the\s+moment|at\s+present|currently|presently|so\s+far|today)\b",
    re.IGNORECASE,
)
_UNIT_IS_OF = (
    (re.compile(r"gallons?|lit(?:re|er)s?|cubic", re.IGNORECASE), "water"),
    (re.compile(r"[km]?wh|kilowatt|megawatt|units?", re.IGNORECASE), "electricity"),
)
_ONLY_A_PART_RE = re.compile(
    r"\b(?:room|suite|floor|level|lab\w*|kitchen|zone|by|on\s+\w+days|per|each|every|than|compared|versus|vs|"
    r"and|or|for|normally|usually)\b|\d+\.\d",
    re.IGNORECASE,
)


def _used_by_the_building(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The reading that says how much the building used of a metered supply in one period.

    "How many gallons of water did the building use last week?" was looked for in the registers
    and the documents, and the answer was that no meter is recorded. The flow meter was named to
    the model and it did not read it (BUG-2308).
    """
    from orchestrator.services import requested_interval as ri

    asked = _HOW_MUCH_USED_RE.match(question or "")
    if not asked:
        return []
    said = str(asked.group("what") or "").lower()
    unit = str(asked.group("unit") or "")
    of = _BY_THE_METER.get(said) or next((q for u, q in _UNIT_IS_OF if u.match(unit)), "")
    rest = _THE_WHOLE_OF_IT_RE.sub("", asked.group("rest"))
    if not of or _ONLY_A_PART_RE.search(rest):
        return []
    now = ri.building_local_now()
    if asked.group("now") and not re.sub(r"\W+", "", _JUST_NOW_RE.sub("", rest)):
        # "How much water is being used?" was answered with the litres of one quarter of an hour,
        # which told nobody whether it is much. Today up to now, beside a whole day.
        ends = f"{now:%Y-%m-%d}T{now:%H:%M}"
        days = [(f"{now:%Y-%m-%d}T00:00", ends)]
        days.append((f"{now - timedelta(days=1):%Y-%m-%d}",) * 2)
        what = {"place": "the building", "quantity": of}
        return [("read_period", {**what, "start": a, "end": b}) for a, b in days]
    when = why_so.period_of(rest, now)
    months = [] if when else another_period.months_asked(rest, now)
    if len(months) == 1:
        back = 12 * (now.year - int(months[0][:4])) + now.month - int(months[0][5:])
        start, end = ri.period_bounds("month", max(back, 0), None, now)
        when = {"start": start[:16], "end": end[:16]}
    if not when:
        return []
    return [("read_period", {"place": "the building", "quantity": of, **when})]


#: "How many hours did the AHU-1 fan run last week?"
_HOW_LONG_IT_RAN_RE = one_sentence.compiled(
    r"^\W*(?:(?:and|so|also)\s+)?(?:for\s+)?how\s+(?:many\s+hours|long|much\s+time|much\s+of\s+the\s+time)\s+"
    r"(?:did|has|have|had|was|were)\s+(?:the\s+|our\s+)?(?P<what>[\w][\w .\-/]{1,50}?)\s+(?:been\s+)?"
    r"(?:run(?:ning)?|(?:switched\s+|turned\s+)?on|operat\w+|active)\b(?P<rest>[^.?!]*)",
    re.IGNORECASE,
)


def _how_long_it_ran(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The on and off readings of a machine over the period a question names.

    They were looked for in the documents, and "no record of how many hours the fan ran" was
    said of a fan whose status is stored every ten minutes (BUG-2309).
    """
    from orchestrator.services.requested_interval import building_local_now

    asked = _HOW_LONG_IT_RAN_RE.match(question or "")
    when = why_so.period_of(asked.group("rest"), building_local_now()) if asked else {}
    if not when or re.match(r"(?:it|they|that|this|we|you|i)\b", asked.group("what"), re.I):
        return []
    return [("read_period", {"place": asked.group("what"), "quantity": "on or off status", **when})]


#: "Does the fan of AHU-2 run at night?", "when does the boiler come on?"
_WHEN_IT_RUNS_RE = one_sentence.compiled(
    r"^\W*(?:(?:and|so|but)\s+)?(?:(?:does|do|is|are|will|when\s+(?:does|do|is|are)|what\s+time\s+(?:does|do|is|are))"
    r"\s+(?:the\s+|our\s+)?(?P<what>[\w][\w .\-/]{1,40}?)\s+(?:still\s+|usually\s+|normally\s+)?"
    r"(?P<does>run(?:ning)?|(?:come|go|switch|turn)(?:es)?\s+(?:on|off)|switched\s+(?:on|off)|"
    r"start(?:\s+up)?|stop|shut\s+(?:down|off))\b(?P<rest>[^.?!]*))",
    re.IGNORECASE,
)
_AT_SOME_HOURS_RE = re.compile(
    r"\b(?:at\s+night|over\s?night|at\s+the\s+weekends?|(?:on|over|at)\s+(?:the\s+)?week-?(?:end|day)s?|"
    r"on\s+(?:" + "|".join(day_name) + r")s?|all\s+(?:day|night|the\s+time)|24/7|"
    r"round\s+the\s+clock|out\s+of\s+hours|when\s+(?:we're|we\s+are|it's|the\s+building\s+is)\s+"
    r"(?:closed|shut|empty)|in\s+the\s+(?:morning|evening)s?)\b",
    re.IGNORECASE,
)
_A_MACHINE_RE = re.compile(
    r"\b(?:ahus?|air\s+handl\w+|fans?|boilers?|chillers?|pumps?|heat\s+pumps?|fcus?|vavs?|"
    r"units?|plant|compressors?|cooling\s+towers?|ventilation)\b",
    re.IGNORECASE,
)


def _when_it_runs(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The hours a machine is usually on, from its own status, and what is written of it."""
    asked = _WHEN_IT_RUNS_RE.match(question or "")
    if not asked or not _A_MACHINE_RE.search(asked.group("what")):
        return []
    a_time = re.match(r"\W*(?:and\s+|so\s+|but\s+)?(?:when|what\s+time)\b", question, re.IGNORECASE)
    if not (a_time or _AT_SOME_HOURS_RE.search(asked.group("rest"))):
        return []
    what = asked.group("what").strip()
    return [
        ("what_is_usual", {"place": what, "quantity": "on or off status", "days": "every day"}),
        (SEARCH, {"text": question}),
    ]


_RUNNING_COST_RE = re.compile(
    r"^(?=.*\b(?:costs?|costing|carbon|emissions?|emit\w*|expensive)\b)"
    r"(?=.*\b(?:run(?:s|ning)?|operat(?:e|es|ing)|power(?:ing)?|electricity|energy)\b)"
    r"(?!.*\b(?:maint\w+|repair\w*|servic\w+|replac\w+|install\w*|if|would|could|should|sav\w+|"
    r"reduc\w+|cut|lower|why|compar\w+|than)\b)",
    re.IGNORECASE | re.DOTALL,
)


def _what_a_use_costs(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What the lifts, the lighting or another use took in a month, priced as the question asks."""
    of = one_use.asked_in(question) if _RUNNING_COST_RE.search(question or "") else ""
    return _spent_by_the_meter(question, of)[:1] if of else []


def _spent_by_the_meter(question: str, on: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What a metered supply cost: its cost lines, and the metered amount at the tariff.

    "What did we spend on energy last month?" was answered with "no record", and three turns
    after it went on from that. The cost lines are of another month and are called electricity;
    the meters and the tariff are there.
    """
    from orchestrator.services import requested_interval as ri

    words = [w for w in re.findall(r"[a-z]+", on.lower()) if w in _BY_THE_METER]
    if not words:
        return []
    # "What do the lifts cost us in electricity?" is not the bill of the building.
    quantity = one_use.asked_in(on) or _BY_THE_METER[words[0]]
    now = ri.building_local_now()
    named = ri.named_period(question)
    unit, back = (named[0], named[1][0]) if named else ("month", 1)
    months = [] if named else another_period.months_asked(question, now)
    if months:
        # "In August" was read as last month.
        back = 12 * (now.year - int(months[0][:4])) + now.month - int(months[0][5:])
    start, end = ri.period_bounds(unit, max(back, 0), None, now)
    return [
        ("read_period", {"place": "the building", "quantity": quantity, "start": start[:16],
                         "end": end[:16]}),
        ("query_records", {"register": "Cost line", "where": {"name": quantity}}),
    ]  # fmt: skip


#: "Are we using more electricity this month than last month?"
_THIS_AND_THE_LAST_RE = one_sentence.compiled(
    r"\bthis\s+(?P<unit>week|month|quarter|year)\b[^.?!]*\b(?:last|previous|prior)\s+(?P=unit)\b|"
    r"\b(?:last|previous|prior)\s+(?P<unit2>week|month|quarter|year)\b[^.?!]*\bthis\s+(?P=unit2)\b",
    re.IGNORECASE,
)
_OF_A_PART_RE = re.compile(
    r"\b(?:room|suite|floor|level|lab\w*|kitchen|zone|tenant)\b|\d+\.\d", re.IGNORECASE
)
_EQUAL_PARTS_CONTEXT = (
    "The period in progress is not over, so what it has used so far is not to be set against the "
    "whole of the last one. The two lookups are of equal parts: compare those two, and say up to "
    "which day each of them runs."
)


def _used_while_closed(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The meter over four whole weeks, or the period named, split by the opening hours."""
    from orchestrator.services.requested_interval import building_local_now

    if not out_of_hours.ASKED_RE.search(question or "") or _OF_A_PART_RE.search(question):
        return []
    if one_use.asked_in(question):
        return []  # what the lights take at night is not what the building does
    if question_notes.asks_what_runs_at_night(question):
        return []  # the floors of four whole weeks were given as what is used while it is empty
    words = [w for w in re.findall(r"[a-z]+", question.lower()) if w in _BY_THE_METER]
    now = building_local_now()
    when = why_so.period_of(question, now)
    if not when and _names_a_period(question):
        return []  # a time that is not understood here is not the last four weeks
    if not when or when["start"][:10] == when["end"][:10]:
        when = {
            "start": f"{now - timedelta(days=28):%Y-%m-%d}",
            "end": f"{now - timedelta(days=1):%Y-%m-%d}",
        }
    return [("read_period", {"place": "the building", "quantity": _BY_THE_METER[words[0]], **when})]


#: "If we closed at 5 instead of 7, how much electricity would that save?"
_OTHER_HOURS_RE = one_sentence.compiled(
    r"\b(?P<what>clos|shut|open|start|finish)\w*\b[^.?!]{0,40}?\b(?:at|from|until|till)\s+(?P<new>\d{1,2})(?::(?P<new_m>\d\d))?"
    r"\s*(?P<new_half>[ap]\.?m\.?)?\s*(?:instead\s+of|rather\s+than|and\s+not|not)\s+(?:at\s+)?(?P<old>\d{1,2})"
    r"(?::(?P<old_m>\d\d))?\s*(?P<old_half>[ap]\.?m\.?)?",
    re.IGNORECASE,
)
_OTHER_HOURS_CONTEXT = (
    "The first lookup is what is used on a usual working day in the hours that would be given up, "
    "the second what is used in as many hours just outside opening time, when the building is "
    "closed. What runs in a closed building would go on running, so the most that other hours could "
    "save is the first less the second, for each working day. Say 'up to about' and give both figures. "
    "It is no forecast: say that it takes the building to run in those hours as it does when closed."
)


def _other_hours(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The hours given up and as many hours beyond them, when other opening hours are weighed.

    All of the 173 kWh from five to seven were given as saved by closing at five; from seven to
    nine, closed, the building uses 77 (BUG-2341).
    """
    asked = _OTHER_HOURS_RE.search(question or "")
    words = [w for w in re.findall(r"[a-z]+", (question or "").lower()) if w in _BY_THE_METER]
    if (
        not asked
        or not words
        or not re.search(r"\b(?:sav\w+|use[ds]?|less|cost)\b", question, re.I)
    ):
        return []
    closes = asked.group("what").lower() not in ("open", "start")

    def minutes(which: str) -> int:
        hour, half = int(asked.group(which)) % 24, (asked.group(f"{which}_half") or "").lower()
        if half.startswith("p") or (not half and closes):
            hour += 12 if hour < 12 else 0
        return 60 * hour + int(asked.group(f"{which}_m") or 0)

    new, old = minutes("new"), minutes("old")
    given_up = (new, old) if closes else (old, new)
    long = given_up[1] - given_up[0]
    beyond = (old, old + long) if closes else (old - long, old)
    if not 0 < long <= 6 * 60 or beyond[0] < 0 or beyond[1] >= 24 * 60:
        return []
    what = {"place": "the building", "quantity": _BY_THE_METER[words[0]], "days": "weekdays"}
    return [
        ("what_is_usual", {**what, "from_time": f"{a // 60:02d}:{a % 60:02d}",
                           "to_time": f"{b // 60:02d}:{b % 60:02d}"})
        for a, b in (given_up, beyond)
    ]  # fmt: skip


#: "Did anybody use the building on Christmas Day?"
_ANYBODY_THERE_RE = one_sentence.compiled(
    r"\b(?:did|was|were|has|have)\s+(?:there\s+)?(?:anybody|anyone|any\s?one|any\s+people|somebody|someone|"
    r"people|nobody)\b[^?.!]{0,40}\b(?:use[ds]?|in|here|inside|there|come|came|around|visit\w*|work\w*)\b",
    re.IGNORECASE,
)
_ANYBODY_THERE_CONTEXT = (
    "Whether anybody was there is told by the people counters: read_period with the quantity "
    "'people' for that place and day. A log of arrivals or bookings is a second witness, and that "
    "there is none says nothing of whether anybody came."
)


def _so_far_against_before(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What a meter counted so far, and in as much of the last period.

    "This month's use is lower than last month's" was said on the 27th, of 41,682 kWh against the
    47,583 of all 30 days; the first 27 days of that month were 41,790 (BUG-2331).
    """
    from orchestrator.services import requested_interval as ri

    asked = _THIS_AND_THE_LAST_RE.search(question or "")
    words = [w for w in re.findall(r"[a-z]+", (question or "").lower()) if w in _BY_THE_METER]
    if not asked or not words or _OF_A_PART_RE.search(question):
        return []
    now = ri.building_local_now()
    unit = (asked.group("unit") or asked.group("unit2")).lower()
    # No zone is given, so these are the building's own dates, as the lookups take them.
    begun, before = (
        datetime.fromisoformat(ri.period_bounds(unit, n, None, now)[0]) for n in (0, 1)
    )
    end = datetime.fromisoformat(ri.period_bounds(unit, 1, None, now)[1])
    as_far = min(before + (now - begun), end)
    if now - begun < timedelta(hours=1):
        return []
    what = {"place": "the building", "quantity": _BY_THE_METER[words[0]]}
    # The whole of it was read as well, and was what the answer went by.
    spans = [(begun, now), (before, as_far)]
    return [
        ("read_period", {**what, "start": f"{a:%Y-%m-%dT%H:%M}", "end": f"{b:%Y-%m-%dT%H:%M}"})
        for a, b in spans
    ]


#: "Is water consumption higher than expected today?"
_AS_EXPECTED_RE = one_sentence.compiled(
    r"\b(?:is|are|was|were|has|have|do|does|did)\b(?=[^.?!]*\b(?:today|so\s+far|right\s+now|currently|at\s+the\s+"
    r"moment|now)\b)[^.?!]*\b(?:(?:higher|lower|more|less|greater|above|below|over|under)\b[^.?!]{0,30}\b(?:than\s+)?"
    r"(?:expected|usual|normal\w*|average|typical\w*)|as\s+expected|(?:ab|un)?normal|(?:un)?usual)\b",
    re.IGNORECASE,
)


def _is_today_as_expected(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What the building used today so far, beside the same hours of the weeks before.

    "Is water consumption higher than expected today?" was told that 166 L, one reading of the
    meter, is far below the 68,751 L of a whole day.
    """
    from orchestrator.services.requested_interval import building_local_now

    words = [w for w in re.findall(r"[a-z]+", (question or "").lower()) if w in _BY_THE_METER]
    if not words or not _AS_EXPECTED_RE.search(question) or _OF_A_PART_RE.search(question):
        return []
    if one_use.asked_in(question) or re.search(r"\bfactor\b", question, re.IGNORECASE):
        return []
    now = building_local_now()
    what: Dict[str, Any] = {"place": "the building", "quantity": _BY_THE_METER[words[0]]}
    if now.hour and re.search(r"\btoday\b|\bso\s+far\b", question, re.IGNORECASE):
        what.update(start=f"{now:%Y-%m-%d}T00:00", end=f"{now:%Y-%m-%dT%H:%M}")
    return [("compare_with_usual", what)]


def lookups_known(
    question: str, earlier: Sequence[Dict[str, Any]], full: str = ""
) -> List[Tuple[str, Dict[str, Any]]]:
    """The lookups a question is known to need, made before the model is asked anything.

    ``full`` is a follow-up said in full, for the shapes that go on from the turn before.
    """
    if abilities.orders_a_change_of_a_record(question):
        # What it is about is in the lookups of the turn before, which are repeated.
        before = [
            (str(f["tool"]), dict(f.get("arguments") or {}))
            for f in earlier
            if f.get("tool") in TOOL_NAMES
        ]
        return before[-2:] or [("what_can_be_done", {})]
    trouble = None if earlier else _TROUBLE_WITH_RE.search(question or "")
    if trouble and not _NOT_ABOUT_NOW_RE.search(question):
        # "Any problems with the air on the top floor?" was answered from the log of faults alone.
        where = _A_FLOOR_RE.search(question) or _IN_A_ROOM_RE.search(question)
        place = where.groupdict().get("room") or where.group(0) if where else "the building"
        what = " ".join(trouble.group("what").lower().split())
        read = {"place": place, "quantity": "co2" if what.startswith("air") else what}
        return [("read_now", read), ("what_is_wrong_now", {"about": what})]
    went = _how_it_went(question) or (
        [] if earlier else _of_leaks_ideals_and_control(question) or _how_often_high(question)
    )
    if went:
        return went
    shows = (
        _what_would_show_it(full or question)
        or _so_far_against_before(full or question)
        or _other_hours(full or question)
        or _used_while_closed(full or question)
        or _which_at_night(full or question, question)
        or _what_runs_at_night(full or question)
        or at_hours.which_then(full or question, question)
        or at_hours.by_daylight(full or question)
        or _is_today_as_expected(full or question)
        or way_out.lookups(full or question)
        or _which_floor_was_used(full or question)
        or _feels_so_again(question)
        or _is_it_so_here(question)
        or _is_it_bad_for_us(question)
        or _is_it_comfortable(question)
        or booked_empty.lookups(
            full or question, _the_place_in(full or question), _on_the_clock_here()
        )
        or wasted.lookups(full or question, _the_place_in(full or question))
        or spikes.lookups(full or question, _the_place_in(full or question), _on_the_clock_here())
        or by_hour.lookups(full or question, _the_place_in(full or question), _on_the_clock_here())
        or open_days.lookups(
            full or question, _the_place_in(full or question), _on_the_clock_here()
        )
        or ([] if _names_a_period(question) else _does_it_hold_steady(question))
    )
    if shows:
        return shows
    if _COMPLIANT_AS_A_WHOLE_RE.search(question or ""):
        return [("what_is_due", {"days_ahead": 1}), ("what_is_wrong_now", {})]
    if _wants_an_overview(question):
        readings = [] if _ASKS_WHAT_IS_WRONG_RE.search(question) else list(_THE_BUILDING_NOW)
        what_it_is = [("about_this_building", {})] if _WHAT_IT_IS_RE.search(question) else []
        # "Is the building healthy?" is also whether its checks of fire and water are done.
        well = [("what_is_due", {"days_ahead": 1})] if _IS_IT_WELL_RE.search(question) else []
        # Last, because a turn's last lookups are what "and which of them first?" goes on from.
        return [*what_it_is, *readings, *well, ("what_is_wrong_now", {})]
    get = None if earlier else _GET_ONE_HERE_RE.search(question or "")
    if get and not re.search(r"\d", get.group("what")):
        return [
            ("find_facility_or_topic", {"text": f"{get.group('do')} {get.group('what')}"}),
            (SEARCH, {"text": question}),
            ("find_facility_or_topic", {"text": "helpdesk, reception, whom to contact"}),
        ]
    if _WHO_LOOKS_AFTER_IT_RE.search(question or ""):
        # The owner of the contract records was given as the manager of the building (BUG-2440).
        return [
            ("find_facility_or_topic", {"text": "helpdesk, reception, whom to contact"}),
            ("about_this_building", {}),
            (SEARCH, {"text": question}),
        ]
    if _SOMEWHERE_TO_EAT_RE.search(question or ""):
        return [
            (
                "find_facility_or_topic",
                {"text": "cafe, food, eating, kitchen, break area, vending"},
            ),
            (SEARCH, {"text": full or question}),
        ]
    # "Is the weekend lower than a working day?" was read as whether something is working.
    of_two_periods = (
        _rooms_past_the_range(question)
        or _this_week_beside_the_usual(question, earlier)
        or _which_floor_drove_it(question, earlier)
        or _with_less_use(question, earlier)
    )
    if of_two_periods:
        return of_two_periods
    side_by_side = _weekends_beside_working_days(question, earlier) or _floors_with_no_quantity(
        question
    )
    if side_by_side:
        return side_by_side
    in_time = _is_it_in_time(question, full)
    if in_time:
        return in_time
    meant = _what_it_is_meant_to_be(question, earlier)
    if meant:
        return meant
    first = _WHAT_FIRST_RE.search(question or "") and not _NEW_HERE_RE.search(question)
    if first and not (earlier and _SOME_BEFORE_RE.search(question)):
        return [
            ("what_is_due", {"days_ahead": 7}),
            ("what_is_wrong_now", {}),
            *_used_most_today(question),
        ]
    if _GETTING_WORSE_RE.match(question or ""):
        return _what_is_getting_worse()
    longest = _the_longest_open(question, full, earlier)
    if longest:
        return longest
    on_it = _ON_THE_REGISTER_RE.search(question or "")
    if on_it and not _NOT_A_REGISTER_RE.search(on_it.group("of")):
        for_one = _A_REGISTER_FOR_RE.search(question or "")
        if for_one:
            register, what = (for_one.group(g).strip().lower() for g in ("register", "what"))
            return [("query_records", {"register": register, "text": what})]
        return [("query_records", {"register": " ".join(on_it.group("of").split())})]
    if _ROOMS_TO_LEAVE_RE.search(question or ""):
        return _rooms_to_leave(question)
    if question_notes.somebody_is_unwell(question):
        return [("find_facility_or_topic", {"text": "first aid and medical emergency"})]
    if question_notes.asks_what_wears_out(question):
        years = re.search(r"\b(\d{1,2}|two|three|five|ten)\s+years?\b", question, re.IGNORECASE)
        said = years.group(1).lower() if years else "2"
        ahead = {"two": 2, "three": 3, "five": 5, "ten": 10}.get(said) or int(said)
        return [("what_is_due", {"days_ahead": round(365.25 * min(ahead, 10))})]
    if _WHAT_IS_DUE_RE.search(question or "") and not _asks_of_the_sensors(question, full):
        work = _DUE_FOR_RE.search(question)
        said = next((g for g in work.groups() if g), "").lower() if work else ""
        of_what = _overdue_of_what(question)
        if not of_what and _ONES_BEFORE_RE.search(question):
            before = next(
                (f for f in reversed(list(earlier)) if f.get("tool") == "what_is_due"), {}
            )
            of_what = _overdue_of_what(full) or str(
                (before.get("arguments") or {}).get("about") or ""
            )
        said = f"{of_what} {said}".strip()
        from orchestrator.services.requested_interval import building_local_now

        days = days_ahead.asked(question, building_local_now().date())
        if days is None:
            days = 31 if _A_MONTH_RE.search(question) else 7
        ahead = {"days_ahead": days}
        return [("what_is_due", {**ahead, "about": said} if said else ahead)]
    if _ABOUT_THE_BUILDING_RE.search(question or ""):
        return [("about_this_building", {})]
    with_sensors = _ROOMS_WITH_SENSORS_RE.search(question or "")
    if with_sensors and not _NOT_HAVING_ONE_RE.search(question):
        where = _A_FLOOR_RE.search(question)
        what = {"text": with_sensors.group("what").strip()}
        return [("find_places", {**what, "floor": where.group(0)} if where else what)]
    of_the_sensors = _asks_of_the_sensors(question, full)
    if of_the_sensors:
        return of_the_sensors
    changing = _is_it_changing(question, earlier)
    if changing:
        return changing
    there = _HOW_OFTEN_THERE_RE.search(full or question or "")
    if there:
        said = {
            "about": there.group("what")
            or (not there.group("place") and _quantity_before(earlier)),
            "place": there.group("place"),
        }
        return [("what_is_measured", {k: str(v).strip() for k, v in said.items() if v})]
    often = _HOW_OFTEN_READ_RE.search(question or "")
    if often:
        about = (often.group("of") or often.group("of2") or often.group("of3") or "").strip()
        if re.fullmatch(r"(?:it|that|this|they|those|these|them)", about, re.IGNORECASE):
            about = _quantity_before(earlier)
        return [("what_is_measured", {"about": about} if about else {})]
    if _WHAT_UNIT_RE.search(question or "") and _quantity_before(earlier):
        # Five lookups and 44 s, two of them searches of the documents for "temperature unit".
        return [("what_is_measured", {"about": _quantity_before(earlier)})]
    if _ANY_GAPS_RE.search(question or "") and _quantity_before(earlier):
        from orchestrator.services.requested_interval import building_local_now

        now = building_local_now()
        places = [str((f.get("arguments") or {}).get("place") or "") for f in earlier]
        return [
            (
                "read_over_time",
                {
                    "place": next((p for p in reversed(places) if p), "the building"),
                    "quantity": _quantity_before(earlier),
                    "start": f"{now - timedelta(days=90):%Y-%m-%d}",
                    "end": f"{now:%Y-%m-%d}",
                    "every": "day",
                },
            )
        ]
    data = _WHAT_DATA_RE.search(question or "")
    if data and not re.search(r"\b\d+\.\d+\b", question):
        about = str(data.group("a") or data.group("b") or data.group("c") or "").strip()
        about = _AS_OF_NOW_RE.sub("", about)
        if _THAT_PLACE_RE.match(about):
            # "For that room right now" was looked up as a quantity called "that room right".
            places = [str((f.get("arguments") or {}).get("place") or "") for f in earlier]
            place = next((p for p in reversed(places) if p), "")
            return [("what_is_measured", {"place": place})] if place else []
        return [("what_is_measured", {"about": about} if about else {})]
    used = (
        _used_by_the_building(question)
        or _how_long_it_ran(question)
        or _when_it_runs(full or question)
    )
    if used:
        return used
    running_cost = _what_a_use_costs(question)
    if running_cost:
        return running_cost
    supply = tariffs.lookups(full or question, _on_the_clock_here())
    if supply:
        return supply
    spent = _WHAT_WAS_SPENT_RE.search(question or "")
    if spent and not re.search(r"\b(?:time|long|hours?|minutes?)\b", question, re.IGNORECASE):
        on = str(spent.group("on") or "").strip()
        metered = _spent_by_the_meter(question, on)
        if metered:
            return metered
        return [
            ("query_records", {"register": "Cost line", **({"where": {"name": on}} if on else {})})
        ]
    if question_notes.asks_what_comes_back(question) and not earlier:
        return [("query_tables", {"sql": question_notes.WHAT_COMES_BACK})]
    if question_notes.asks_floors_for_their_size(question) and not _names_a_period(question):
        from orchestrator.services.requested_interval import building_local_now

        now = building_local_now()
        return [
            (
                "rank_places",
                {
                    "quantity": "electricity",
                    "of": "floors",
                    "start": f"{now - timedelta(days=28):%Y-%m-%d}",
                    "end": f"{now - timedelta(days=1):%Y-%m-%d}",
                },
            )
        ]
    settled = (
        running.lookups(full or question)
        or quiet_places.lookups(full or question)
        or savings.lookups(full or question)
    )
    if settled:
        return settled
    if _IS_THE_AIR_MOVING_RE.search(question or "") and not re.search(r"\d\.\d", question):
        where = _A_FLOOR_RE.search(question)
        place = where.group(0) if where else "the building"
        return [
            ("read_now", {"place": place, "quantity": "fan state"}),
            (SEARCH, {"text": question}),
        ]
    from orchestrator.services.requested_interval import building_local_now

    now = building_local_now()
    if not _names_a_period(question):
        of_the_whole = one_use.lookups(question or "", now)
        if of_the_whole:
            return of_the_whole
    shaped = arrivals_air_alerts.lookups(question, now)
    if shaped:
        return shaped
    if _COME_IN_A_DAY_RE.search(question or "") and not _names_a_period(question):
        weeks = {"start": f"{now - timedelta(days=28):%Y-%m-%d}", "end": f"{now:%Y-%m-%d}"}
        return [("query_events", {"kind": "arrivals", **weeks})]
    if _OVER_CAPACITY_RE.search(question or "") and _SEVERAL_ROOMS_RE.search(question):
        if not re.search(r"\b\d+\.\d+\b", question) and not _NOT_ABOUT_NOW_RE.search(question):
            where = _A_FLOOR_RE.search(question)
            most = {"quantity": "people", "order": "highest first"}
            return [("rank_places", {**most, "floor": where.group(0)} if where else most)]
    use = _USE_OVER_TIME_RE.search(question or "")
    if use and not _ONE_DAY_RE.search(question) and not re.search(r"\b\d+\.\d+\b", question):
        from orchestrator.services.requested_interval import building_local_now

        now, where = building_local_now(), _A_FLOOR_RE.search(question)
        few = bool(use.group("few") or use.group("few2"))
        four_weeks = {
            "start": f"{now - timedelta(days=28):%Y-%m-%d}",
            "end": f"{now - timedelta(days=1):%Y-%m-%d}",
        }
        order = {"order": "lowest first" if few else "highest first", "statistic": "average"}
        asked = {"quantity": "people", **order, **four_weeks, "top": 10}
        return [("rank_places", {**asked, "floor": where.group(0)} if where else asked)]
    bins = _FULL_BINS_RE.search(question or "")
    if bins and not _NOT_ABOUT_NOW_RE.search(question):
        # Read from the sensors one time (53 %) and from what a register had said in September the
        # next (92 %).
        few = bool(re.search(r"\bempti", bins.group(0), re.IGNORECASE))
        ranked = {"quantity": "waste fill", "order": "lowest first" if few else "highest first"}
        return [("rank_places", ranked)]
    if _RUNNING_LOW_RE.search(question or ""):
        return [("query_records", {"register": "Stock item"})]
    if _COSTS_MOST_RE.search(question or "") and not _names_a_period(question):
        return [("query_records", {"register": "Cost line"})]
    since = _since_when(question, earlier)
    if since:
        return since
    if _ANOTHER_FLOOR_RE.search(question or "") and _quantity_before(earlier):
        from orchestrator.services.requested_interval import building_local_now

        last = next(
            (f for f in reversed(list(earlier)) if (f.get("arguments") or {}).get("quantity")), {}
        )
        given = last.get("arguments") or {}
        # "Yesterday's average for each floor" says its own day, and wants them all (BUG-2399).
        own = why_so.period_of(question, building_local_now())
        then = own or {k: v for k, v in given.items() if k in ("start", "end") and v}
        each = bool(re.search(r"\b(?:each|every|all\s+the)\b", question, re.IGNORECASE))
        asked = {"of": "floors", "order": "highest first" if each else "lowest first", **then}
        if own:
            asked["statistic"] = "average"
        return [("rank_places", {"quantity": q, **asked}) for q in _quantities_before(earlier)]
    if _STEP_FREE_RE.search(question or "") and not question_notes.asks_the_way(question):
        return [
            ("find_facility_or_topic", {"text": "step-free access"}),
            ("find_facility_or_topic", {"text": question}),
            ("what_is_wrong_now", {"about": "lift, step-free entrance"}),
        ]
    if question_notes.asks_the_way(question):
        ends = _the_two_ends(question) or _the_two_ends(full)
        return [
            # The prayer room was said to be reached "by the main lift core", with that lift out
            # of service since August (BUG-2151).
            ("what_is_wrong_now", {"about": "lift"}),
            (
                "query_records",
                {"register": "Circulation time", **({"where": ends} if ends else {})},
            ),
        ]
    if room_needs.lookup(question):
        return [("find_rooms", room_needs.lookup(question))]
    if question_notes.asks_for_lit_and_empty(full or question):
        where = _A_FLOOR_RE.search(full or question)
        both = [
            {"quantity": "people", "below": 1},
            {"quantity": "illuminance", "above": question_notes.LIT_LUX},
        ]
        return [("find_rooms", {"readings": both, **({"floor": where.group(0)} if where else {})})]
    stands_open = question_notes.open_and_empty(full or question)
    if stands_open:
        where = _A_FLOOR_RE.search(full or question)
        both = [{"quantity": "people", "below": 1}, {"quantity": stands_open, "above": 0}]
        return [("find_rooms", {"readings": both, **({"floor": where.group(0)} if where else {})})]
    if question_notes.asks_if_lights_stay_on(full or question):
        where = _A_FLOOR_RE.search(full or question)
        night = {"quantity": "illuminance", "of": "rooms", "from_time": "22:00", "to_time": "05:00"}
        return [("what_is_usual", {**night, "place": where.group(0)} if where else night)]
    # "And floor 4?" asks the same of another floor, and its words alone do not say what.
    faults = question if not earlier else full if _A_FLOOR_RE.search(question or "") else ""
    if _OPEN_FAULTS_RE.search(faults or ""):
        where = _A_FLOOR_RE.search(full or question)
        return [("what_is_wrong_now", {"about": where.group(0)} if where else {})]
    wrong_with = issues.lookups(full or question)
    if wrong_with:
        return wrong_with
    working = None if earlier else _ARE_THEY_WORKING_RE.search(question or "")
    if working and not _NOT_ABOUT_NOW_RE.search(question):
        where = _A_FLOOR_RE.search(question)
        room = None if where else _IN_A_ROOM_RE.search(question)
        if room and working.group("of"):
            # "Is the motion sensor in Room 2.3 working?": its newest reading and the time of it.
            one = {"place": room.group("room"), "quantity": working.group("of")}
            return [("read_now", one)]
        about = f"{working.group('of') or ''} sensors {where.group(0) if where else ''}"
        return [("what_is_wrong_now", {"about": " ".join(about.split())})]
    if _WORKS_OR_NOT_RE.search(question or "") and not _NOT_ABOUT_NOW_RE.search(question):
        return [("what_is_wrong_now", {})]
    if _whom_for_an_alert(question, full):
        return [("what_can_be_done", {})]
    if _WHO_TO_CONTACT_RE.search(question or "") and not earlier:
        return [
            ("find_facility_or_topic", {"text": question}),
            ("find_facility_or_topic", {"text": "report a fault"}),
            (SEARCH, {"text": question}),
        ]
    if not earlier and not re.search(r"\b\d+\.\d+\b|\bfloor\s+\d", question or "", re.I):
        if _BAD_SENSORS_RE.search(question or ""):
            return [("what_is_wrong_now", {"about": "sensors"})]
        if _OUT_OF_USE_RE.search(question or "") and not _NOT_ABOUT_NOW_RE.search(question):
            return [("what_is_wrong_now", {})]
    if _IS_IT_OPEN_RE.search(question or ""):
        return [
            ("query_records", {"register": "Closure period"}),
            ("find_facility_or_topic", {"text": "opening hours"}),
        ]
    may_i = _MAY_I_RE.match(question or "")
    if may_i:
        things = may_i.group("what").lower() + "s"
        return [
            ("search_documents", {"query": f"are people allowed to open {things}"}),
            ("query_records", {"register": "Department", "where": {"looks_after": things}}),
        ]
    checked = _THE_LAST_CHECK_RE.match(question or "")
    if checked and not _POINTS_BACK_RE.search(checked.group("what")):
        return [("find_record", {"name": checked.group("what").strip()})]
    kept = _IS_IT_CHECKED_RE.match(question or "")
    if kept and not re.search(r"\d", kept.group("what")) and not _POINTS_BACK_RE.search(question):
        what = kept.group("what").strip()
        return [
            ("what_is_due", {"about": what, "days_ahead": 366}),
            ("find_record", {"name": what}),
        ]
    if (
        why_so.asks_if_worse(question)
        and _quantity_before(earlier)
        and not re.search(_SINCE_THEN, question, re.I)
    ):
        last = next(
            (f for f in reversed(list(earlier)) if (f.get("arguments") or {}).get("place")), None
        )
        if last:
            from orchestrator.services.requested_interval import building_local_now

            now = building_local_now()
            return [
                (
                    "read_period",
                    {
                        "place": last["arguments"]["place"],
                        "quantity": _quantity_before(earlier),
                        "start": f"{now - timedelta(days=90):%Y-%m-%d}",
                        "end": f"{now:%Y-%m-%d %H:%M}",
                    },
                )
            ]
    inside = next(
        filter(
            None,
            (
                r.search(q or "")
                for r in (_WHAT_IS_IN_IT_RE, _MACHINES_IN_RE)
                for q in (question, full)
            ),
        ),
        None,
    )
    if inside and inside.group("room"):
        return [("find_places", {"text": inside.group("room")})]
    of_the_hours = _the_same_on_other_days(question, earlier)
    if of_the_hours:
        return of_the_hours
    of_the_day = _at_which_hour(full or question) or _was_it_used(full or question)
    if of_the_day:
        return of_the_day
    because_of = why_so.lookups(question)
    if because_of:
        return because_of
    if _asks_why(question, earlier):
        # The reading, then what else differed then: the reason is not what the model thinks of.
        two = reasons.of_the_last_two(earlier)
        if two:
            return [two]
        because = reasons.of_the_last_lookup(earlier[-1])
        if because:
            return [(str(earlier[-1]["tool"]), dict(earlier[-1].get("arguments") or {})), because]
    if _asks_to_judge_it(question, earlier) and earlier[-1].get("tool") in TOOL_NAMES:
        return _to_judge_it_by(earlier[-1], full)
    beside = _the_comparison(question, earlier)
    if beside:
        return beside
    if (
        _asks_why(question, earlier)
        or _HOW_SURE_RE.match(question or "")
        or (question_notes.asks_how_current(question) and earlier)
        or _asks_how_long(question, earlier)
        or _picks_from_its_answer(question, earlier)
        or _says_it_again(question, earlier)
    ):
        return [
            (str(f["tool"]), dict(f.get("arguments") or {}))
            for f in earlier
            if f.get("tool") in TOOL_NAMES
        ]
    if abilities.asks_how_to_report(question):
        return [("what_can_be_done", {}), (SEARCH, {"text": "who to contact about the building"})]
    if abilities.asked(question):
        # "How do you adjust the lights for a talk?" is asked of the building as much as of the
        # assistant, and what the building does by itself is in its records.
        return [("what_can_be_done", {}), (SEARCH, {"text": full or question})]
    return []


#: "Can I open the window in room 2.20?" asks whether one may, and orders nothing. It was told
#: "you don't have permission to control building systems" (BUG-1913). What a person does by
#: hand only: "can I turn the heating up?" may well be an order.
_MAY_I_RE = re.compile(
    r"^\W*(?:can|could|may|am)\s+(?:i|we)\s+(?:allowed\s+to\s+)?(?P<do>open|close|shut|prop)\b.*?"
    r"\b(?P<what>window|door|blind|curtain)s?\b",
    re.IGNORECASE,
)

#: For the lookups after an order that was refused: the refusal itself is already written.
_NOT_DONE_CONTEXT = (
    "The person asks for something in the building to be switched or changed. It was refused, and "
    "the reply opens by saying so: do not say it again. Give what helps them now, from the "
    "lookups and in at most three sentences: what the building does about this by itself, what "
    "they may do there with their own hands, and whom to tell. Never say that anything was "
    "switched, set, passed on or arranged, or that it will be."
)
_SAYS_IT_IS_DONE_RE = re.compile(
    r"\bI(?:\s+have|['\u2019]ve|\s+will|['\u2019]ll)\s+(?:now\s+|just\s+|also\s+)?(?:turn|switch|set|lower|"
    r"rais|reduc|increas|dim|adjust|chang|open|clos|log|report|pass|notif|ask|arrang|request|sen[dt])\w*",
    re.IGNORECASE,
)


def _beside(
    question: str, bus: Dict[str, Any], messages: Sequence[Any], persona: str
) -> Awaitable[Dict[str, Any]]:
    """The lookups on a change that is refused. Their own copy of the bus."""
    return _attempt(
        question, dict(bus), messages, "beside a refused change", persona=persona, refused=True
    )


#: A change to a room's air, heat or light, ordered. It only decides what is looked up while the
#: message is classified: "can you make my room cooler?" had 20 seconds of lookups thrown away.
_ORDERS_A_CHANGE_RE = re.compile(
    r"(?:^\W*(?:(?:ok(?:ay)?|sure|please|yes|now|and|then|also|so)\W+)*|"
    r"\b(?:can|could|would|will)\s+(?:you|somebody|someone)\s+(?:please\s+|also\s+|just\s+|maybe\s+)*)"
    r"(?:(?:raise|lower|increase|decrease|reduce|turn|switch|set|adjust|change|warm|cool|heat|dim|"
    r"brighten)\b(?:\s+[\w'\u2019.-]+){0,4}?\s+(?:temperature|thermostat|heating|heat|heater|radiators?|"
    r"cooling|air\s?con\w*|ac|ventilation|fans?|lights?|lighting|blinds?|room|office|lab)\b"
    r"(?!\s+(?:costs?|bills?|loss\w*|use|usage|demand|energy|loads?|consumption|pollution))|"
    r"make\s+(?:it|(?:my|the|this|our)(?:\s+[\w'\u2019.-]+){1,3}?)\s+(?:\w+\s+)?(?:cooler|warmer|colder|"
    r"hotter|brighter|darker)\b)",
    re.IGNORECASE,
)


def _sure_to_be_refused(question: str, bus: Dict[str, Any]) -> bool:
    """Whether this orders a change that the person has no right to make."""
    from orchestrator.middleware.rbac import ROLE_PERMISSIONS
    from orchestrator.services.semantic_router import SemanticRouter

    held = ROLE_PERMISSIONS.get(str(bus.get("user_role") or "readonly"), ())
    return "control:write" not in held and bool(
        SemanticRouter.is_control_command(question or "")
        or _ORDERS_A_CHANGE_RE.search(question or "")
    )


async def beside_a_refusal(
    question: str,
    bus: Dict[str, Any],
    messages: Sequence[Any],
    persona: str = "",
    conversation_id: str = "",
) -> str:
    """What the records say about a change that was just refused, to follow the refusal, or "".

    "Can you turn off the lights in rooms that are not being used?" was told that an occupant has
    no permission. The building switches them off by itself after fifteen minutes.
    """
    begun = _BESIDE.pop(str(conversation_id or "_"), None)
    if not enabled():
        return ""
    try:
        attempt = await (begun or _beside(question, bus, messages, persona))
    except Exception as exc:  # the refusal stands by itself
        logger.warning(f"[first_attempt] nothing beside the refusal: {type(exc).__name__}: {exc}")
        return ""
    text = str(attempt.get("text") or "").strip()
    kind = str((attempt.get("kind") or {}).get("kind") or "")
    if not attempt.get("accepted") or kind not in ("answered", "answered_in_part"):
        return ""
    if _SAYS_IT_IS_DONE_RE.search(text):
        logger.info("[first_attempt] what followed the refusal said it was done: left out")
        return ""
    if attempt.get("focus"):
        bus[FOCUS_KEY] = attempt["focus"]
    return text


_MAY_I_CONTEXT = (
    "The question asks whether the person may do this with their own hands; it is not an order to "
    "the building. If a document says so for exactly this thing, give its rule. If none does, say "
    "that the building's documents do not say, and name who looks after it from the directory. "
    "A document about something else is not an answer."
)


#: "this opening", "these permits": one thing that is pointed at. The building, a stretch of time
#: and the conversation itself need no name, and "this is", "this week's" point at nothing.
_POINTS_AT_RE = re.compile(
    # "this planning group" is who is asking.
    r"\b(?:this|these)\s+(?!(?:[\w-]+\s+){0,2}(?:group|team|crew|department|audience)s?\b)"
    r"(?!(?:is|was|are|were|be|has|have|can|will|would|could|should|may|might|"
    r"must|does|do|did|needs?|means?|requires?|happens?|building|site|campus|school|place|system|"
    r"assistant|tool|app|chat|conversation|question|answer|kind|sort|type|way|case|time|moment|"
    r"hour|morning|afternoon|evening|night|day|week|weekend|month|quarter|term|semester|season|"
    r"winter|spring|summer|autumn|year|period|shift|purpose|role|scope|data|size|"
    # Of the building itself: "how does this efficiency compare?" was asked which efficiency.
    r"efficiency|performance|technology|energy|consumption|usage|environment|"
    r"normal|ok|okay|right|correct|true|possible|enough|still|really|because|due|"
    r"and|or|to|in|on|at|for|of|as|by|after|before|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b)[a-z][\w-]*",
    re.IGNORECASE,
)
#: "AHU-3", "WO-0412", "5.01": the thing pointed at is named after all.
_AN_ID_RE = re.compile(r"\b[A-Za-z]{1,6}[- _]?\d+(?:[.-]\d+)*\b|\b\d+\.\d+\b")
_POINTS_CONTEXT = (
    'The question says "{said}" and nobody has said which one that is. Do not choose one yourself. '
    "If the answer is the same whichever it is, look it up and give it. If it is not, ask which "
    "one is meant, in one short sentence that asks for its name, its number or its room."
)


def _points_at(question: str, messages: Sequence[Any], earlier: Sequence[Any]) -> str:
    """The words that point at a thing nobody has named yet, or "". An earlier turn may name it."""
    if earlier or history(messages) or _AN_ID_RE.search(question or ""):
        return ""
    found = _POINTS_AT_RE.search(question or "")
    return found.group(0) if found else ""


def _nobody_says(question: str, attempt: Dict[str, Any]) -> Dict[str, Any]:
    """The answer to "may I open it?" when the documents and records were read and say nothing.

    Handed to the lane, the person was told that they have no permission to control building
    systems, which is about something else (BUG-1924).
    """
    asked = _MAY_I_RE.match(question or "")
    if not asked or attempt.get("accepted") or attempt.get("outcome") != agent_loop.ANSWERED:
        return attempt
    why = "the documents and records were searched and none says whether it may be done"
    verb, thing = asked.group("do").lower(), asked.group("what").lower()
    return {
        **attempt,
        "accepted": True,
        "reason": why,
        "kind": {"kind": "not_in_model", "established": True, "why": why},
        "text": f"None of the building's documents or records that I can search says whether you "
        f"may {verb} that {thing}. Please ask the people who run the building before you do; I "
        f"cannot {verb} it for you.",
    }


#: Lanes a few words of reply are read as. The report, control and privacy lanes are not here.
_READ_FROM_A_REPLY = frozenset(
    {"compliance", "general", "clarification", "deliberate", "recommend", "floor_plan", "trend",
     "diagnosis"}
)  # fmt: skip


def _nothing_answers_there(lane: str) -> bool:
    """Whether a lane has no node of its own, as an intent a building adds to the list may not.

    "One with a screen if possible", after a room was offered, was read as the building's own
    booking intent, and got "I couldn't answer that": no code stands behind that name.
    """
    from orchestrator.intents.registry import get_intent_registry

    known = get_intent_registry().get(lane)
    return bool(known and known.pipeline_group == "standalone" and not known.node_method)


#: Lanes a question about the whole building's state is read as, besides those the loop has.
_READ_FROM_AN_OVERVIEW = frozenset(
    {"maintenance", "complaint", "safety_report", "general", "report", "recommend", "deliberate",
     "diagnosis", "asset_state", "compliance"}
)  # fmt: skip

_PERIOD_SAID = {0: "this {unit}", 1: "last {unit}", 2: "the {unit} before last"}


def _dates_named(question: str) -> str:
    """The dates of the weekdays and months a question names, on the building's own calendar."""
    from orchestrator.services.requested_interval import building_local_now

    return question_notes.dates_named(question, building_local_now())


def periods_in_words(question: str, now: Any = None) -> str:
    """The calendar period a question names, as dates, or "".

    "Last week" was read by the model as the seven days to yesterday, and by every lane as Monday
    to Sunday: one question had two answers. The lanes' own arithmetic settles it.
    """
    from orchestrator.services import requested_interval as ri

    named = ri.named_period(question or "")
    if not named:
        return ""
    unit, offsets = named
    now = now or ri.building_local_now()
    said = []
    for back in offsets:
        start, end = ri.period_bounds(unit, back, None, now)
        so_far = ", of which only the part up to now has readings" if back == 0 else ""
        name = _PERIOD_SAID.get(back, "{unit}").format(unit=unit)
        said.append(f"'{name}' is {start[:16]} to {end[:16]}{so_far}")
    return f"In this building's calendar {'; '.join(said)}. Use these dates."


#: "And the day before?", "the week before that", "the previous month". Not "the day before
#: yesterday" and not "the week before last", which name a period by themselves.
_SHIFTED_RE = re.compile(
    r"\bthe\s+(?:(?P<a>day|week|month|year)\s+(?P<way>before|after)(?!\s+(?:yesterday|last|tomorrow))|"
    r"(?P<prior>previous|preceding|prior|next|following)\s+(?P<b>day|week|month|year))\b",
    re.IGNORECASE,
)


def shifted_period(question: str, earlier: Sequence[Dict[str, Any]]) -> str:
    """The period "the day before" means after a lookup of one period, as dates, or "".

    After "which rooms went above 1000 ppm yesterday?", "and the day before?" was answered for
    yesterday again: the model took the day before today.
    """
    said = _SHIFTED_RE.search(question or "")
    windows = {
        (str(a.get("start") or "")[:16], str(a.get("end") or "")[:16])
        for a in (f.get("arguments") or {} for f in earlier if isinstance(f, dict))
        if a.get("start") and a.get("end")
    }
    if not said or len(windows) != 1:
        return ""
    try:
        start, end = (datetime.fromisoformat(x.replace(" ", "T")) for x in windows.pop())
    except ValueError:
        return ""
    unit = (said["a"] or said["b"]).lower()
    on = (said["way"] or said["prior"]).lower() in ("after", "next", "following")
    step = 1 if on else -1
    if unit in ("day", "week"):
        by = timedelta(days=step * (7 if unit == "week" else 1))
        first, last = start + by, end + by
    else:
        months = step * (12 if unit == "year" else 1)
        first, last = _months_on(start, months), _months_on(end, months)
    return (
        f"'{said.group(0)}' here is {first:%Y-%m-%d %H:%M} to {last:%Y-%m-%d %H:%M}, counted from "
        "the period of the question before this one. Look that period up."
    )


#: A follow-up in the present tense, or with a time of its own, is not about the period before it.
_ITS_OWN_TIME_RE = re.compile(
    r"\b(?:is|are|has|have|does|do|can|will|now|current\w*|moment|today|tomorrow|usual\w*|"
    r"normal\w*|typical\w*|ever|always|latest|last|next)\b|\b(?:it|that|what|how)['\u2019]s\b",
    re.IGNORECASE,
)


def the_same_period(question: str, full: str, earlier: Sequence[Dict[str, Any]]) -> str:
    """That a short follow-up is about the period of the question before it, or "".

    "And the light level there?", after an average of an hour in September, was said in full as
    "What was the light level in Room 12?" and answered with the light of that night.
    """
    if not full or _names_a_period(question) or _names_a_period(full):
        return ""
    if _ITS_OWN_TIME_RE.search(question or "") or _SHIFTED_RE.search(question or ""):
        return ""
    windows = {
        (str(a.get("start") or "")[:16], str(a.get("end") or "")[:16])
        for a in (f.get("arguments") or {} for f in earlier if isinstance(f, dict))
        if a.get("start") and a.get("end")
    }
    if len(windows) != 1:
        return ""
    start, end = windows.pop()
    return (
        f"The question before this one was about {start} to {end}, and this message names no other "
        "time: it is about that same period."
    )


def _months_on(at: datetime, months: int) -> datetime:
    """The same day so many months on; the last day of a month stays the last day."""
    whole = at.month - 1 + months
    year, month = at.year + whole // 12, whole % 12 + 1
    length = monthrange(year, month)[1]
    is_last = at.day == monthrange(at.year, at.month)[1]
    return at.replace(year=year, month=month, day=length if is_last else min(at.day, length))


def one_place_before(bus: Optional[Dict[str, Any]]) -> str:
    """The one room or thing the loop's last lookups were about, or "".

    "Which needs attention first?" was answered "Room 2.02, at 893 ppm; Room 4.69 is at 885", and
    "who looks after it?" was then asked back "which one do you mean?" for the two names in that
    text. What was looked up last says which: the loop is given it with the question.
    """
    said = {
        str((f.get("arguments") or {}).get("place") or (f.get("arguments") or {}).get("name") or "")
        for f in (bus or {}).get(EARLIER_KEY) or []
        if isinstance(f, dict)
    }
    named = {" ".join(s.lower().split()) for s in said if re.search(r"\d", s)}
    return next(iter(named)) if enabled() and len(named) == 1 else ""


#: "How warm is it there?" is of one room, and which one has to be asked.
_OF_A_ROOM_RE = re.compile(r"\b(?:there|that\s+(?:room|place|space|office|lab)|in\s+it)\b", re.I)


def may_tell_what_it_is(bus: Optional[Dict[str, Any]], question: str) -> bool:
    """Whether "it" may be left to the loop, after an answer of its own that named several rooms.

    "Who is responsible for it?", after the frost alarm of a list, was asked back as "which one do
    you mean, Room 0.01, Room 0.06?": the rooms the list named, and the alarm is none of them.
    """
    from orchestrator.services.referent_resolver import _SENSED_CONDITION_RE

    looked = any(
        isinstance(f, dict) and f.get("tool") in TOOL_NAMES
        for f in (bus or {}).get(EARLIER_KEY) or []
    )
    return (
        enabled()
        and looked
        and not _OF_A_ROOM_RE.search(question or "")
        and not _SENSED_CONDITION_RE.search(question or "")
    )


def _asks_of_the_whole_building(lane: str, question: str) -> bool:
    """Whether a question about the state of the building was read as something to be done.

    "What are the three biggest problems at the moment?" went to the maintenance lane, which
    files reports. Not a report, it was answered there with three assets called problems, and
    the loop's own lookups were thrown away (BUG-1899).
    """
    return (
        lane in _READ_FROM_AN_OVERVIEW
        and bool(_OVERVIEW_RE.search(question or "") and _ASKS_RE.search(question or ""))
        and not _for_somebody_to_do(question)
    )


#: What stands for the air of a room, whose one "reading" is several.
_THE_AIR = ("PM2.5", "CO2")


def _quantities_before(earlier: Sequence[Dict[str, Any]]) -> Sequence[str]:
    """The quantity the last lookups read, or the two that say how good the air is."""
    said = _quantity_before(earlier)
    return (
        _THE_AIR if re.fullmatch(r"\W*(?:indoor\s+)?air(?:\s+quality)?\W*", said, re.I) else (said,)
    )


def _since_when(
    question: str, earlier: Sequence[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """The hours behind "how long has it been like that?", said of the last reading."""
    if not (_HOW_LONG_RE.match(question or "") or _SINCE_WHEN_RE.match(question or "")):
        return []
    if _asks_how_long(question, earlier) or not earlier:
        return []
    last = next((f for f in reversed(list(earlier)) if f.get("tool") in _READING_TOOLS), None)
    given = (last or {}).get("arguments") or {}
    if not given.get("place") or not given.get("quantity"):
        return []
    from orchestrator.services.requested_interval import building_local_now

    now = building_local_now()
    span = {"start": f"{now - timedelta(days=2):%Y-%m-%d %H:00}", "end": f"{now:%Y-%m-%d %H:%M}"}
    return [
        ("read_over_time", {"place": given["place"], "quantity": q, **span, "every": "hour"})
        for q in _quantities_before([last])
    ]


def _asks_how_long(question: str, earlier: Sequence[Dict[str, Any]]) -> bool:
    """Whether "how long for?" is said of a limit the last lookups were given (BUG-1890)."""
    if not _HOW_LONG_RE.match(question or ""):
        return False
    return any(
        (f.get("arguments") or {}).get(side) is not None
        for f in earlier
        for side in ("above", "below")
    )


def _goes_on_from_its_answer(lane: str, question: str, bus: Dict[str, Any]) -> bool:
    """Whether a turn is about the loop's own last turn, whatever lane its few words were read as.

    "The one on floor 5", in reply to "which lab?", went to the compliance lane and took 88 s to
    say that it could not be tied to a reading; "Why?" went to the diagnosis lane, which was not
    told what had been asked about.
    """
    earlier = bus.get(EARLIER_KEY) or []
    if agent_loop.waiting_question(earlier):
        return lane in _READ_FROM_A_REPLY and len((question or "").split()) <= 8
    if not earlier:
        return False
    if _HOW_SURE_RE.match(question or ""):
        return lane in _READ_FROM_A_REPLY
    if _says_it_again(question, earlier) or _asks_to_judge_it(question, earlier):
        return lane in _READ_FROM_A_REPLY | _READ_FROM_AN_OVERVIEW | {"report", "export"}
    if _picks_from_its_answer(question, earlier) and not _for_somebody_to_do(question):
        told_when = re.search(r"\b(?:when|if|whenever|once|as\s+soon)\b", question, re.IGNORECASE)
        also = frozenset() if told_when else frozenset({"alert"})
        return lane in _READ_FROM_A_REPLY | _READ_FROM_AN_OVERVIEW | also
    nobody = in_full.on() and _nothing_answers_there(lane)
    if lane not in _READ_FROM_A_REPLY | _READ_FROM_AN_OVERVIEW and not nobody:
        return False
    if _asks_why(question, earlier):
        return lane in _READ_FROM_A_REPLY
    # A short follow-up to the loop's own answer is about that answer, whatever lane its few words
    # suggest. "Can I trust them for a study then?" went to the advice lane, which gave the
    # temperature of every floor. The lane still answers when the loop does not.
    return (
        in_full.on()
        and in_full.leans(question, [{"role": "user", "content": "before"}])
        and (nobody or lane in _READ_FROM_A_REPLY or _asks_and_reports_nothing(lane, question))
        and not _for_somebody_to_do(question)
        and not _LOOKS_AHEAD_RE.search(question or "")
    )


def time_limit_s() -> float:
    """How long the loop may take before the lane is asked (``AGENT_FIRST_TIME_LIMIT_S``)."""
    try:
        from shared.config import settings

        return float(getattr(settings, "AGENT_FIRST_TIME_LIMIT_S", 0) or TIME_LIMIT_S)
    except Exception:  # pragma: no cover - a module loaded without the settings keeps its own
        return TIME_LIMIT_S


#: "Can you give me the floor plan for the lobby?": what the plan is wanted of.
_A_PLAN_OF_RE = re.compile(
    r"\b(?:plans?|maps?|layouts?|drawings?|blueprints?)\s+(?:of|for|around|near|showing|with)\s+"
    r"(?P<what>[^?.!,;]{2,60}?)\s*(?:\bplease\b|[?.!,;]|$)",
    re.IGNORECASE,
)


async def floor_of_what_is_named(question: str, book: Any = None) -> Optional[int]:
    """The floor of a place that a plan is asked for by name and not by number, or None.

    "The floor plan for the lobby" was asked back, which floor, and the asking was then taken for
    an answer to something else: nothing was shown (28 December 2026).
    """
    wanted = _A_PLAN_OF_RE.search(question or "")
    if not enabled() or not wanted or re.search(r"\d", question) or _A_FLOOR_RE.search(question):
        return None
    try:
        if book is None:
            from .toolbox import Toolbox

            book = await (await Toolbox.live())._map()
        match = book.resolve(wanted.group("what"))
    except Exception as exc:  # the lane then asks which floor, as it did
        logger.warning(f"[first_attempt] the floor of a named place was not read: {exc}")
        return None
    floors = {p.floor for p in (match.places or match.candidates) if p.kind != "building"}
    return next(iter(floors)) if len(floors) == 1 else None


def enabled() -> bool:
    """Whether the loop may answer first at all (``AGENT_FIRST_ENABLED``)."""
    try:
        from shared.config import settings

        return bool(getattr(settings, "AGENT_FIRST_ENABLED", False))
    except Exception:  # pragma: no cover - a module loaded without the settings keeps it off
        return False


def searches_first() -> bool:
    """Whether a general question is looked for in the building's own texts before it is answered."""
    from .toolbox import by_meaning_on

    return enabled() and by_meaning_on() and "capability" in lanes()


def lanes() -> FrozenSet[str]:
    """The lanes it answers first for: the setting, never more than the lookup lanes."""
    from shared.config import settings

    named = {
        x.strip()
        for x in str(getattr(settings, "AGENT_FIRST_LANES", "") or "").split(",")
        if x.strip()
    }
    return frozenset(named) & second_attempt.ELIGIBLE_LANES


#: "Which remaining period today has the best balance of light and quiet?" chooses among readings.
#: The advice lane told the person to look at each sensor themselves (BUG-1946).
_CHOOSES_ONE_RE = re.compile(
    r"\b(?:which|what)\s+(?:[\w-]+\s+){0,4}?(?:time|period|hour|slot|day|morning|afternoon|evening|"
    r"room|space|place|floor|area|lab|office)s?\b"
    r"|\bwhen\b[^?]{0,60}\b(?:best|quiet\w*|cool\w*|warm\w*|bus\w+|empt\w+|least|most)\b"
    r"|\bwhere\s+(?:should|can|could)\b"
    r"|\b(?:anywhere|somewhere)\b|\bany(?:\s+[\w-]+)?\s+(?:room|space|place|spot)s?\b",
    re.IGNORECASE,
)


def _asks_and_reports_nothing(lane: str, question: str) -> bool:
    """Whether a question the classifier took for a report reports nothing.

    "What is the next step when a leaking item is reported?" asks for a procedure. Report intake
    files nothing for such a question and passes it on; these are its own two tests (BUG-1945).
    """
    from orchestrator.services.report_intake_service import ReportIntakeService
    from orchestrator.services.report_statement import (
        asks_to_look_it_up,
        leads_up_to_a_question,
        wants_to_find_out,
    )
    from orchestrator.services.semantic_router import SemanticRouter

    if lane == "suggestion":
        # "Can we consider waterless urinals here?" was filed; the register holds what was decided.
        return savings.weighs_an_idea(question)
    return (
        lane in ("safety_report", "maintenance", "complaint")
        # "There's water dripping from the ceiling, who do I ring?" wants the number first.
        and (
            SemanticRouter.is_information_question(question or "")
            or leads_up_to_a_question(question or "")
            or asks_to_look_it_up(question)
            # "I need to determine whether the kitchen is closed in the afternoons" was filed.
            or wants_to_find_out(question)
            or bool(_WHO_TO_CONTACT_RE.search(question or ""))
            # "Is it OK if I bring pizza to our meeting?" was told that nothing has been filed.
            or _asks_what_to_do(question)
        )
        and not _for_somebody_to_do(question)
        and ReportIntakeService().classify_action(question or "") == "create"
    )


#: A post the building publishes a contact for, asked for as a post and not as a person.
_A_PUBLISHED_ROLE_RE = re.compile(
    r"\bwho(?:'s|\u2019s|\s+is|\s+are)\s+(?:the|our|your|on)\s+(?:[\w-]+\s+){0,3}?(?:first[\s-]+"
    r"aiders?|wardens?|marshals?|managers?|caretakers?|porters?|receptionists?|officers?|"
    r"technicians?|contacts?)\b",
    re.IGNORECASE,
)


def _asks_for_a_published_role(question: str) -> bool:
    """Whether a question refused as private asks who holds a post, and infers nothing of anyone.

    "Who is the first aider today?" was refused as the tracking of a person, with the first-aid
    contacts published (BUG-1968). The privacy rule itself must find nothing in the question: only
    the classifier's own label is set aside.
    """
    from orchestrator.services.privacy.inference_classes import classify_inference

    return bool(_A_PUBLISHED_ROLE_RE.search(question or "")) and not classify_inference(question)


def _read_and_not_advised(question: str) -> bool:
    """Whether readings answer a question the classifier took for one that wants advice."""
    return says_how_it_feels(question) or bool(_CHOOSES_ONE_RE.search(question or ""))


#: The kinds of answer that a question for advice may end with, without the advising lane.
_ADVICE_STANDS_ON = frozenset(
    {"answered", "answered_in_part", "needs_a_choice", "not_permitted"}
)  # fmt: skip


def _wants_advice(lane: str, question: str) -> bool:
    """Whether a question is for advice that no reading settles by itself."""
    return lane == "recommend" and not _read_and_not_advised(question)


#: "What does room 0.01 have in it?" was answered with the cleaning tasks and the routes that
#: name the room; the room's own entry has its equipment, its sensors and its size.
_WHAT_IS_IN_IT_RE = re.compile(
    r"^\W*what(?:['\u2019]?s|\s+is|\s+are|\s+does|\s+do\s+we\s+have)\s+(?:there\s+)?(?:in(?:side)?\s+)?"
    r"(?P<room>(?:room\s+)?\d+[.\-]\d+\w?)(?:\s+(?:have|contain|got)(?:\s+in(?:side)?(?:\s+it)?)?)?\W*$",
    re.IGNORECASE,
)
#: "What equipment is in the plant room?", "which machines serve room 2.02?": the room's own entry
#: names them. Of the whole building it is a count or a list, which other lookups give.
_MACHINES_IN_RE = re.compile(
    r"\b(?:what|which)\s+(?:equipment|machin(?:es?|ery)|plant|appliances?|devices?)\s+(?:"
    r"(?:(?:is|are|stands?|sits?|do\s+(?:we|you)\s+have)\s+)(?:there\s+|installed\s+|located\s+|kept\s+)?"
    r"in(?:side)?|serves?|feeds?|supplies|supply)\s+"
    r"(?!(?:the\s+|this\s+|our\s+)?(?:building|here|it|them|use|service|stock|need|operation)\b)(?:the\s+)?"
    r"(?P<room>[^\W_][^?!,;]{1,48}?)\W*$",
    re.IGNORECASE,
)
_SINCE_THEN = r"\b(?:today|yesterday|week|month|year|winter|summer|since|20\d\d)\b"
_SAME_ON_RE = one_sentence.compiled(
    r"\b(?:same|different|true|similar|like\s+that)\b[^.?!]{0,30}\b(?:at|on|for|during|over)\s+(?:the\s+|"
    r"a\s+)?(?P<days>weekends?|week\s*days?|(?:mon|tues|wednes|thurs|fri|satur|sun)days?)\b",
    re.IGNORECASE,
)


#: What is meant without a doubt. "Quietest" may be of people or of noise, and is left open.
_HOUR_OF = (
    (re.compile(r"\b(?:power|electricity|energy)\b", re.IGNORECASE), "electricity"),
    (re.compile(r"\bwater\b", re.IGNORECASE), "water flow"),
    (re.compile(r"\bbusiest\b", re.IGNORECASE), "people"),
)
_OF_THE_BUILDING_RE = re.compile(r"\b(?:the|this|our)\s+building\b|\bwe\b", re.IGNORECASE)


def _at_which_hour(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What is usual hour by hour, for "when does the building use the least power?".

    Left to the model, one ask read the hours, one the last seven days and one a month of days.
    """
    if not question_notes.asks_which_hour(question) or not _OF_THE_BUILDING_RE.search(question):
        return []
    of = next((quantity for said, quantity in _HOUR_OF if said.search(question)), "")
    if not of or not question_notes.asks_what_is_usual(question):
        return []
    return [("what_is_usual", {"quantity": of, "days": "every day", "place": "the building"})]


#: "Which floor uses the most electricity at night?"
_WHICH_AT_NIGHT_RE = one_sentence.compiled(
    r"\bwhich\s+(?:of\s+(?:the|our)\s+)?(?P<of>floor|level|store?y|room)s?\b(?:[^.?!]|\.(?=\d))*\b(?:at\s+night|"
    r"overnight|(?:during|through)\s+the\s+night|every\s+night)\b",
    re.IGNORECASE,
)


def _which_at_night(question: str, own: str = "") -> List[Tuple[str, Dict[str, Any]]]:
    """What each floor or room usually uses by the meter at night, when no one night is named.

    Left to the model it took 47 to 60 seconds: last week's average first, then a call that was
    not JSON, and what is usual only when it was sent back (BUG-2373). ``own`` is a follow-up in
    the words it was typed in: "at night" there is no night of the week asked about before.
    """
    asked = _WHICH_AT_NIGHT_RE.search(question or "")
    words = [w for w in re.findall(r"[a-z]+", (question or "").lower()) if w in _BY_THE_METER]
    if not asked or not words or _names_a_period(own or question):
        return []
    of = "rooms" if asked.group("of").lower() == "room" else "floors"
    night = {"from_time": "22:00", "to_time": "06:00", "days": "every day"}
    return [("what_is_usual", {"quantity": _BY_THE_METER[words[0]], "of": of, **night})]


#: "And somewhere to sit and eat?": the cafe downstairs and the snacks on the next floor were left
#: out, with "there is no eating area on that floor" (BUG-2408).
_SOMEWHERE_TO_EAT_RE = one_sentence.compiled(
    r"\b(?:where|somewhere|anywhere|any\s?place|a\s+place|places?)\b[^.?!]{0,40}\b(?:eat|have\s+(?:my\s+|our\s+|"
    r"some\s+)?(?:lunch|food|breakfast|a\s+snack)|(?:get|buy|find|grab)\s+(?:me\s+)?(?:some\s+|a\s+|my\s+)?(?:lunch|"
    r"food|breakfast|snacks?|coffee|tea|sandwich|something\s+to\s+eat))\b",
    re.IGNORECASE,
)
_SOMEWHERE_TO_EAT_CONTEXT = (
    "Asked for somewhere to eat, name every place the records give (a cafe, a kitchen, a break "
    "area, a vending machine) with where it is and its hours, the nearest first. If there is none "
    "on the floor they named, say so and send them to the ones on other floors."
)


_RUNS_AT_NIGHT_CONTEXT = (
    "The question is which equipment runs at night. What tells it is the electricity that is used "
    "then, floor by floor, and readings that say whether a machine is on. A maintenance contract, a "
    "cleaning round, a booking or an opening time says nothing of what is running: leave them out. "
    "If what is used at night was found, give it beside the day's and say on which floor it is "
    "highest. If nothing was found, or it has stopped being measured, say in one or two sentences "
    "that the building's records do not show what runs at night, and since when."
)


def _what_runs_at_night(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What the building and each floor use at night, and which such readings there are."""
    if not question_notes.asks_what_runs_at_night(question) or _names_a_period(question):
        return []
    what = {"quantity": "electricity", "place": "the building", "days": "every day"}
    return [
        ("what_is_usual", {**what, "from_time": "22:00", "to_time": "06:00"}),
        ("what_is_usual", {**what, "from_time": "09:00", "to_time": "17:00"}),
        ("what_is_usual", {**what, "of": "floors", "from_time": "22:00", "to_time": "06:00"}),
        ("what_is_measured", {"about": "electricity"}),
    ]


#: "Was Room 5.01 used on 23 December?", "did anyone use the boardroom yesterday?"
_WAS_IT_USED_RE = re.compile(
    r"^\W*(?:so\s+|and\s+|but\s+)?(?:(?:was|were|has|had)\s+(?P<a>(?!any|there\b|it\b|they\b).{2,60}?)\s+"
    r"(?:actually\s+|really\s+|ever\s+|being\s+|been\s+|at\s+all\s+)*"
    r"(?:used|in\s+use|occupied|unoccupied|empty|busy)\b"
    r"|did\s+(?:any(?:one|body)|people|somebody|someone)\s+(?:actually\s+|really\s+)?(?:use|go\s+in(?:to)?)\s+"
    r"(?P<b>(?!it\b|them\b).{2,60}?)\s+(?=on\b|yesterday\b|today\b|last\b|this\b|in\b|during\b|at\b))",
    re.IGNORECASE,
)


def _was_it_used(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The people counted in a place on a past day, and its bookings then.

    Left to the model, "was it used on 23 December?" was answered from a search, which read
    neither: "zero bookings" of a room that eight people had booked and sat in (BUG-2250).
    """
    asked = _WAS_IT_USED_RE.match(question or "")
    if not asked:
        return []
    from orchestrator.services.requested_interval import building_local_now

    place = re.sub(
        r"^(?:the|our)\s+(?=(?:room|floor|level)\b)",
        "",
        asked.group("a") or asked.group("b"),
        flags=re.I,
    )
    when = why_so.period_of(question, building_local_now())
    if not when or re.search(r"\b(?:which|what|who|how|any|rooms|floors)\b", place, re.IGNORECASE):
        return []
    return [
        ("query_events", {"kind": "booking", "place": place, **when}),
        ("read_period", {"place": place, "quantity": "people", **when}),
    ]


def _the_same_on_other_days(
    question: str, earlier: Sequence[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """What is usual on the days named and on the others, after a usual figure was given.

    "Is it the same at weekends?", after the hour of the least power, was answered with the
    kilowatt hours of a weekend beside those of five weekdays.
    """
    said = _SAME_ON_RE.search(question or "")
    last = next((f for f in reversed(list(earlier)) if f.get("tool") in _READING_TOOLS), None)
    if not said or not last or last.get("tool") != "what_is_usual":
        return []
    given = {k: v for k, v in (last.get("arguments") or {}).items() if k != "days"}
    days = said.group("days").lower().replace(" ", "")
    other = "weekdays" if days.startswith("weekend") else "weekends"
    if not given.get("place") and not given.get("of") and not given.get("kind"):
        given["place"] = "the building"
    return [("what_is_usual", {**given, "days": d}) for d in (days, other)]


_THE_WEEKEND = r"\b(?:weekends?|saturdays?|sundays?)\b"
_THE_WORKING_DAYS = (
    r"\b(?:(?:working|week|normal|ordinary|business)[\s-]*days?|rest\s+of\s+the\s+week|"
    r"during\s+the\s+week)\b"
)
_SET_AGAINST = (
    r"\b(?:lower|higher|less|more|fewer|quieter|busier|warmer|cooler|colder|hotter|same|differ\w*|"
    r"compar\w*|than|versus|vs|against|beside)\b"
)
_WEEKEND_AGAINST_RE = re.compile(
    rf"^(?=.*{_THE_WEEKEND})(?=.*{_THE_WORKING_DAYS})(?=.*{_SET_AGAINST})",
    re.IGNORECASE | re.DOTALL,
)
#: One weekend and not weekends.
_THAT_WEEKEND_RE = re.compile(
    r"\b(?:last|this|next|past|that|coming)\s+(?:weekend|saturday|sunday|week)\b|\byesterday\b|\btoday\b",
    re.IGNORECASE,
)
#: A word that names one quantity, where a question names it.
#: "Is this building compliant with every regulation that applies to it?" A search found the
#: hazard controls, and the answer said that nothing else was recorded, with four fire doors
#: overdue for their inspection (BUG-2454). One named regulation is still searched for.
_COMPLIANT_AS_A_WHOLE_RE = re.compile(
    r"^\W*(?:so\s+|and\s+)?(?:is|are|does|do)\s+(?:the\s+|this\s+|our\s+)?(?:whole\s+)?"
    r"(?:building|site|we)\s+(?:\w+\s+)?(?:compliant|legal|compl(?:y|ying)|conform(?:ing)?)"
    r"(?:\W*$|\s+(?:with|to)\s+(?:(?:every|all|any|each|of|the|its|our|relevant|applicable|"
    r"necessary|current|statutory|legal|building)\s+){1,5}"
    r"(?:regulations?|laws?|legislation|requirements?|obligations?|rules?|duties)\b)",
    re.IGNORECASE,
)

_NAMES_A_QUANTITY = (
    (r"\b(?:power|electric\w*|energy)\b", "electricity"), (r"\bgas\b", "gas"),
    (r"\bwater\b", "water"), (r"\b(?:bus(?:y|ier|iest)|people|occup\w+|footfall)\b", "people"),
    (r"\b(?:temperature\w*|warm\w*|cool\w*|cold\w*|hot\w*)\b", "temperature"),
    (r"\b(?:co2|co\u2082|carbon\s+dioxide|stuff\w+)\b", "CO2"), (r"\bhumid\w*\b", "humidity"),
    (r"\b(?:nois\w+|loud\w*)\b", "noise"),
)  # fmt: skip


def _named_quantity(question: str) -> str:
    """The one quantity a question names in so many words, or ""."""
    said = [q for shape, q in _NAMES_A_QUANTITY if re.search(shape, question or "", re.IGNORECASE)]
    return said[0] if len(said) == 1 else ""


def _weekends_beside_working_days(
    question: str, earlier: Sequence[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """What is usual at weekends and on working days, for a question that sets the two side by side.

    "Is the weekend lower than a working day?" was answered with a Saturday, a Sunday and a
    Friday taken one by one: no lower, where it is a third lower (BUG-2428).
    """
    if not _WEEKEND_AGAINST_RE.search(question or "") or _THAT_WEEKEND_RE.search(question):
        return []
    last = next((f for f in reversed(list(earlier)) if f.get("tool") in _READING_TOOLS), None)
    before = (last or {}).get("arguments") or {}
    quantity = _named_quantity(question) or str(before.get("quantity") or "")
    if not quantity:
        return []
    what = {"place": str(before.get("place") or "the building"), "quantity": quantity}
    return [("what_is_usual", {**what, "days": d}) for d in ("weekends", "weekdays")]


#: "How does this week compare with a normal week?"
_WEEK_AGAINST_USUAL_RE = one_sentence.compiled(
    r"\bthis\s+week\b[^.?!]*\b(?:normal|usual|typical|ordinary|average)\s+(?:week|one)\b|"
    r"\b(?:normal|usual|typical|ordinary|average)\s+week\b[^.?!]*\bthis\s+(?:week|one)\b|"
    r"\bthis\s+week\s+(?:been\s+)?(?:normal|usual|typical|unusual|out\s+of\s+the\s+ordinary)\b",
    re.IGNORECASE,
)


def _this_week_beside_the_usual(
    question: str, earlier: Sequence[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """This week so far beside the same hours of the weeks before, for "against a normal week".

    The model multiplied a usual hour by 168 to have a normal week, which no lookup gave, and the
    question was left without an answer (BUG-2442).
    """
    from orchestrator.services.requested_interval import building_local_now

    if not _WEEK_AGAINST_USUAL_RE.search(question or ""):
        return []
    last = next((f for f in reversed(list(earlier)) if f.get("tool") in _READING_TOOLS), None)
    before = (last or {}).get("arguments") or {}
    quantity = _named_quantity(question) or str(before.get("quantity") or "")
    if not quantity:
        return []
    now = building_local_now()
    monday = now - timedelta(days=now.weekday())
    return [
        (
            "compare_with_usual",
            {
                "place": str(before.get("place") or "the building"),
                "quantity": quantity,
                "start": f"{monday:%Y-%m-%d} 00:00",
                "end": f"{now:%Y-%m-%d %H:%M}",
            },
        )
    ]


#: "Which floor drove that?", after two periods were set side by side.
_WHAT_DROVE_IT_RE = one_sentence.compiled(
    r"\bwhich\s+(?:floors?|levels?|storeys?|part\s+of\s+the\s+building|parts?)\b[^.?!]{0,30}\b(?:dr(?:ove|ives?|iving)|"
    r"caus\w+|behind|accounts?\s+for|accounted\s+for|responsible|explains?|contributed|"
    r"made\s+the\s+difference|chang\w+|rose|r(?:i|o)se\w*|went\s+(?:up|down)|increas\w+|decreas\w+|"
    r"grew|fell|dropped)\b",
    re.IGNORECASE,
)


def _two_periods_before(earlier: Sequence[Dict[str, Any]]) -> Tuple[str, List[Dict[str, str]]]:
    """The quantity and the two periods that the turn before set side by side, or ("", [])."""
    seen: List[Tuple[str, str, str]] = []
    for step in reversed(list(earlier)):
        asked = step.get("arguments") or {}
        sides = asked.get("sides") if isinstance(asked.get("sides"), list) else [asked]
        for side in sides:
            if isinstance(side, dict) and side.get("start") and side.get("end"):
                one = (str(asked.get("quantity") or ""), str(side["start"]), str(side["end"]))
                if one[0] and one not in seen and (not seen or one[0] == seen[0][0]):
                    seen.append(one)
        if len(seen) >= 2:
            break
    if len(seen) < 2:
        return "", []
    return seen[0][0], [{"place": "the building", "start": s, "end": e} for _, s, e in seen[:2]]


#: "Which one went up the most against the week before that?"
_THE_ONE_BEFORE_RE = one_sentence.compiled(
    r"\bwhich\s+(?:ones?|floors?|levels?|of\s+(?:them|those|these))\b[^.?!]{0,30}\b(?:up|down|rose|risen|"
    r"increas\w+|chang\w+|fell|fallen|dropped|decreas\w+|grew|grown|gone|went)\b[^.?!]{0,50}\b(?:the\s+)?"
    r"(?:day|week|fortnight|month|period|time|one)s?\s+before\b",
    re.IGNORECASE,
)


def _against_the_one_before(
    question: str, earlier: Sequence[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """Each floor in the period that was read and in the one before it, of the same length.

    The first was read again floor by floor, the other not at all, and the answer named no floor.
    """
    if not _THE_ONE_BEFORE_RE.search(question or ""):
        return []
    for step in reversed(list(earlier)):
        asked = step.get("arguments") or {}
        by_floor = str(asked.get("of") or asked.get("place") or "").lower().startswith("floor")
        if not (by_floor and asked.get("quantity") and asked.get("start") and asked.get("end")):
            continue
        try:
            first, last = (datetime.fromisoformat(str(asked[k])[:10]) for k in ("start", "end"))
        except ValueError:
            return []
        if last > first and re.search(r"[ T]00:00", str(asked["end"])):
            last -= timedelta(days=1)  # until midnight is not that day
        until = first - timedelta(days=1)
        if first.day == 1 and (last + timedelta(days=1)).day == 1:
            begun = until.replace(day=1)  # the month before a month
        else:
            begun = first - (last - first) - timedelta(days=1)
        sides = [
            {"place": "the building", "start": f"{a:%Y-%m-%d}", "end": f"{b:%Y-%m-%d}"}
            for a, b in ((begun, until), (first, last))
        ]
        return [("compare", {"quantity": asked["quantity"], "of": "floors", "sides": sides})]
    return []


def _which_floor_drove_it(
    question: str, earlier: Sequence[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """Each floor in the two periods that were compared, for "which floor drove that?"."""
    before = _against_the_one_before(question, earlier)
    if before:
        return before
    if not _WHAT_DROVE_IT_RE.search(question or ""):
        return []
    quantity, sides = _two_periods_before(earlier)
    return [("compare", {"quantity": quantity, "of": "floors", "sides": sides})] if sides else []


#: "Which rooms were too hot last week?" No limit is named, so the model tried 24 °C first, was
#: told that nobody gave it, and took two minutes (BUG-2456).
_ROOMS_TOO_RE = one_sentence.compiled(
    r"^\W*(?:(?:and|so)\s+)?(?:(?:which|what|how\s+many)(?:\s+of\s+(?:the|our))?|(?:were|was|did|have|"
    r"are)\s+(?:there\s+)?any(?:\s+of\s+(?:the|our))?)\s+(?:rooms?|places?|spaces?|areas?)\b"
    r"(?P<where>[^.?!]{0,40}?)\b(?:too|uncomfortably|excessively|unacceptably)\s+"
    r"(?P<how>hot|warm|cold|cool|chilly|humid|damp|muggy|dry|stuffy|stale|airless)\b"
    r"(?P<rest>[^.?!]{0,40})\W*$",
    re.IGNORECASE,
)
_TOO_MUCH_OF = {
    **{w: ("temperature", "above") for w in ("hot", "warm")},
    **{w: ("temperature", "below") for w in ("cold", "cool", "chilly")},
    **{w: ("humidity", "above") for w in ("humid", "damp", "muggy")},
    "dry": ("humidity", "below"),
    **{w: ("CO2", "above") for w in ("stuffy", "stale", "airless")},
}


def _rooms_past_the_range(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The rooms and hours past the recommended range, for a period said to be "too" something."""
    from orchestrator.services.requested_interval import building_local_now

    asked = _ROOMS_TOO_RE.search(question or "")
    when = why_so.period_of(question, building_local_now()) if asked else {}
    if not when or re.search(r"\d\s*(?:\u00b0|deg|ppm|%)", question):
        return []
    quantity, side = _TOO_MUCH_OF[asked.group("how").lower()]
    floor = re.search(r"\b(?:floor|level)\s+(-?\d+)\b", question, re.IGNORECASE)
    place = f"floor {floor.group(1)}" if floor else "the building"
    return [
        ("read_period", {"place": place, "quantity": quantity, side: judgement.ADVISED, **when})
    ]


#: "How many times has this building had high levels of VOC, ozone, NO2 or PM2.5?" was looked for
#: in a register of air quality, one quantity was read, and the others were said not to be held.
_HOW_OFTEN_HIGH_RE = one_sentence.compiled(
    r"\b(?:how\s+(?:many\s+times|often|frequently)|(?:has|have|had|did|were|was)\s+(?:there|it|we|the|"
    r"this|any|our)|when\s+(?:did|was|were)|ever)\b[^.?!]{0,60}?\b(?:high|elevated|excessive|unsafe|"
    r"unhealthy|dangerous|harmful|exceed\w*|too\s+much|(?:above|over|beyond|past)\s+(?:the\s+|its\s+|"
    r"their\s+)?(?:\w+\s+)?(?:limits?|guidelines?|thresholds?|recommend\w*|safe\w*))\b",
    re.IGNORECASE,
)
_DAYS_LOOKED_BACK = 30


def _how_often_high(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Each quantity named, over the period, against its recommended limit."""
    from orchestrator.services.requested_interval import building_local_now

    text = unicodedata.normalize("NFKC", question or "")
    named = [q for q, said in _IDEAL_OF if re.search(rf"(?<!\w)(?:{said})(?!\w)", text, re.I)]
    if not named or not _HOW_OFTEN_HIGH_RE.search(text):
        return []
    if re.search(r"\d\s*(?:\u00b0|deg|ppm|ppb|%|db|lux)", text, re.I) or _WHY_OR_IF_RE.search(text):
        return []
    now = building_local_now()
    when = why_so.period_of(text, now)
    if not when:
        if _names_a_period(re.sub(r"\bthis(?=\s+(?:building|room|floor|place|site))", "the", text)):
            return []  # one that is not read here: the model is left to work it out
        begun = now - timedelta(days=_DAYS_LOOKED_BACK)
        when = {"start": f"{begun:%Y-%m-%d} 00:00", "end": f"{now:%Y-%m-%d %H:%M}"}
    floor = re.search(r"\b(?:floor|level)\s+(-?\d+)\b", text, re.IGNORECASE)
    room = None if floor else _IN_A_ROOM_RE.search(text)
    place = f"floor {floor.group(1)}" if floor else room.group("room") if room else "the building"
    return [
        ("read_period", {"place": place, "quantity": q, "above": judgement.ADVISED, **when})
        for q in named[:4]
    ]


_WHY_OR_IF_RE = re.compile(
    r"\b(?:why|if|should|would|could|will|can|happens?|warn\w*|alert\w*|notif\w*|caus\w*|do\s+i)\b",
    re.IGNORECASE,
)


def _with_less_use(
    question: str, earlier: Sequence[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, Any]]]:
    """A year of the meter, for "what would ten percent less save us in a year?"."""
    from orchestrator.services.agent.metered import share_less
    from orchestrator.services.requested_interval import building_local_now

    if share_less(question) is None:
        return []
    last = next((f for f in reversed(list(earlier)) if f.get("tool") in _READING_TOOLS), None)
    before = str(((last or {}).get("arguments") or {}).get("quantity") or "")
    words = [w for w in re.findall(r"[a-z]+", question.lower()) if w in _BY_THE_METER]
    quantity = _BY_THE_METER[words[0]] if words else before
    if quantity not in set(_BY_THE_METER.values()):
        return []
    now = building_local_now()
    year = {"start": f"{now - timedelta(days=365):%Y-%m-%d} 00:00", "end": f"{now:%Y-%m-%d %H:%M}"}
    return [("read_period", {"place": "the building", "quantity": quantity, **year})]


#: "Is the fire alarm test of 25 July within the required interval?"
_IN_TIME_RE = re.compile(
    r"^\W*(?:(?:and|so|but)\s+)?(?:is|are|was|were)\s+(?:the\s+|our\s+)?(?:last\s+|latest\s+)?"
    r"(?P<of>(?!that\b|it\b|this\b|they\b)[a-z][a-z\s-]{2,50}?)\s+(?:tests?|checks?|inspections?|servic\w+|"
    r"examinations?|drills?|reviews?)\b[^?]{0,60}\b(?:within\s+(?:the\s+|its\s+|their\s+)?(?:\w+\s+){0,2}?"
    r"(?:time|interval|period|schedule|limit|frequency)|in\s+(?:date|time)|on\s+(?:time|schedule)|"
    r"up\s+to\s+date|over\s?due|late)\b",
    re.IGNORECASE,
)


_IN_TIME_CONTEXT = (
    "The person asks whether a test or a check is within its time. It is when its next day is still "
    "to come. Where the lookup below lists it as overdue, say no first, give the day it was due "
    "and the day it was last done; that the last one was done in its own time is not the answer."
)


def _is_it_in_time(question: str, full: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The due day of a test, for "is that within the time it should be?" after its last date.

    Left to the model, the test of July was "within the interval", and then "13 days after the
    one before": neither says that the next one was due in August and is not done (BUG-2430).
    """
    said = _IN_TIME_RE.match(full or "") or _IN_TIME_RE.match(question or "")
    if not said:
        return []
    about = " ".join(said.group("of").lower().split())
    return [
        ("what_is_due", {"about": about, "days_ahead": 31}),
        (SEARCH, {"text": full or question}),
    ]


_COMPARE_FLOORS_RE = one_sentence.compiled(
    r"^\W*(?:(?:please|can\s+you|could\s+you|would\s+you|now)\s+)*(?:compare|how\s+do(?:es)?|what(?:\s+is|"
    r"['\u2019]s|\s+are)\s+the\s+differences?\s+between)\s+(?P<what>[^.?!]*\b(?:floors?|levels?)\b[^.?!]*)"
    r"\W*$",
    re.IGNORECASE,
)
#: What is left of "the first and second floors for me" when nothing but the floors was said.
_ONLY_FLOORS_RE = re.compile(
    r"\b(?:the|all|each|every|our|of|and|with|to|vs|versus|against|for|me|us|please|two|both|three|four|"
    r"floors?|levels?|compare|other|building|here|ground|top|bottom|upper|lower|first|second|third|"
    r"fourth|fifth|sixth|seventh|eighth|ninth|tenth|one|\d+(?:st|nd|rd|th)?)\b|[^\w\s]",
    re.IGNORECASE,
)
_FLOORS_COMPARED_CONTEXT = (
    "The person asks to compare floors and names no quantity: compare them on what is measured "
    "on them, from the newest readings below. Give only the floors that were named, a line for "
    "each quantity with the figure of each floor and which is higher, say that these are the "
    "newest readings, and leave out a quantity that has no figure. Do not ask which one is meant."
)


#: "Can you summarize environmental conditions across all floors?"
_CONDITIONS_BY_FLOOR_RE = one_sentence.compiled(
    r"\b(?:environment(?:al)?|indoor|comfort|air|room)?\s*(?:conditions?|environment|comfort)\b[^.?!]*\b(?:(?:across|"
    r"on|for|by|of|over|per|between)\s+(?:(?:all|each|every)\s+(?:of\s+)?)?(?:the\s+|our\s+)?(?:\w+\s+)?floors?\b(?!\s*"
    r"\d)|floor\s+by\s+floor)",
    re.IGNORECASE,
)


def _floors_with_no_quantity(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The floors by what is commonly measured, for "compare the first and second floors"."""
    if _CONDITIONS_BY_FLOOR_RE.search(question or "") and not re.search(r"\d", question):
        measured = ("temperature", "humidity", "CO2", "noise")
        return [("rank_places", {"quantity": q, "of": "floors"}) for q in measured]
    said = _COMPARE_FLOORS_RE.match(question or "")
    if not said or _ONLY_FLOORS_RE.sub("", said.group("what")).strip():
        return []
    return [
        ("rank_places", {"quantity": q, "of": "floors"})
        for q in ("temperature", "CO2", "noise", "people")
    ]


#: What is still to come is a forecast, and no lookup makes one.
_LOOKS_AHEAD_RE = re.compile(
    r"\b(?:forecast\w*|predict\w*|project(?:ed|ions?)|will|won['’]?t|going\s+to|tomorrow|tonight|"
    r"next|expect\w*|likely|coming|upcoming|future|later|by\s+(?:the\s+end|\d))\b",
    re.IGNORECASE,
)


def _asks_what_changed(lane: str, question: str) -> bool:
    """Whether a question read as a trend is about readings already taken.

    "What trends do you notice in energy usage?" waited 77 to 126 s for the forecasting lane and
    got no answer in three runs of three; read_over_time gives the days, the change, the highest.
    """
    return lane == "trend" and not _LOOKS_AHEAD_RE.search(question or "")


#: Lanes that answer in general terms and look nothing up.
_GENERAL_LANES = frozenset({"general", "general_knowledge", "general_guidance"})
#: Lanes that each say a part of what the assistant can do.
_ABILITY_LANES = frozenset({"automation_capability", "alert", "control", "recommend", "floor_plan"})
#: "What does a delta-T mean?", "write me a poem": no building holds the answer.
_NOT_OF_A_BUILDING_RE = one_sentence.compiled(
    r"^\W*(?:please\s+)?(?:(?:can|could)\s+you\s+)?(?:write|compose|translate|draft|code|define|sing|"
    r"solve|calculate|tell\s+me\s+an?\s+(?:joke|story|riddle|poem))\b"
    r"|\bwhat\s+(?:does|do)\b[^?.!]{0,40}\b(?:mean|stand\s+for)\b"
    r"|\bdifferences?\s+between\b"
    r"|^\W*what\s+(?:is|are)\s+(?:an?\s+)?[\w-]+(?:\s+[\w-]+)?\W*$",
    re.IGNORECASE,
)


#: "How do you monitor VOCs?", "how will the building respond if the CO2 rises?": how it is done
#: here, 286 of the 6,117 survey questions. General guidance is no answer to it.
_HOW_IT_IS_DONE_HERE_RE = re.compile(
    r"\bhow\s+(?:do|does|did|will|would|is|are|can|could)\s+(?:you|we|they|it|the|this|your|our|"
    r"these|those)\b",
    re.IGNORECASE,
)


#: "Can the building shut down equipment nobody uses?", "do the lights dim by themselves?": asked
#: of the building and its systems, and answered by what is recorded of them. It was told what the
#: assistant cannot switch. "Can the lights be turned off?" may be an order, and stays an order.
_A_SYSTEM_DOES_RE = re.compile(
    r"\b(?:can|could|does|do|did|will|would|is|are)\s+(?:(?:the|this|our|your|these|its)\s+)?"
    r"(?:[\w-]+\s+){0,2}?(?:building|site|systems?|lights?|lighting|lamps|heating|cooling|ventilation|hvac|"
    r"air[\s-]+con\w*|blinds|shades|windows|doors|sensors?|lifts?|elevators?|thermostats?|alarms?|"
    r"boilers?|pumps?|fans?|meters?|toilets?|taps|charg(?:ers?|ing\s+points?))\s+"
    r"(?!(?:be|get)\s+(?:turned|switched|set|raised|lowered|opened|closed|dimmed|adjusted|changed)\b)",
    re.IGNORECASE,
)


#: "How do I get a room for a meeting?", "how can I book a desk?": how it is done in this building,
#: which no general guidance knows.
_GET_ONE_HERE_RE = re.compile(
    r"\bhow\s+(?:do|can|could|would|should)\s+(?:i|we|somebody|someone|visitors?|staff|students?)\s+(?:go\s+"
    r"about\s+)?(?P<do>get(?:ting)?|book(?:ing)?|reserv(?:e|ing)|request(?:ing)?|hir(?:e|ing)|borrow(?:ing)?|"
    r"rent(?:ing)?|find(?:ing)?)\s+(?:hold\s+of\s+)?(?:an?|the|some|one\s+of\s+the)\s+(?P<what>(?:[\w-]+\s+){0,2}?"
    r"(?:rooms?|desks?|spaces?|lockers?|keys?|passes|pass|cards?|permits?|badges?|projectors?|labs?))\b",
    re.IGNORECASE,
)
_GET_ONE_HERE_CONTEXT = (
    "The person asks how to get something in this building. If a lookup says how it is done or whom "
    "to ask, give that. If none does, say in one sentence that the building's records do not say how "
    "it is done, name the desk, team or role that looks after the building from the lookups below, "
    "and offer what you can do yourself, such as saying which rooms are free. Do not tell how it is "
    "usually done in other buildings."
)


#: Somebody looks for a place. "Where can I find a barber shop?" was sent on to an online map, and
#: "I'm looking for one, where is it?" to the floor plans, with "none here" already found.
_LOOKS_FOR_A_PLACE_RE = re.compile(
    r"\bwhere(?:'s|\u2019s|\s+(?:is|are|can|could|do|would|will|might))\b|\blook(?:ing)?\s+for\s+an?\b|"
    r"\b(?:is|are)\s+there\s+(?:an?y?|some)\b|\bnearest\b",
    re.IGNORECASE,
)


def _no_such_place_here(question: str, attempt: Dict[str, Any], kind: str) -> bool:
    """Whether a place was looked for among the building's own and is not one of them."""
    return (
        kind == "not_in_model"
        and bool(_LOOKS_FOR_A_PLACE_RE.search(question or ""))
        and any(
            s.get("tool") in ("find_facility_or_topic", "find_places")
            and s.get("status") == "nothing_matched"
            for s in attempt.get("steps") or []
        )
    )


#: "Is the air conditioning on?" was answered "yes, it is running" out of a description of it. The
#: air handlers' fans say whether it is.
_IS_THE_AIR_MOVING_RE = one_sentence.compiled(
    r"\b(?:is|are|isn['\u2019]?t|aren['\u2019]?t)\s+(?:the\s+|our\s+|your\s+)?(?:[\w-]+\s+){0,2}?(?:air[\s-]?con\w*|"
    r"a/?c|hvac|ventilation|ahus?|air[\s-]handl\w+(?:\s+units?)?|fans?)\b[^.?!]{0,25}?"
    r"\b(?:on|off|running|working|operating|going)\b(?!\s+(?:order|hours|(?:an?\s+|the\s+)?(?:schedule|timer|sensor)|as\s+(?:it|they)\s+should))",
    re.IGNORECASE,
)


#: "How many people enter the building each day?": of the weeks before, and not of two days.
#: "What is on the risk register for fire?" was given a line on an electrical room as "the fire
#: risk": the whole register was read, and nothing said that no line of it is on fire.
_A_REGISTER_FOR_RE = one_sentence.compiled(
    r"\b(?:on|in)\s+the\s+(?P<register>(?:[a-z]+\s+){0,2}?[a-z]+)\s+register\s+(?:for|about|on|regarding|concerning)\s+"
    r"(?:the\s+|any\s+)?(?P<what>(?!me\b|us\b|my\b|our\b|this\b|that\b|today\b|building\b|\w+day\b)"
    r"[a-z][a-z-]{2,20}(?:\s+[a-z][a-z-]{2,20})?)\s*\W*$",
    re.IGNORECASE,
)
_COME_IN_A_DAY_RE = one_sentence.compiled(
    r"\b(?:people|visitors?|students?|staff|persons|footfall|arrivals)\b[^.?!]{0,40}"
    r"\b(?:(?:each|every|per|in\s+a|a|on\s+(?:an?|the)\s+(?:average|typical|normal|usual))\s+day|daily)\b"
    r"|\b(?:daily|average|typical|usual)\s+(?:footfall|visitors?|arrivals|number\s+of\s+(?:people|visitors))\b",
    re.IGNORECASE,
)


def _the_building_may_say(lane: str, question: str) -> bool:
    """Whether a question read as general, or as one about abilities, is looked up here first.

    "How can I change the temperature?" was answered with a page of general guidance while the
    building records who may change it and whom to ask; "can you guide visitors?" with a choice
    of floor plans. A general answer still follows when the building holds nothing on it.
    """
    if "capability" not in lanes() or _HOW_SURE_RE.match(question or ""):
        return False
    if lane in _GENERAL_LANES:
        return abilities.asked(question) or not _NOT_OF_A_BUILDING_RE.search(question or "")
    # A request that names its room belongs to the lane that carries it out or shows it.
    named = re.search(r"(?<![\w.])\d", question or "")  # not the 2 of CO2
    asked = (
        abilities.asked(question)
        or _HOW_IT_IS_DONE_HERE_RE.search(question or "")
        or _A_SYSTEM_DOES_RE.search(question or "")
    )
    return lane in _ABILITY_LANES and not named and bool(asked)


#: How much of a general question's answer must be in what was looked up.
_DRAWN_FROM_THE_RECORDS = 0.5


def _drawn(question: str, attempt: Dict[str, Any]) -> float:
    """The share of an answer's words, those of the question aside, that the lookups returned."""
    held = by_meaning.stems(
        " ".join(json.dumps(s.get("result") or {}, default=str) for s in attempt.get("steps") or [])
    )
    said = by_meaning.stems(attempt.get("text")) - by_meaning.stems(question)
    return len(said & held) / len(said) if said else 0.0


def _found_by_the_search(question: str, attempt: Dict[str, Any]) -> Dict[str, Any]:
    """An answer the search of the records gave, called one though the model's own lookup did not.

    "A contractor has to weld on the roof, what do they need first?" was answered with the permit
    and the competence the registers ask for, and recorded as "not in the model": the one lookup
    the model chose after the search had matched no row.
    """
    kind = str((attempt.get("kind") or {}).get("kind") or "")
    searched = any(
        s.get("tool") == SEARCH and s.get("status") == "ok" for s in attempt.get("steps") or []
    )
    text = str(attempt.get("text") or "")
    if not attempt.get("accepted") or kind != "not_in_model" or not searched:
        return attempt
    if agent_loop._says_not_recorded(text) or _drawn(question, attempt) < _DRAWN_FROM_THE_RECORDS:
        return attempt
    why = "found by a search of the building's records"
    return {**attempt, "reason": why, "kind": {"kind": "answered", "established": True, "why": why}}


#: "The building's records don't cover the difference between a load-bearing wall and a partition".
_THE_RECORDS_LACK_RE = re.compile(
    r"\brecords?\s+(?:here\s+)?(?:do|does)(?:n['\u2019]t|\s+not)\s+(?:cover|hold|state|give|say|explain|"
    r"define|describe|contain|mention|include|record|address|compare)\b",
    re.IGNORECASE,
)


def _holds_nothing_on_it(text: str) -> bool:
    """Whether an answer to a general question opens by saying that the records lack it.

    Wider than ``_says_not_recorded``, which also decides about questions of this building, whose
    answer goes on after such a sentence with what is recorded.
    """
    first = " ".join(re.split(r"(?<=[.!?])\s+", str(text or "").strip())[:1])
    return agent_loop._says_not_recorded(text) or bool(_THE_RECORDS_LACK_RE.search(first))


def _only_from_the_building(question: str, attempt: Dict[str, Any], lane: str) -> Dict[str, Any]:
    """An answer to a general question kept only when it says what the lookups returned.

    What the model knows by itself goes out through the lane, which labels it as general
    knowledge. "Not recorded" is no answer to a general question either: the lane has one. Nor
    is it to one that asks for advice, which the advising lane gives from the readings.
    """
    if _wants_advice(lane, question) and attempt.get("accepted"):
        found = str((attempt.get("kind") or {}).get("kind") or "")
        if found in _ADVICE_STANDS_ON:
            return attempt
        why = f"advice was asked for, and what was looked up gave none ({found or 'no kind'})"
        return {**attempt, "accepted": False, "declined_with": "", "reason": why}
    if lane not in _GENERAL_LANES or not attempt.get("accepted"):
        return attempt
    kind = str((attempt.get("kind") or {}).get("kind") or "")
    if kind == "not_permitted":
        return attempt
    if kind == "answered" and _HOW_IT_IS_DONE_HERE_RE.search(question or ""):
        return attempt
    if _GET_ONE_HERE_RE.search(question or ""):
        return attempt  # "nobody has written it down here" is the answer, with whom to ask
    if _no_such_place_here(question, attempt, kind):
        return attempt
    drawn = _drawn(question, attempt)
    attempt = {**attempt, "drawn_from_the_records": round(drawn, 2)}
    nothing = _holds_nothing_on_it(str(attempt.get("text") or ""))
    if kind == "answered" and drawn >= _DRAWN_FROM_THE_RECORDS and not nothing:
        return attempt
    why = f"a general question, and {drawn:.0%} of the answer's words are in what was looked up"
    return {**attempt, "accepted": False, "declined_with": "", "reason": why}


#: "The wayfinding displays", "our server room": something of the building that is asked about.
_ONE_OF_ITS_OWN_RE = re.compile(
    r"\b(?:the|our|your|this|these|those)\s+(?!(?:difference|best|worst|purpose|meaning|role|benefits?|"
    r"effects?|impact|importance|ideal|right|average|typical|normal|most|main|future|way|definition|"
    r"point|advantages?|risks?|same|world|uk|law|internet)\b)[a-z]",
    re.IGNORECASE,
)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\u201c\"*])")


def what_is_not_here(question: str, bus: Dict[str, Any]) -> str:
    """What the lookups said of the building's own thing, to stand after general knowledge, or "".

    "What do the wayfinding displays look like?" was answered with what such displays are like in
    modern buildings. That this one records none, and what it has for the purpose, was found and
    left out.
    """
    said = str(((bus or {}).get(RESULT_KEY) or {}).get("found_nothing") or "").strip()
    if not said or not _ONE_OF_ITS_OWN_RE.search(question or ""):
        return ""
    first = _SENTENCE_END_RE.split(re.sub(r"\s+", " ", re.sub(r"[*#`]", "", said)))[:2]
    if not re.search(r"\b(?:no|not|none|nothing)\b|n['\u2019]t\b", first[0], re.IGNORECASE):
        return ""
    return "**In this building:** " + " ".join(first)


#: "How does fan speed affect air quality?", "why do lifts need inspecting?": how things are, with
#: nothing in it that is somebody's own.
_HOW_THINGS_ARE_RE = re.compile(
    r"^\W*(?:how\s+(?:much\s+|often\s+|long\s+|quickly\s+|fast\s+)?(?:does|do|can|could|would|might|is|"
    r"are)\b[^?!]{0,90}?\b(?:affect|influence|impact|decrease|change|fall|drop|rise|fade|"
    r"improve|reduce|increase|help|relate|contribute|prevent|benefit|work|differ|save|measured|made|"
    r"calculated|compare|seasoned|cured|manufactured|constructed|produced|formed|derived|defined|"
    r"classified|graded)|why\s+(?:do|does|is|are|should|would)\s|what\s+(?:is|are|causes?|makes?)\s)",
    re.IGNORECASE,
)
_SOMEBODY_S_OWN_RE = re.compile(
    r"\b(?:the|this|that|these|those|our|your|my|their|its|it|they|here|there|we|you|i|me|us|building|room|"
    r"floor|now|today|yesterday|currently|recently|last|week|month|night)\b|\d",
    re.IGNORECASE,
)


#: Words of a general question that would pass for somebody's own: "THE purpose of curing", "THE
#: difference between two systems", "THE first six months of A BUILDING's life".
_IN_GENERAL_RE = re.compile(
    r"\bthe\s+(?:(?:main|usual|typical|real|primary|major|key|(?:most\s+)?common|si)\s+)?(?:(?:in|out)door\s+)?"
    r"(?:purpose|function|meaning|definition|role|point|units?(?:\s+of\s+measure(?:ment)?)?|symbol|formula|"
    r"benefit|advantage|disadvantage|importance|difference|relationship|link|cause|effect|impact|idea|"
    r"characteristic|feature|limitation|drawback|strength|weakness|"
    r"ingredient|component|constituent|type|kind|propert(?:y|ie)|stage|principle|symptom|sign|source)"
    r"s?\s+(?:of|between|in|to|behind|on|for)\b"
    r"|\bthe\s+(?:first|next|early|later)\s+(?:few\s+|[\w-]+\s+)?(?:hours?|days?|weeks?|months?|years?)\b"
    r"|\ban?\s+(?:new\s+|new-build\s+|typical\s+|modern\s+|large\s+|office\s+)?(?:building|room|floor)"
    r"(?:['\u2019]s)?\b",
    re.IGNORECASE,
)


#: "What are the primary indoor sources of VOCs?" was answered "the building's records identify the
#: main indoor sources", from a cleaning store and a note on scented products. What a building
#: spends or repairs is another matter.
_A_GENERAL_LIST_RE = re.compile(
    r"\bwhat\s+(?:is|are)\s+(?:the\s+|some\s+)?(?:main|usual|typical|primary|major|key|(?:most\s+)?common)\s+"
    r"(?:(?:in|out)door\s+)?(?:sources?|causes?|ingredients?|symptoms?|effects?|signs?)\s+(?:of|behind)\b"
    r"(?!.*\b(?:energy|electric\w*|power|water|gas|wast\w+|costs?|spend\w*|complain\w*|fault\w*|"
    r"fail\w*|alarms?|carbon|emissions?|delays?|outages?|downtime)\b)",
    re.IGNORECASE,
)


def asks_how_things_are(question: str) -> bool:
    """Whether a question asks how things are in general and names nothing of this building."""
    q = _IN_GENERAL_RE.sub("anything", question or "")
    if not _HOW_THINGS_ARE_RE.match(q) or _SOMEBODY_S_OWN_RE.search(q):
        return False
    from shared.config import settings

    name = re.findall(r"[a-z]{4,}", str(getattr(settings, "BUILDING_NAME", "") or "").lower())
    own = set(name) - {"building", "house", "tower", "centre", "center", "block", "school", "hall"}
    return not own & set(re.findall(r"[a-z]{4,}", q.lower()))


def _left_to_general_knowledge(question: str, attempt: Dict[str, Any], lane: str) -> Dict[str, Any]:
    """A general question the building holds nothing on, marked for the lane of general knowledge.

    "How does fan speed affect air quality?" was read as a question to be weighed, and got "The
    building does not record fan-speed data", which is so and answers nothing.
    """
    if lane in _GENERAL_LANES or not asks_how_things_are(question):
        return attempt
    text = str(attempt.get("text") or "")
    kind = str((attempt.get("kind") or {}).get("kind") or "")
    nothing = kind == "not_in_model" or _holds_nothing_on_it(text)
    if attempt.get("accepted") and not nothing and not _A_GENERAL_LIST_RE.search(question):
        return attempt
    if not attempt.get("ran") or kind == "not_permitted":
        return attempt
    why = "a general question, and the building holds nothing on it"
    return {**attempt, "accepted": False, "declined_with": "", "reason": why, IN_GENERAL: True}


#: Set on an attempt whose question the lane of general knowledge is to answer.
IN_GENERAL = "asked_in_general"

#: "How much does off-gassing decrease in a building's first six months?" was answered "I don't have
#: access to that building's data", which was then taken away as an answer about the exchange.
ASKED_IN_GENERAL_CONTEXT = (
    "This question asks how things are in general and not how they are in this building, whose "
    "records have been searched and hold nothing on it. So answer it as general knowledge, with "
    "the usual range where one is known, and say what it depends on. Do not begin with what you "
    "have no access to. "
)


def found_to_be_general(bus: Dict[str, Any]) -> bool:
    """Whether the loop looked, found nothing, and left a general question to general knowledge."""
    return bool(((bus or {}).get(RESULT_KEY) or {}).get(IN_GENERAL))


def lane_limit_s(node: str, bus: Optional[Dict[str, Any]] = None) -> Optional[float]:
    """The longest a lane may take when the loop is asked first; None without a limit."""
    if not enabled():
        return None
    limits = [_LANE_LIMIT_S[node]] if node in _LANE_LIMIT_S else []
    if node not in _NOT_A_LANE and ((bus or {}).get(RESULT_KEY) or {}).get("ran"):
        limits.append(max(_LEAST_S, second_attempt.seconds_left(bus, _TURN_LIMIT_S)))
    return min(limits) if limits else None


def _asks_of_a_kind_of_space(question: str) -> bool:
    """Whether the place asked about is a kind of space ("the terrace") and not a numbered one.

    A model holds rooms, and its texts speak of more: "a green roof on the second-floor terrace"
    stood in one whose gate said that a terrace does not exist. The lookups search both.
    """
    from orchestrator.services.referent_resolver import (
        KIND_SPACE,
        detect_typed_referent,
    )

    named = detect_typed_referent(question or "")
    # The 2 of "CO2 on the terrace" numbers no place.
    numbered = re.search(r"(?<![\w.])\d", question or "")
    return named is not None and named.kind == KIND_SPACE and not numbered


#: What to do, bring, arrange or have allowed: said in the building's documents, whatever the thing
#: is that it is asked of.
_WHAT_TO_DO_RE = re.compile(
    r"\b(?:what\s+(?:do|should|must|would|will)\s+(?:i|we|they)\s+(?:need(?!\s+to\s+know)|have\s+to(?!\s+know)|"
    r"arrange|bring|book|tell)|is\s+it\s+(?:ok(?:ay)?|all\s*right|alright|fine|allowed|permitted)\s+(?:if|to|for)|"
    r"(?:do|will|would)\s+(?:i|we|they)\s+(?:need|have)\s+(?:to(?!\s+know)|an?|any)\b|"
    r"(?:am\s+i|are\s+we|are\s+they)\s+allowed|(?:can|may|could)\s+(?:i|we|they)\s+(?:bring|use|install|"
    r"fit|store|leave|put|deliver)|how\s+(?:do|can|should)\s+(?:i|we)\s+(?:arrange|book|request|bring|"
    r"get\s+(?:an?|permission|access|hold))|"
    r"need\s+(?:a\s+)?(?:permit|permission|approval))\b",
    re.IGNORECASE,
)


def _asks_what_to_do(question: str) -> bool:
    """Whether it asks what is to be done, and not for a reading or a record of the thing.

    "A truck is bringing chillers on Wednesday. What do I need to arrange?" was refused because
    no chiller is in the building's model, with the rules for trucks in its handbook (BUG-2326).
    A numbered thing that is not there ("the lift in 9.12") is still refused by the gate.
    """
    numbered = re.search(r"(?<![\w.])\d+\.\d+\b|\b[A-Za-z]+[-_]\d+\b", question or "")
    return bool(_WHAT_TO_DO_RE.search(question or "")) and not numbered


#: "ok and who can I complain to": the words that join a turn to the one before say nothing of
#: what it asks, and every test of how a question begins missed it behind them.
_JOINED_ON_RE = re.compile(
    r"^\W*(?:(?:ok|okay|and|so|but|then|also|hmm+|oh|alright)\b[\s,.!-]*|"
    # "No hot water" and "cool the room" begin with words of their own.
    r"(?:right|fine|great|thanks|thank\s+you|well|cool|sure|yes|no)\s*[,.!-]\s*)+(?=\w+\s+\w)",
    re.IGNORECASE,
)


def _as_it_begins(question: str) -> str:
    """The question without the words that only join it to the turn before."""
    return _JOINED_ON_RE.sub("", question or "", count=1) or str(question or "")


#: Words over three letters of a question that has no subject.
_SAYS_NO_THING = frozenset(
    "case true happen happens happened situation matter mean means think thing things something "
    "anything everything really possible sure like else right wrong about make makes work works "
    "sort kind tell know help explain done doing were would could should might point idea".split()
)
_THAT_ALONE_RE = re.compile(r"\b(?:that|this|it|those|these|they|them|one)\b", re.IGNORECASE)


def points_at_nothing(question: str) -> bool:
    """Whether a question holds only a "that" and no thing of its own ("if that were the case?")."""
    from . import supposed

    if says_how_it_feels(question) or re.search(
        r"\b(?:open|closed|shut|safe|busy|here|hot|cold|warm|stuffy|noisy|quiet)\b", question, re.I
    ):
        return False  # of the building, or of where the person is
    named = [n for n in supposed.names_in(question) if len(n) == 1 and n[0] not in _SAYS_NO_THING]
    return bool(_THAT_ALONE_RE.search(question or "")) and not named


def _only_lookups_in_it(lane: str, bus: Dict[str, Any]) -> bool:
    """Whether a question was split into parts, and a lookup answers each of them.

    "If I did not move for 18 hours, would the building call for help?" was made into a plan of
    three steps while the loop was looking it up. Its work was dropped, and the plan ended after
    140 seconds with nothing (28 December 2026). The plan still runs when the loop finds nothing.
    """
    parts = (bus.get("multi_intent_plan") or {}).get("sub_intents") or []
    return lane == "planner" and bool(parts) and all(p.get("intent") in lanes() for p in parts)


#: Words without which no plan of a floor is asked for.
_OF_A_PLAN_RE = re.compile(
    r"\d|\b(?:floors?|levels?|storeys?|plans?|maps?|layouts?|rooms?|show|display|draw|pictures?|images?|"
    r"diagrams?|drawings?|basement|ground|wing)\b",
    re.IGNORECASE,
)


def _in_its_full_words(bus: Dict[str, Any]) -> str:
    """A follow-up as the dialogue step wrote it out for this turn, or ""."""
    written = bus.get("coref_rewrite")
    return str(written.get("rewritten") or "") if isinstance(written, dict) else ""


def wanted(
    lane: str, target: str, question: str, bus: Dict[str, Any], first_turn: bool = False
) -> Tuple[bool, str]:
    """(ask the loop first, why or why not), after every routing rule has decided the lane."""
    ask, why = _wanted_in_its_lanes(lane, target, question, bus, first_turn)
    if not ask and enabled() and one_engine.takes(lane, _as_it_begins(question), bus):
        return True, f"a question, and the loop is the one engine ({why})"
    return ask, why


def _wanted_in_its_lanes(
    lane: str, target: str, question: str, bus: Dict[str, Any], first_turn: bool
) -> Tuple[bool, str]:
    """The same for the lanes the loop was given, each by a rule of its own."""
    if not enabled():
        return False, "the loop does not answer first"
    question = _as_it_begins(question)
    from orchestrator.services.report_statement import order_to_log

    if order_to_log(question):
        # "Log a fault for it then" was looked for in five registers for 99 s, and told "I cannot".
        return False, "it orders a report to be logged"
    from . import watch

    if bus.get(watch.ORDERS_KEY):
        # "Delete it please" was read as an order, then taken for a change to a record.
        return False, "it is an order about an alert of the person's own"
    # Of a discovery question the dialogue step has written its count of the sensors by now. That
    # is the lane's answer and no decision: "do you have any CO2 meters out of range?" was
    # answered by the loop, and the list of sensors was sent in its place.
    # "It's so dry up here on five" and "what should I worry about first?" were asked back about by
    # the step that reads the question, which looks nothing up. That question back still follows
    # when the lookups give no answer. One that a rule asks ("which office?") is a decision.
    asked_back = lane == "clarification" and bool(bus.get(ASKED_BACK_KEY))
    decided = bus.get("dialogue_response") and lane != "discovery" and not asked_back
    # The gate's own refusal still follows when the lookups find nothing either.
    unknown = bool(bus.get("referent_refusal_result"))
    # "Who do I tell?", after a room that is not there, was refused for the room (BUG-2366).
    of_no_place = (
        _asks_of_a_kind_of_space(question)
        or _asks_what_to_do(question)
        or _WHO_TO_CONTACT_RE.search(question)
    )
    if decided or (unknown and not of_no_place):
        return False, "the turn was already decided"
    if unknown:
        lane = target = "capability"
    if asked_back and first_turn and points_at_nothing(question):
        # "What would you do if that were the case?" to begin with: told of the Christmas closure.
        return False, "nothing was said before for it to point at"
    if asked_back or _only_lookups_in_it(lane, bus):
        lane = target = "analytics"
    if lane == target == "deliberate":
        if (bus.get("user_context") or {}).get("deliberate_pending"):
            return False, "the reply belongs to a question the weighing lane has open"
        if _goes_on_from_the_weighing(question, bus):
            return False, "it goes on from the weighing lane's own answer"
        # Every other question it would weigh is looked up first, with that lane to fall back on.
        # Asked side by side, "which room is best to study in?" was sent back to be rephrased
        # after 89 s, and "is there anywhere warm to work?" ended without an answer after 117 s
        # (22 s by lookup); an order over several needs is one lookup, find_rooms (BUG-1796).
        lane = target = "analytics"
    if lane == "recommend":
        # What to do rests on what is recorded here first: "what does a contractor need before
        # welding on the roof?" was given a list of the roof's sensors with the permit rules
        # held, and "how can I improve the air?" advice on dampers (BUG-2136).
        lane = "sensor_data"
    if lane == target == "diagnosis" and why_so.asks(question):
        # Of four questions why a place was warm, dry or stuffy the lane refused two and gave the
        # others reasons for a warmth that was not there, in 15 to 35 s. It still follows when
        # the lookups give no answer.
        lane = target = "analytics"
    if _asks_what_changed(lane, question):
        lane = target = "analytics"
    if lane == target == "comfort_history":
        # Meant for one rule ("when was it last comfortable?"), and chosen by the model for
        # "it feels stuffy in the afternoons, am I imagining it?". It holds no figure.
        lane = target = "analytics"
    if lane == target == "readiness_check" and room_needs.asks_which_rooms(question):
        # Whether ONE room is ready is this lane's; "which rooms have equipment that is not
        # ready?" was asked back which room it should check (28 December 2026).
        lane = target = "analytics"
    if lane == "privacy_refusal" and _asks_for_a_published_role(question):
        lane = target = "capability"
    if lane == "control" and _MAY_I_RE.match(question or ""):
        lane = target = "capability"
    if abilities.orders_a_change_of_a_record(question) and lane != "privacy_refusal":
        # Report intake would file "assign the first one to the plumber" as a fault of its own.
        lane = target = "capability"
    if target == "floor_plan" and question_notes.asks_the_way(question):
        # "How do I get to 0.01 from the third floor?" was shown the plan of floor 0.
        lane = target = "capability"
    # "And upstairs?", after "is the building safe to occupy?", went to the reports of hazards.
    if target == lane and _asks_and_reports_nothing(lane, _in_its_full_words(bus) or question):
        lane, target = "sensor_data", "sparql"  # intake itself files nothing and passes it on
    if _goes_on_from_its_answer(lane, question, bus) or _asks_of_the_whole_building(lane, question):
        lane, target = "sensor_data", "sparql"
    if target == "floor_plan" and _WHERE_IS_A_THING_RE.search(question or ""):
        # Without a room or a floor in the question the lane can only ask which floor to show
        # ("I'm looking for a barber shop. Where is it?"), or drafts something else ("my phone is
        # nearly dead, where can I plug it in?"); the lookup says where, or that there is none.
        lane = target = "capability"
    if target == "floor_plan" and _floors_with_no_quantity(question):
        # "Environmental conditions across all floors" are readings, and no plan shows them.
        lane = target = "analytics"
    if target == "floor_plan" and first_turn and not _OF_A_PLAN_RE.search(question or ""):
        # "In there rooftop green space?" was asked which floor's plan to show (28 December 2026).
        lane = target = "capability"
    if _the_building_may_say(lane, question):
        lane = target = "capability"
    if lane == "report" and _how_it_went(question):
        lane = target = "analytics"
    makes = drawn.asked(question) or abilities.whether_it_makes_them(question)
    if lane != "privacy_refusal" and makes:
        lane = target = "analytics"  # its lookups, and then the chart or the file (``drawn``)
    if lane not in lanes():
        return False, f"the {lane or 'unnamed'} lane is not one the loop answers first for"
    # Discovery is answered by the response step itself, from the cached sensor list.
    if target not in _LOOKUP_NODES and not (lane == "discovery" and target == "response"):
        return False, f"a rule sent the turn to {target}"
    if _for_a_lane_that_makes_it(question):
        return False, "a chart, a file, a plan or a forecast is asked for"
    rule = second_attempt.refused_by_a_rule(bus)
    if rule:
        return False, rule
    return True, f"the {lane} lane is one the loop answers first for"


def history(messages: Sequence[Any]) -> List[Dict[str, str]]:
    """The turns before this one, oldest first, as the loop reads them."""
    out: List[Dict[str, str]] = []
    for m in list(messages or [])[:-1]:
        role, content = getattr(m, "role", ""), getattr(m, "content", "")
        role = str(getattr(role, "value", role) or "")
        if role in ("user", "assistant") and content:
            out.append({"role": role, "content": drawn.as_it_was_told(str(content))})
    return out


def start_turn(bus: Dict[str, Any]) -> None:
    """Hand the last turn's focus to this one, once.

    Called before anything else in a turn. The focus is about the turn just before: whatever
    answers this turn, or fails to, must not leave it standing for the one after.
    """
    bus.pop(ASKED_BACK_KEY, None)
    held = bus.pop(FOCUS_KEY, None)
    if isinstance(held, list) and held:
        bus[EARLIER_KEY] = held


#: The turn before asked where or which place. "What would you like to know?" did not.
_ASKED_WHICH_RE = one_sentence.compiled(
    r"\b(?:which|where|what)\b[^?.]*\b(?:room|place|floor|office|lab|laboratory|zone|space|location|"
    r"one)s?\b[^?.]*\?|\bwhere\s+(?:is|are|was)\s+(?:it|you|this|that)\b[^?.]*\?",
    re.IGNORECASE,
)


def waits_for_a_reply(bus: Dict[str, Any], messages: Sequence[Any] = ()) -> bool:
    """Whether the turn before asked for a place, by the loop or by any lane."""
    return bool(
        agent_loop.waiting_question(bus.get(EARLIER_KEY) or [])
        or _ASKED_WHICH_RE.search(_just_answered(messages))
    )


def keep_for_the_next_turn(bus: Dict[str, Any]) -> None:
    """Leave the last lookup standing after a turn that asked nothing: "thanks" ends no topic."""
    if bus.get(EARLIER_KEY):
        bus[FOCUS_KEY] = bus[EARLIER_KEY]


def question_of(state: Any) -> str:
    """The question as typed; in English when the person wrote another language."""
    bus = getattr(state, "intermediate_results", None) or {}
    typed = str(getattr(state, "user_message", "") or "").strip()
    messages = getattr(state, "messages", None) or []
    read = str(getattr(messages[-1], "content", "") or "").strip() if messages else ""
    return read if (read and str(bus.get("_user_lang") or "en") != "en") else (typed or read)


#: Personas that ask for nothing beyond the plain language every answer is written in.
_PLAIN_PERSONAS = frozenset({"", "general", "occupant", "building_occupant"})


def _ranges_in_words(ranges: Sequence[Dict[str, Any]]) -> str:
    """The ranges a person has said suit them, as one sentence, or ""."""
    said: List[str] = []
    for r in ranges:
        low, high, unit = r.get("pref_min"), r.get("pref_max"), str(r.get("unit") or "")
        if low is not None and high is not None:
            span = f"{low:g} to {high:g} {unit}"
        elif low is not None:
            span = f"at least {low:g} {unit}"
        elif high is not None:
            span = f"at most {high:g} {unit}"
        else:
            continue
        said.append(f"{str(r.get('label') or r.get('category') or '').lower()}: {span}")
    return "; ".join(said)


def what_is_known(bus: Dict[str, Any], persona: str = "", suits: str = "", place: str = "") -> str:
    """Who is asking, and what was said before the turns the loop is shown word for word.

    The loop reads the last three turns. "I work in 5.02", said at the start of a long
    conversation, reached every prompt of the pipeline through the session summary and never
    reached the loop. The summary carries the person's own words and no measurement
    (``services/session_summary``), so nothing in it can be repeated as a reading.
    """
    said: List[str] = []
    persona = str(persona or "").strip().lower()
    if persona not in _PLAIN_PERSONAS:
        article = "an" if persona[0] in "aeiou" else "a"
        said.append(
            f"The person asking is {article} {persona.replace('_', ' ')}. Order and word the answer for "
            "them; the facts and the figures are the same for everyone."
        )
    if suits:
        said.append(
            f"They have said what suits them ({suits}). When they ask whether a place is "
            "comfortable or right for them, look up the reading, compare it with this range, and "
            "say that it is the range they gave. It is not a rule of the building."
        )
    if place:
        said.append(place)
    summary = str((bus or {}).get("session_summary") or "").strip()
    if summary:
        said.append(
            f"{summary}\nUse these only to understand what this question refers to, for example "
            "which room is theirs."
        )
    return "\n\n".join(said)


#: The question is about the person asking, so an answer given their ranges is theirs alone.
_ABOUT_THE_ASKER_RE = re.compile(r"\b(?:i|me|my|mine|we|us|our|ours)\b", re.IGNORECASE)

#: On the bus: this answer was judged by what one person has said suits them, and is not kept
#: for the next person who asks the same words.
PERSONAL_KEY = "answer_is_personal"


async def _ranges_of(bus: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What the person asking has saved about their comfort; nothing for a guest."""
    from orchestrator.services.user_preference_store import (
        get_user_preference_store,
        identified,
    )

    user_id = str(bus.get("user_id") or "")
    if not identified(user_id, str(bus.get("user_role") or "")):
        return []
    return await get_user_preference_store().stated_ranges(user_id)


def _places_of(focus: Sequence[Dict[str, Any]]) -> str:
    """The places the turn before was about, whose numbers are names and not readings.

    "Is there a quieter room on the same floor?" was answered with "quieter than 7.31" and the
    answer was dropped: 7.31 is in the question before, not in this one or its lookups.
    """
    said: List[str] = []
    for f in focus:
        asked = f.get("arguments") or {}
        sides = [s for s in asked.get("sides") or [] if isinstance(s, dict)]
        said += [str(a.get(k) or "") for a in (asked, *sides) for k in ("place", "floor", "name")]
    return " ".join(x for x in said if x)


def _limits_of(focus: Sequence[Dict[str, Any]], messages: Sequence[Any]) -> str:
    """The limit still being asked about: "And in Room 7.32?" is about Room 7.31's 66 dB.

    Only one that was said aloud. A limit the model chose for itself and nobody read is not
    the person's a turn later either (BUG-1876).
    """
    aloud = set(re.findall(r"\d+(?:\.\d+)?", " ".join(m["content"] for m in history(messages))))
    asked = [f.get("arguments") or {} for f in focus]
    limits = [f"{a[k]:g}" for a in asked for k in ("above", "below") if _is_number(a.get(k))]
    return " ".join(x for x in limits if x in aloud)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _just_answered(messages: Sequence[Any]) -> str:
    """The answer the turn before gave, whose figures were checked against its lookups then."""
    said = history(messages)
    return said[-1]["content"].split("\n\n---\n")[0] if said else ""


def _whereabouts_of_a_person(question: str) -> Dict[str, Any]:
    """The refusal to say where somebody is or was, unless a thing or a firm goes by that name.

    "Where was John Smith yesterday?" was looked up, and the answer said that no access event is
    kept under that name. A visitor log that a building supplies may hold one.
    """
    name = whereabouts.name_asked_for(question)
    if not name:
        return {}
    held = by_meaning.has_name(name)
    if whereabouts.asks_where_it_is(question):
        refused = held is False
    elif held is None:
        # Its words are not read yet, and a name of two words that comes and goes is a person's.
        refused = " " in name
    else:
        refused = not by_meaning.names_a_firm_or_a_thing(name)
    if not (refused or _titled(question)):
        return {}
    _COUNTS["asked_where_a_person_is"] = _COUNTS.get("asked_where_a_person_is", 0) + 1
    why = "it asks where a person is, which nothing here answers"
    return {
        "ran": True,
        "accepted": True,
        "reason": why,
        "kind": {"kind": "not_permitted", "established": True, "why": why},
        "text": (whereabouts.REFUSAL if _titled(question) else whereabouts.refusal(name, question)),
        "steps": [],
        "searched": [],
        "seconds": 0.0,
    }


def _titled(question: str) -> bool:
    return whereabouts.of_a_titled_person(question)


def known_or_none(
    question: str, earlier: Sequence[Dict[str, Any]], full: str = ""
) -> List[Tuple[str, Dict[str, Any]]]:
    """``lookups_known``, or none when it fails: the model can still choose its own.

    One shape that read a missing key took the whole turn from the loop, and the lane it fell to
    gave no answer (BUG-2399).
    """
    try:
        return lookups_known(question, earlier, full)
    except Exception as exc:
        logger.error(f"[first_attempt] known lookups failed: {exc}", exc_info=True)
        return []


async def _attempt(
    question: str,
    bus: Dict[str, Any],
    messages: Sequence[Any],
    why: str,
    persona: str = "",
    refused: bool = False,
    **kwargs: Any,
) -> Dict[str, Any]:
    earlier = [f for f in bus.get(EARLIER_KEY) or [] if isinstance(f, dict)]
    from orchestrator.services import usual_place

    suits = _ranges_in_words(await _ranges_of(bus))
    theirs = usual_place.in_words(
        await usual_place.held(bus) if usual_place.refers(question) else None
    )
    # Until the place is named there is nothing to look up. A reply to that question is not
    # asked it again: "the big one" may be all the person can say.
    waiting = agent_loop.waiting_question(earlier)
    unsaid = not theirs and not waiting and usual_place.unsaid(question)
    # Half of "my office is freezing, is that normal for this building?" is about the building.
    of_the_building = unsaid and bool(_is_it_so_here(question))
    unsaid = unsaid and not of_the_building
    # "Has it been like that all week?" while "which lab?" is still open: nothing can be read
    # until it is said, and the lane it was handed to looked for 115 s and gave up (BUG-1918).
    unsaid = unsaid or bool(waiting and question.rstrip().endswith("?"))
    points_at = "" if unsaid else _points_at(question, messages, earlier)
    before = history(messages)
    full = "" if unsaid or points_at else await in_full.read(question, before)
    known = known_or_none(question, earlier, full)
    if not known:
        # Only what no shape fits as it was typed: "evaluations" is no slip for "evacuation".
        spelled = by_meaning.put_right(question)
        known = known_or_none(spelled, earlier, full) if spelled != question else []
    if not known and not earlier and _asks_what_to_do(question):
        # The word "chiller" was taken for a reading of water, and the handbook was not searched.
        known = [(SEARCH, {"text": question})]
    if full and not known:
        # Said in full it stands by itself, and so do the lookups known from its shape.
        known = known_or_none(full, [])
    known = with_the_state_of_the_lifts(full or question, known)
    of_a_person = _whereabouts_of_a_person(full or question)
    if of_a_person:
        return of_a_person
    attempt = await second_attempt.run(
        question,
        bus,
        why,
        place_unsaid=unsaid,
        thing_unsaid=bool(points_at),
        history=before,
        full=full,
        earlier_focus=earlier,
        context="\n\n".join(
            x
            for x in (
                what_is_known(bus, persona, suits, theirs),
                (
                    _IS_IT_SO_HERE_CONTEXT
                    if of_the_building
                    else (
                        _FEELS_SO_AGAIN_CONTEXT
                        if _FELT_RE.search(question or "") and _COMES_BACK_RE.search(question or "")
                        else _SAID_HOW_IT_FEELS if says_how_it_feels(question) else ""
                    )
                ),
                (
                    why_so.CONTEXT
                    if why_so.lookups(full or question)
                    else _WHY_CONTEXT if _asks_why(question, earlier) else ""
                ),
                _SAY_IT_AGAIN_CONTEXT if _says_it_again(question, earlier) else "",
                _JUDGE_IT_CONTEXT if _asks_to_judge_it(question, earlier) else "",
                _than_what(question, bus),
                _POINTS_CONTEXT.format(said=points_at) if points_at else "",
                _MAY_I_CONTEXT if _MAY_I_RE.match(question or "") else "",
                "" if earlier or refused else whose.context(question),
                booked_empty.context(full or question),
                asked_once.context(question, before),
                wasted.context(full or question),
                spikes.context(full or question),
                by_hour.context(full or question, _on_the_clock_here()),
                _NOT_DONE_CONTEXT if refused else "",
                (
                    abilities.CHANGE_A_RECORD
                    if abilities.orders_a_change_of_a_record(question)
                    else ""
                ),
                (
                    _SET_IT_HERE_CONTEXT
                    if _whom_for_an_alert(question, full)
                    else (
                        _whom_to_ring(f"{question} {full}")
                        if _WHO_TO_CONTACT_RE.search(question or "")
                        else ""
                    )
                ),
                _HOW_SURE_CONTEXT if earlier and _HOW_SURE_RE.match(question or "") else "",
                _HOW_LONG_CONTEXT if _asks_how_long(question, earlier) else "",
                why_so.what_worse_means(question, before),
                _SAME_ON_CONTEXT if _the_same_on_other_days(question, earlier) else "",
                _FLOORS_COMPARED_CONTEXT if _floors_with_no_quantity(question) else "",
                way_out.CONTEXT if way_out.asks(full or question) else "",
                (at_hours.DAYLIGHT_CONTEXT if at_hours.by_daylight(full or question) else ""),
                _IN_TIME_CONTEXT if _is_it_in_time(question, full) else "",
                _SINCE_WHEN_CONTEXT if _since_when(question, earlier) else "",
                _CAN_TRUST_CONTEXT if earlier and _CAN_TRUST_RE.search(question or "") else "",
                (
                    _HOW_IT_WENT_CONTEXT
                    if _how_it_went(question)
                    else _OVERVIEW_CONTEXT if _wants_an_overview(question) else ""
                ),
                (
                    _IS_IT_WELL_CONTEXT
                    if _wants_an_overview(question) and _IS_IT_WELL_RE.search(question)
                    else ""
                ),
                _DOES_IT_REALLY_CONTEXT if _DOES_IT_REALLY_RE.search(question or "") else "",
                _IT_WAS_READ_CONTEXT if _what_would_show_it(full or question) else "",
                _THE_OLDEST_CONTEXT if _the_longest_open(question, full, earlier) else "",
                _GET_ONE_HERE_CONTEXT if _GET_ONE_HERE_RE.search(question or "") else "",
                _MEANT_TO_BE_CONTEXT if _MEANT_TO_BE_RE.search(question or "") else "",
                (
                    _WHAT_FIRST_CONTEXT
                    if _WHAT_FIRST_RE.search(question or "") and not _NEW_HERE_RE.search(question)
                    else ""
                ),
                _GETTING_WORSE_CONTEXT if _GETTING_WORSE_RE.match(question or "") else "",
                _RUNS_AT_NIGHT_CONTEXT if _what_runs_at_night(full or question) else "",
                _SOMEWHERE_TO_EAT_CONTEXT if _SOMEWHERE_TO_EAT_RE.search(question or "") else "",
                _ROOMS_TO_LEAVE_CONTEXT if _ROOMS_TO_LEAVE_RE.search(question or "") else "",
                _CHANGING_CONTEXT if _is_it_changing(question, earlier) else "",
                _OTHER_HOURS_CONTEXT if _other_hours(full or question) else "",
                _ANYBODY_THERE_CONTEXT if _ANYBODY_THERE_RE.search(question or "") else "",
                _EQUAL_PARTS_CONTEXT if _so_far_against_before(full or question) else "",
                (
                    _WHAT_IT_IS
                    if _wants_an_overview(question) and _WHAT_IT_IS_RE.search(question)
                    else ""
                ),
                (
                    the_one_picked(question, _just_answered(messages))
                    or (
                        f"{_OF_THOSE_CONTEXT} {_THE_WORST_CONTEXT}"
                        if _THE_WORST_RE.search(question)
                        else (
                            f"{_OF_THOSE_CONTEXT} {_THE_BIGGEST_CONTEXT}"
                            if in_full.THE_MOST_ONE_RE.search(question)
                            else _OF_THOSE_CONTEXT
                        )
                    )
                    if _picks_from_its_answer(question, earlier)
                    else ""
                ),
                in_full.in_words(full),
                question_notes.cautions(full or question),
                question_notes.quiet_of_people(question, _quantity_before(earlier)),
                periods_in_words(question)
                or shifted_period(question, earlier)
                or the_same_period(question, full, earlier),
                _dates_named(full or question),
            )
            if x
        ),
        # "How long was it above 66 dB?" may repeat the 66 it is about.
        stated=" ".join(
            x
            for x in (
                suits,
                theirs,
                _places_of(earlier),
                _limits_of(earlier, messages),
                _just_answered(messages) if earlier else "",
                # Not the person's limit: what a lit room is taken to be, and it is said.
                (
                    str(question_notes.LIT_LUX)
                    if question_notes.asks_for_lit_and_empty(full or question)
                    else ""
                ),
            )
            if x
        ),
        time_limit_s=time_limit_s(),
        begin_with=known,
        **kwargs,
    )
    # The first question after a start is the one that reads the building's words.
    attempt = _whereabouts_of_a_person(full or question) or _nobody_says(question, attempt)
    if (attempt.get("kind") or {}).get("kind") == "needs_a_choice":
        # A reply that still fits several places leaves the question it replied to waiting.
        asked = f"{waiting} ({question})" if waiting else question
        attempt["focus"] = [{"tool": agent_loop.WAITING, "arguments": {"question": asked}}]
        if unsaid or points_at:
            attempt["personal"] = True  # the next person's "my office" is another place
            return attempt
    attempt["personal"] = bool(theirs or (suits and _ABOUT_THE_ASKER_RE.search(question or "")))
    return attempt


def _may_start_early(question: str, bus: Dict[str, Any]) -> bool:
    """Whether the words alone leave it open that this is a question for the loop."""
    from shared.config import settings

    if not (enabled() and getattr(settings, "AGENT_FIRST_EARLY", False)):
        return False
    if (bus.get("user_context") or {}).get("deliberate_pending"):
        return False  # the reply belongs to a question that is already open
    if _for_a_lane_that_makes_it(question):
        return False
    question = _as_it_begins(question)
    if _for_somebody_to_do(question) and not says_how_it_feels(question):
        # Its lane answers; a lookup beside the reading only makes both slower. "It feels stuffy
        # in here" is a complaint by its words and is answered by a reading.
        return False
    # A greeting or a "thanks" is not worth a model call; a short follow-up is, after a lookup.
    return len((question or "").split()) >= 4 or bool(bus.get(EARLIER_KEY))


#: An order by its first word.
_ORDERS_RE = re.compile(
    r"^\W*(?:please\s+)?(?:raise|lower|increase|decrease|reduce|turn|switch|set|adjust|open|close|"
    r"lock|unlock|start(?!\s+(?:with|from|at|by)\b)|stop|book|reserve|cancel|report|log|email|send|remind|"
    r"remember|forget)\b",
    re.IGNORECASE,
)


def _for_somebody_to_do(question: str) -> bool:
    """Whether the words order something, or report a fault, a hazard or a complaint."""
    from orchestrator.services.report_statement import (
        asks_for_somebody,
        wants_to_find_out,
    )
    from orchestrator.services.semantic_router import SemanticRouter

    if _WHO_TO_CONTACT_RE.search(question or "") and not _ORDERS_RE.match(question or ""):
        # "The lift is stuck, who should I call?" was filed or read as a list of sensors.
        return False
    if wants_to_find_out(question):
        return False  # "I want to find out if the heating is broken" says nothing is
    return bool(
        _ORDERS_RE.match(question or "")
        or asks_for_somebody(question)
        or SemanticRouter.is_control_command(question or "")
        or SemanticRouter.report_intake_intent(question or "")
        # "The lift is not working, is anything planned?" states a fault and then asks.
        or any(
            SemanticRouter.report_intake_intent(part)
            for part in re.split(r"[.,;!]\s+", question or "")[:-1]
        )
    )


def start_early(state: Any) -> bool:
    """Begin the attempt beside the reading of the question, when the words allow it."""
    from shared.config import settings

    bus = getattr(state, "intermediate_results", None) or {}
    question = question_of(state)
    key = str(getattr(state, "conversation_id", "") or "_")
    persona = str(getattr(state, "persona", "") or "")
    if (
        enabled()
        and getattr(settings, "AGENT_FIRST_EARLY", False)
        and _sure_to_be_refused(question, bus)
    ):
        # "Can you adjust the lighting?" waited nine seconds for its lane and twelve for this.
        drop_early(key)
        _BESIDE[key] = asyncio.ensure_future(_beside(question, bus, list(state.messages), persona))
        return False
    if not _may_start_early(question, bus):
        return False
    drop_early(key)
    _BEGUN[key] = time.monotonic()
    # Its own copy of the bus: the dialogue step is writing to the turn's while this runs.
    _EARLY[key] = asyncio.ensure_future(
        _attempt(
            question,
            dict(bus),
            list(state.messages),
            "asked beside the dialogue step",
            persona=persona,
        )
    )
    _COUNTS["started_early"] += 1
    return True


#: Something is asked, as against told: "It is freezing in Room 7.31" is a complaint, and the
#: temperature there is no answer to it. Only a question may be answered before it is classified.
_ASKS_RE = re.compile(
    r"\?\s*$|^\W*(?:(?:and|or|but|also|then|ok(?:ay)?|so|please|now)\W+)*(?:what|which|who|whose|"
    r"where|when|how|is|are|was|were|do|does|did|has|have|had|list|show|tell|give|find|compare|"
    r"count|name|check|look\s+up|same|the\s+same)\b",
    re.IGNORECASE,
)


#: Something is to be done, though it is put as a question: "Can someone fix the tap?" No routing
#: rule claims every one of these, and the classifier does, so they wait for it.
_WANTS_DONE_RE = re.compile(
    r"\b(?:can|could|may|might|would|will|shall)\s+(?:i|you|we|someone|somebody|anyone|they)\s+"
    r"(?:please\s+|also\s+|just\s+|kindly\s+)*(?!(?:please|also|just|kindly|tell|show|list|give|find|check|compare|"
    r"count|see|get|know|say|look|explain|name|have|identify|describe|help)\b)[a-z]+",
    re.IGNORECASE,
)


#: Asked where a place is, or to be shown one. The floor-plan lane answers a room with its plan,
#: and only the classifier tells a room from a facility here.
_SHOWS_A_PLACE_RE = re.compile(
    r"\bwhere(?:['’]s|\s+(?:is|are|am|can|do))\b|\b(?:locate|layout|map)\b|"
    r"\bshow\s+(?:me\s+)?(?:the\s+)?(?:\w+\s+)?floor\b|\bhow\s+(?:do|can)\s+i\s+(?:get|find)\b",
    re.IGNORECASE,
)


#: The last question put right: "I should have said Room 3.56, not that room".
_CORRECTS_RE = re.compile(
    r"\b(?:i\s+(?:meant?|should\s+have\s+said|was\s+asking)|not\s+(?:that|the|room)|instead|"
    r"rather\s+than|make\s+(?:that|it))\b",
    re.IGNORECASE,
)


def _names_the_place(state: Any, question: str) -> bool:
    """Whether this is the reply to "which room do you mean?": a few words, "it's the big lab"."""
    bus = getattr(state, "intermediate_results", None) or {}
    return bool(
        agent_loop.waiting_question(bus.get(EARLIER_KEY) or []) and len(question.split()) <= 8
    )


def _early_of(state: Any) -> Optional["asyncio.Task[Dict[str, Any]]"]:
    return _EARLY.get(str(getattr(state, "conversation_id", "") or "_"))


def may_answer_alone(state: Any) -> bool:
    """Whether the words allow the early attempt to answer with the question never classified.

    False with the setting off (``AGENT_FIRST_NO_WAIT``), with no attempt under way, and for a
    text that asks nothing, asks for something to be done, or asks where a place is. The routing
    rules decide the rest (``keeps_its_answer``).
    """
    from shared.config import settings

    if _early_of(state) is None or not getattr(settings, "AGENT_FIRST_NO_WAIT", False):
        return False
    question = question_of(state)
    asks = (
        _ASKS_RE.search(question)
        or (follows_its_own_answer(state) and _CORRECTS_RE.search(question))
        or _names_the_place(state, question)
    )
    return bool(asks) and not (
        _WANTS_DONE_RE.search(question) or _SHOWS_A_PLACE_RE.search(question)
    )


def _has_answer(early: Optional["asyncio.Task[Dict[str, Any]]"]) -> bool:
    if early is None or not early.done() or early.cancelled() or early.exception():
        return False
    attempt = early.result()
    kept = bool(attempt.get("accepted") and attempt.get("text"))
    _COUNTS["answered_before_reading"] += int(kept)
    return kept


def has_found(state: Any, lane: str) -> bool:
    """Whether an attempt that has ended answers this turn from something it found."""
    early = _early_of(state)
    if early is None or not early.done() or early.cancelled() or early.exception():
        return False
    attempt = early.result()
    found = any(s.get("status") == "ok" for s in attempt.get("steps") or ())
    if not (attempt.get("accepted") and attempt.get("text") and found):
        return False
    return keeps_its_answer(lane, question_of(state), getattr(state, "intermediate_results", {}))


async def answered_alone(state: Any) -> bool:
    """Whether the early attempt has an accepted answer within its head start.

    The classifier's prompt is long, and run beside the loop it made each of the loop's calls
    take 10 to 12 s instead of 4, for a reading that 15 turns of 15 did not use. So the loop has
    the model to itself for ``ALONE_S`` from its start; after that the two run side by side.

    When the loop is the one engine it has the model until it has ended: a question that no rule
    claims is the loop's whatever the classifier says, and 7 s of reading beside its last call
    were 7 s added to it.
    """
    early = _early_of(state)
    if early is None:
        return False
    begun = _BEGUN.get(str(getattr(state, "conversation_id", "") or "_"), 0.0)
    alone = time_limit_s() if one_engine.enabled() else ALONE_S
    await asyncio.wait({early}, timeout=max(0.0, alone - (time.monotonic() - begun)))
    return _has_answer(early)


async def answered_before(reading: "asyncio.Future[Any]", state: Any) -> bool:
    """Whether the early attempt has an accepted answer before the question is classified.

    Waits for whichever ends first and never longer: an attempt that ends without an answer
    leaves the classification to finish as it would have.
    """
    early = _early_of(state)
    if early is None:
        return False
    await asyncio.wait({early, reading}, return_when=asyncio.FIRST_COMPLETED)
    return not reading.done() and _has_answer(early)


async def settled(state: Any) -> None:
    """Wait until an attempt under way has ended; at once when there is none.

    For work nobody is waiting for. A served model shares its speed between the calls it is
    running: naming the conversation beside the first lookup made that lookup take twice as long.
    """
    early = _early_of(state)
    if early is not None:
        await asyncio.wait({early}, timeout=time_limit_s())


def follows_its_own_answer(state: Any) -> bool:
    """Whether the turn just before was answered by the loop, which then holds what it was about."""
    return bool((getattr(state, "intermediate_results", None) or {}).get(EARLIER_KEY))


def keeps_its_answer(lane: str, question: str, bus: Optional[Dict[str, Any]] = None) -> bool:
    """Whether the loop's answer stands when the routing rules leave the question in ``lane``."""
    kept = (
        lane in lanes()
        or (lane == "deliberate" and not _goes_on_from_the_weighing(question, bus or {}))
        or lane in ("recommend", "comfort_history")
        or _asks_what_changed(lane, question)
        or (lane == "control" and bool(_MAY_I_RE.match(question or "")))
        or _the_building_may_say(lane, question)
        or _asks_and_reports_nothing(lane, question)
        or _goes_on_from_its_answer(lane, question, bus or {})
        or _asks_of_the_whole_building(lane, question)
        or one_engine.takes(lane, question, bus)
    )
    _COUNTS["waited_for_the_reading"] += int(not kept)
    return kept


def keep_what_was_tried(state: Any) -> None:
    """Leave the next turn what this one was about, though the loop's answer is not the one sent.

    "What is the temperature in Room 2.97?" is refused by the check that a place exists, and
    "OK, Room 3.64 then" after it had lost the temperature: it was rewritten, classified and
    answered in 10 s in place of 3 (BUG-2213).
    """
    bus = getattr(state, "intermediate_results", None)
    if not enabled() or not isinstance(bus, dict):
        return
    early, tried = _early_of(state), None
    if early is not None and early.done() and not early.cancelled() and not early.exception():
        tried = early.result().get("focus")
    held = tried or bus.get(EARLIER_KEY)
    if held:
        bus[FOCUS_KEY] = held


def drop_early(conversation_id: Any) -> None:
    """Stop an attempt nobody will read. Safe to call when there is none."""
    key = str(conversation_id or "_")
    _BEGUN.pop(key, None)
    begun = _EARLY.pop(key, None)
    _COUNTS["dropped_unread"] += begun is not None
    for task in (begun, _BESIDE.pop(key, None)):
        if task is None:
            continue
        if not task.done():
            task.cancel()
        elif not task.cancelled():
            task.exception()  # read, so that a failed attempt is not reported as never retrieved


#: A lane has the floor plans' areas and the system's own state, and no lookup does.
_LANES_THAT_KNOW_MORE = frozenset({"spatial_query", "observability", "discovery"})
_A_SIZE_RE = re.compile(
    r"\b(?:areas?|sizes?|how\s+(?:big|large|wide|long|far)|square\s+met\w+|m2|dimensions?|widths?|"
    r"lengths?|heights?)\b",
    re.IGNORECASE,
)


def _says_what_it_looked_for(question: str, attempt: Dict[str, Any], lane: str) -> Dict[str, Any]:
    """The loop's own "it is not recorded", sent when several lookups found nothing.

    Handed on, "why does the third floor smell?" was answered by a list of CO2 sensors that
    might be the cause. Of 21 answers handed on in a day, the lane was right in one, after a
    minute or two. Only after two lookups about the building, with no figure unheld.
    """
    said = str(attempt.get("declined_with") or "")
    if lane in _GENERAL_LANES or _A_SIZE_RE.search(question or ""):
        return attempt
    if _wants_advice(lane, question):
        return attempt
    if not said or not lane or lane in _LANES_THAT_KNOW_MORE:
        return attempt
    if int((attempt.get("established") or {}).get("lookups_ran") or 0) < 2:
        return attempt
    why = "several lookups ran and none held the answer; what was looked for is said"
    _COUNTS["said_what_it_looked_for"] = _COUNTS.get("said_what_it_looked_for", 0) + 1
    return {
        **attempt,
        "accepted": True,
        "text": said,
        "reason": why,
        "kind": {"kind": "did_not_answer", "established": False, "why": why},
    }


async def run(
    question: str,
    bus: Dict[str, Any],
    messages: Sequence[Any],
    why: str,
    conversation_id: str = "",
    lane: str = "",
    **kwargs: Any,
) -> Dict[str, Any]:
    """Ask the loop and judge its answer. Never raises. Records the attempt and the focus."""
    _BEGUN.pop(str(conversation_id or "_"), None)
    begun = _EARLY.pop(str(conversation_id or "_"), None)
    if begun is not None:
        attempt = await begun
        attempt["started_early"] = True
    else:
        attempt = await _attempt(question, bus, messages, why, **kwargs)
    attempt = _found_by_the_search(question, attempt)
    attempt = _says_what_it_looked_for(question, attempt, lane)
    attempt = _only_from_the_building(question, attempt, lane)
    attempt = _left_to_general_knowledge(question, attempt, lane)
    bus[RESULT_KEY] = attempt
    if attempt.get("accepted") and attempt.get("focus"):
        bus[FOCUS_KEY] = attempt["focus"]
    if attempt.get("accepted") and attempt.get("personal"):
        bus[PERSONAL_KEY] = True
    _COUNTS["asked"] += 1
    _COUNTS["accepted" if attempt.get("accepted") else "handed_to_the_lane"] += 1
    logger.info(f"[first_attempt] {attempt.get('reason')} (since start {dict(_COUNTS)})")
    return attempt


def accepted(bus: Optional[Dict[str, Any]]) -> bool:
    """Whether this turn is answered by the loop."""
    held = (bus or {}).get(RESULT_KEY)
    return bool(isinstance(held, dict) and held.get("accepted") and held.get("text"))


_NOT_A_NAME_HERE_RE = re.compile(
    r"^['\u2018\u201c\"](?P<name>[^'\u2019\u201d\"]*\d)['\u2019\u201d\"]\s+does\s+not\s+exist"
)


async def with_the_nearest_rooms(refusal: str) -> str:
    """The refusal of a room number that nothing has, with the numbers nearest to it.

    "My office is 3.24" was told that 3.24 does not exist, and nothing else: somebody who misread
    the sign on a door is left with no way on.
    """
    said = _NOT_A_NAME_HERE_RE.match(refusal or "")
    if not said or not enabled():
        return refusal
    from .toolbox import Toolbox, _numbered_near

    try:
        book = await (await Toolbox.live())._map()
        near = _numbered_near(said.group("name"), [p.said for p in book.rooms_on(None)])
    except Exception as exc:  # the refusal stands without them
        logger.warning(f"[first_attempt] no nearest rooms: {type(exc).__name__}: {exc}")
        return refusal
    if not near:
        return refusal
    named = near[0] if len(near) == 1 else f"{', '.join(near[:-1])} and {near[-1]}"
    return (
        f"{refusal} The nearest room numbers recorded are {named}. If it is one of these, tell me "
        "which and I will look."
    )
