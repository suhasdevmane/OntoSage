# -*- coding: utf-8 -*-
"""Filing a report needs a STATEMENT: a thing, a place or a condition, said as fact.

The failure this prevents (hand read of tail F, 2026-09-19, SERIOUS). *"if the building are safe or
not"* was classified `safety_report` and the intake node FILED IT: a high-priority ticket
(REP-051956), "An administrator has been notified". Nobody had reported anything. The message names
no place, no hazard and no fault; it is a hedged question about whether the building is safe, and a
ticket for it sends someone to look for a problem that was never described — while the person who
asked receives a tracking number instead of an answer.

Two things had to be true for that to happen, and neither is a bug on its own:

* the classifier is allowed to guess `safety_report` (its examples are "the fire door is broken"), and
* the intake node files whatever it is handed unless the text is an information QUESTION — and
  "if the building are safe or not" has no question mark, no wh-word and no auxiliary opening.

So the gate is here, decided by shape and shared by both consumers (the routing contract, which sends
the message to a clarification, and the intake node, which refuses to file even if routing changes).

THE TEST IS ASYMMETRIC ON PURPOSE. A missed report of a real hazard costs more than a bogus ticket,
so nothing is blocked because it merely looks unlike a fault. A message is NOT a report only when ALL
of these hold:

1. it is HEDGED or asks a whole-building verdict ("if ...", "whether ...", "... or not", "is the
   building safe");
2. it states NO fault or hazard (no "broken", "leaking", "smoke", "flooded" ...);
3. it names NO place (no room, floor, zone or equipment id).

"The stairs are unsafe" states a hazard and a thing, and files. "Is the lift safe?" names a thing and
is answered rather than filed. "If the building are safe or not" is none of the three, and does not.

Pure and building-agnostic: English only, no building, room or register names.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence, Tuple

# ── 1. hedged, or a verdict on the whole building ───────────────────────────

_HEDGE_RE = re.compile(
    r"^\s*(?:if|whether|what\s+if|in\s+case|i\s+wonder|i\s+was\s+wondering|not\s+sure|"
    r"do\s+you\s+know\s+(?:if|whether)|can\s+you\s+(?:tell|say|check)\s+(?:me\s+)?(?:if|whether)|"
    r"tell\s+me\s+(?:if|whether)|let\s+me\s+know\s+(?:if|whether))\b"
    r"|\bor\s+not\b|\bwhether\b|\bif\s+(?:the|this|it|everything)\b[^?.!]{0,30}\b(?:safe|ok|okay|"
    r"fine|secure|dangerous|unsafe)\b",
    re.IGNORECASE,
)

#: A verdict on the WHOLE building, whatever the grammar: "is the building safe", "are we safe here",
#: "is it safe to be in". The subject must be the building or an equivalent, so "the stairs are
#: unsafe" (a statement about a thing) is not a verdict request.
_VERDICT_RE = re.compile(
    r"\b(?:is|are|be|was)\s+(?:the\s+|this\s+|our\s+)?(?:building|site|campus|place|premises|"
    r"everything|it|we|everyone|everybody)\b[^?.!]{0,20}\b(?:safe|unsafe|dangerous|secure|ok|okay|"
    r"fine|risky|hazardous|habitable)\b"
    # the subject FIRST, as people write it ("the building are safe or not")
    r"|\b(?:the\s+|this\s+|our\s+)?(?:building|site|campus|premises)\s+(?:is|are|was)\s+"
    r"(?:\w+\s+)?(?:safe|unsafe|dangerous|secure|ok|okay|fine|risky|hazardous|habitable)\b"
    r"|\bsafe\s+(?:to\s+(?:be|stay|work|enter|use)|in\s+(?:here|the\s+building))\b",
    re.IGNORECASE,
)

# ── 2. a fault or a hazard, stated ──────────────────────────────────────────

_FAULT_OR_HAZARD_RE = re.compile(
    r"\b(?:broken|breaks?|leak\w*|flood\w*|burst|smok\w+|fire|gas|fumes?|sparks?|sparking|"
    r"exposed\s+wires?|electrocut\w*|shock\w*|spill\w*|collaps\w*|crack(?:ed|s)?|smash\w*|"
    r"shatter\w*|trapped|stuck|jammed|blocked|obstruct\w*|slip\w*|tripp?\w*|fell|fallen|"
    r"injur\w*|hurt|bleed\w*|unconscious|faint\w*|intruder|threat\w*|suspicious|smell\w*|"
    r"stink\w*|mou?ld|asbestos|rats?|mice|pests?|infest\w*|"
    r"not\s+working|out\s+of\s+order|no\s+(?:power|heat|heating|water|light|lights|hot\s+water)|"
    r"won'?t\s+(?:open|close|turn|start|work)|doesn'?t\s+work|isn'?t\s+working|failed|failing|"
    r"freezing|boiling|overheat\w*|noisy|loud)\b",
    re.IGNORECASE,
)

# ── 3. a place or a thing ───────────────────────────────────────────────────

_PLACE_RE = re.compile(
    r"\b(?:room|rm|floor|level|zone|storey|wing|block|stair(?:s|case)?|lift|elevator|corridor|"
    r"toilet|lobby|atrium|kitchen|car\s+park|entrance|exit|door|window|roof|basement|lab|office|"
    r"area|space)s?\b"
    r"\s*[\d.]*|\b\d{1,2}\.\d{1,3}\b",
    re.IGNORECASE,
)

_WH_RE = re.compile(r"\b(?:what|which|who|whom|whose|where|when|how|why)\b", re.IGNORECASE)


def _is_information_question(message: str) -> bool:
    """True when the message asks something: a question mark or a wh-word."""
    return "?" in message or bool(_WH_RE.search(message))


_SAFETY_WORD_RE = re.compile(
    r"\b(?:safe|safety|unsafe|dangerous|secure|security|hazard\w*)\b", re.I
)


def is_hedged_or_verdict(message: str) -> bool:
    """True for a hedged message or a request for a verdict on the whole building."""
    m = message or ""
    return bool(_HEDGE_RE.search(m) or _VERDICT_RE.search(m))


def states_a_fault_or_hazard(message: str) -> bool:
    """True when the message says something IS wrong: a fault or a hazard word."""
    return bool(_FAULT_OR_HAZARD_RE.search(message or ""))


def names_a_place_or_thing(message: str) -> bool:
    """True when the message names a room, a floor, or a piece of the building."""
    return bool(_PLACE_RE.search(message or ""))


def is_not_a_report(message: str) -> bool:
    """True when a message is hedged or a verdict request and reports nothing at all.

    ALL of: hedged (or a whole-building verdict), no fault or hazard stated, no place or thing named.
    Anything else keeps whatever lane it had — including being filed, which is the safe direction.
    """
    m = (message or "").strip()
    if not m:
        return False
    hedged = bool(_HEDGE_RE.search(m))
    verdict = bool(_VERDICT_RE.search(m))
    if not (hedged or verdict):
        return False
    # "If we host the conference here, can the building cope?" is hedged and is a QUESTION with a
    # question of its own to answer; only a bare hedge or a bare verdict is nothing at all.
    if not verdict and _is_information_question(m):
        return False
    if verdict and _WH_RE.search(m):
        return False
    return not (states_a_fault_or_hazard(m) or names_a_place_or_thing(m))


#: Someone asked for something to be DONE: a request to fix, send or check is a report even when it
#: is phrased as a question ("can someone fix the projector?").
_REQUEST_VERB_RE = re.compile(
    r"\b(?:fix|repair|replace|clean|clear|send|come|attend|sort|look\s+at|deal\s+with|reset|"
    r"restart|please|urgent\w*|asap)\b",
    re.IGNORECASE,
)

_QUESTION_OPENER_RE = re.compile(
    r"^\s*(?:is|are|was|were|do|does|did|can|could|will|would|should|has|have|had|which|what|"
    r"who|whom|where|when|why|how|any|are\s+there|is\s+there)\b",
    re.IGNORECASE,
)


def is_question_not_a_fault(message: str) -> bool:
    """True for an INTERROGATIVE that states no fault, names no place and asks for no action.

    A long question asking whether each piece of test equipment is correctly ranged and in
    calibration was filed as a maintenance request (REP-8AC1A1). It asks; it reports nothing. The same three-part test as :func:`is_not_a_report`,
    asymmetric for the same reason: a fault word, a place or a request verb keeps whatever lane
    it had, including being filed.
    """
    m = (message or "").strip()
    if not m:
        return False
    if not ("?" in m or _QUESTION_OPENER_RE.search(m)):
        return False
    return not (
        states_a_fault_or_hazard(m) or names_a_place_or_thing(m) or _REQUEST_VERB_RE.search(m)
    )


#: What only leads up to a question: "Start with the oldest.", "OK, thanks.", "I'll take that one."
_LEADS_UP_RE = re.compile(
    # An acknowledgement on its own: "right, the tap drips in 3.02" says more than "right".
    r"^\W*(?:(?:ok(?:ay)?|right|thanks?|thank\s+you|great|fine|good|cool|yes|no|sure)\b(?:\W+\w+){0,2}\W*$|"
    r"(?:(?:ok(?:ay)?|right|so|and)\W+)?(?:start|begin|let'?s|let\s+me|take|go|first|next|"
    r"i(?:'|\u2019)?ll|i\s+will|i(?:'|\u2019)?m\s+(?:going|about|starting))\b)|"
    # Who asks and why they came: "I am here to service the lift, what is its history?" (BUG-2452).
    # Nothing else is said in it: "I'm here, the tap drips, who do I tell?" tells of a fault.
    r"(?:i(?:\s*['\u2019]?\s*|\s+a)m\s+(?:here|new|visiting|meeting|an?|the)|"
    r"i(?:['\u2019]ve|\s+have)\s+(?:just\s+|only\s+)?(?:joined|started|arrived|taken\s+over))\b"
    r"(?:(?!\s+(?:and|but)\s|[,;]).)*$",
    re.IGNORECASE,
)


#: Where a way into a question ends: at its full stop, or at the comma before the question's word.
_A_WAY_IN_ENDS_RE = re.compile(
    r"(?<=[.!?])\s+|,\s+(?=(?:what|when|where|which|who|whom|whose|why|how|is|are|was|were|has|have|"
    r"do|does|did)(?:\b|['\u2019]))",
    re.IGNORECASE,
)


def leads_up_to_a_question(message: str) -> bool:
    """True for a message whose last sentence asks and whose others say nothing is wrong.

    "Start with the oldest. What's wrong there?", after a list of jobs, was filed as a repair of its
    own (BUG-2362): the test of a question reads how the whole message begins. A sentence before the
    question that is anything but a way into it leaves the message as it was, and it may be filed.
    """
    said = [s for s in _A_WAY_IN_ENDS_RE.split((message or "").strip()) if s]
    if len(said) < 2 or not said[-1].endswith("?"):
        return False
    if any(not _LEADS_UP_RE.match(s) or says_something_is_wrong(s) for s in said[:-1]):
        return False
    from orchestrator.services.semantic_router import SemanticRouter

    return SemanticRouter.is_information_question(said[-1])


#: "Can you check the security logs for that window?": what is recorded is to be looked at, and
#: nothing is to be mended. It was filed as a maintenance request, for a floor.
_LOOK_IT_UP_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|and|so|then|now|well|please|just|(?:can|could|would|will)\s+you|"
    r"i(?:'d|\s+would)\s+like\s+(?:you\s+)?to|i\s+(?:want|need)\s+(?:you\s+)?to)\W+)*"
    r"(?:check|look\s+(?:at|in|into|through|up)|see|search|pull\s+up|show\s+me|read|open|go\s+through|"
    r"review|consult)\s+(?:in\s+|through\s+)?(?:(?:the|your|its|our|any|all|those|these|that)\s+)?"
    r"(?:[\w-]+\s+){0,3}?(?:logs?|records?|registers?|history|data|database|readings?|schedules?|"
    r"calendar|timetable|bookings?|figures|documents?|files)\b"
    r"(?!\s+(?:port|point|socket|cable|cabinet|cupboard|room|store|centre|center|line|jack)s?\b)",
    re.IGNORECASE,
)


#: "I need to determine whether the kitchen is closed in the afternoons": a question said as a
#: statement. It has no word that opens a question where one is looked for.
_FIND_OUT_RE = re.compile(
    r"^\W*(?:(?:hi|hello|hey|ok(?:ay)?|and|so|then|now|well|please|sorry|also)\W+)*"
    r"(?:i|we)(?:\s+(?:am|are|was|were)|['\u2019](?:m|re|d))?(?:\s+(?:just|also|really|only|would|still))*\s+"
    r"(?:(?:need|want|like|have|trying|try|hoping|looking)\s+to\s+(?:be\s+able\s+to\s+)?"
    r"(?:know|determine|find\s+out|check|see|understand|work\s+out|learn|confirm|figure\s+out|"
    r"establish|verify|ask|be\s+sure)|wondering|wonder|curious|unsure|not\s+sure)\b"
    r"[^.?!]{0,30}?\b(?:if|whether|how|when|where|what|which|who|why)\b",
    re.IGNORECASE,
)
#: "I was wondering if somebody could fix the tap" asks for the repair.
_SOMEBODY_COULD_RE = re.compile(
    r"\b(?:some(?:one|body)|any(?:one|body)|you|they|maintenance|the\s+team)\s+(?:could|can|would|will|"
    r"might)\b|\b(?:could|can)\s+(?:be|get)\s+(?:fixed|repaired|replaced|cleaned|mended)\b",
    re.IGNORECASE,
)


def wants_to_find_out(message: str) -> bool:
    """Whether a message says what somebody wants to know, and asks for nothing to be put right."""
    said = (message or "").strip()
    if not _FIND_OUT_RE.match(said) or _SOMEBODY_COULD_RE.search(said):
        return False
    # "I need to know when it will be mended. The tap is leaking badly." tells of a leak as well.
    others = [s for s in re.split(r"(?<=[.!?;])\s+", said)[1:] if s.strip()]
    return not any(says_something_is_wrong(s) or states_a_fault_or_hazard(s) for s in others)


def asks_to_look_it_up(message: str) -> bool:
    """Whether a message asks for a look at what is recorded, and tells of nothing wrong."""
    said = (message or "").strip()
    return bool(_LOOK_IT_UP_RE.match(said)) and not (
        states_a_fault_or_hazard(said) or _TROUBLE_RE.search(said)
    )


# ── 4. an order to log something ────────────────────────────────────────────

#: "Log a fault for it then", "can you report this for me", "file a complaint about the noise".
#: Not "can I report a fault?", which asks, and not "report on energy", which wants a document.
_ORDER_TO_LOG_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|and|so|then|now|please|yes|just|(?:can|could|would|will)\s+you|"
    r"i(?:'d|\s+would)?\s+(?:want|need|like)\s+(?:you\s+)?to|i\s+want\s+to)\W+)*"
    r"(?:(?:log|raise|file|open|submit|lodge|report|record|put\s+in)\s+(?:an?\s+|another\s+)?(?:new\s+)?"
    r"(?P<what>fault|ticket|issue|job|problem|defect|complaint|incident|work\s+order|"
    r"(?:maintenance|repair)\s+request)\b"
    r"|(?:log|file|submit|lodge|report|record)\s+(?:it|this|that|them)\b"
    r"(?=\W*(?:$|then\b|for\s+me\b|please\b|now\b|to\s|as\s)))",
    re.IGNORECASE,
)
#: What an order says besides what is wrong.
_ORDER_FILLING_RE = re.compile(
    r"\b(?:a|an|the|as|it|this|that|them|there|here|then|please|now|for|about|in|on|at|with|to|of|me|my|"
    r"us|so|same|one|again|team|estates|facilities|maintenance|fault|ticket|issue|job|problem|"
    r"defect|complaint|incident|request|work|order|floor|room|zone|lab|office)\b|[\W\d_]+",
    re.IGNORECASE,
)


#: "For the coldest room", "in that lab": where, and not what is wrong there.
_ORDER_WHERE_RE = re.compile(
    r"\b(?:for|in|on|at|about|with)\s+(?:(?:the|that|this|an?)\s+)?(?:[\w-]+\s+){0,2}?(?:room|floor|zone|"
    r"lab|office|building|lift|area|space|corridor)\b(?!\s+[a-z])",
    re.IGNORECASE,
)


def order_to_log(message: str) -> str:
    """The kind of report an order asks to have logged ("maintenance", "complaint"), or ""."""
    found = _ORDER_TO_LOG_RE.match(message or "")
    if not found:
        return ""
    return "complaint" if (found.group("what") or "").lower() == "complaint" else "maintenance"


def orders_and_says_nothing(message: str) -> bool:
    """Whether an order to log a report leaves out what is wrong.

    "Log a fault for it then" was looked for in five registers and answered "I cannot log a
    fault". Filed as it stands, it would send somebody to look for a fault nobody described.
    """
    found = _ORDER_TO_LOG_RE.match(message or "")
    if not found or states_a_fault_or_hazard(message):
        return False
    rest = _ORDER_WHERE_RE.sub(" ", message[found.end() :])
    return not _ORDER_FILLING_RE.sub(" ", rest).split()


# ── 5. an order that rests on what was said before ──────────────────────────

#: "OK, can someone come and have a look?", "send somebody up", "can you get that fixed?"
_FOR_SOMEBODY_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|and|so|then|well|right|now|please|yes)\W+)*(?:"
    r"(?:can|could|will|would)\s+(?:someone|somebody|anyone|anybody|they|the\s+team|estates|facilities)"
    r"\s+(?:please\s+|just\s+)?(?:(?:come|pop|go)\b[\w\s]{0,40}|(?:have|take)\s+a\s+look\b"
    r"(?:\s+(?:at\s+)?(?:it|this|that|them))?|(?:fix|check|repair|sort(?:\s+out)?|see\s+to|look\s+(?:at|into)|"
    r"deal\s+with)\s+(?:it|this|that|them)(?:\s+out)?)"
    r"|(?:(?:can|could|will|would)\s+you\s+)?(?:please\s+)?(?:send\s+(?:someone|somebody|an?\s+engineer)\b"
    r"[\w\s]{0,30}|(?:get|have)\s+(?:it|this|that|them)\s+(?:fixed|sorted|repaired|looked\s+at|checked|"
    r"seen\s+to))"
    r"|(?:(?:can|could|will|would)\s+you\s+|i\s+need\s+you\s+to\s+)?(?:please\s+)?(?:(?:call|ring|phone|get|"
    r"fetch|contact|send|ask|order)\s+(?:for\s+)?(?:me\s+|us\s+)?|(?:i|we)\s+need\s+(?=an?\s))"
    r"(?:an?\s+|the\s+|some\s+)?(?:repair\s*(?:man|men|person|people|er|guy)|handyman|plumber|"
    r"electrician|engineer|technician|maintenance(?:\s+(?:man|team|person|guy|crew))?|caretaker|"
    r"janitor|locksmith)s?(?:\s+(?:to\s+come|out|over|round|up|down|in|here))*"
    r")(?:\s+(?:please|then|now|today|soon|for\s+me))*\W*$",
    re.IGNORECASE,
)
#: What people say of a thing that is not as it should be, beside the words for faults.
_TROUBLE_RE = re.compile(
    r"\bkeeps?\s+(?:on\s+)?\w+ing\b"
    r"|\b(?:too|really|very|so|(?:a\s+)?bit|quite)\s+(?:hot|cold|warm|chilly|stuffy|noisy|loud|dark|bright|"
    r"damp|dirty|smelly|draughty|humid|dry)\b"
    r"|\b(?:damp|dirty|filthy|stuffy|draughty|mouldy|flickering|overflowing|unusable)\b"
    r"|\b(?:is|are|it's|has\s+gone|have\s+gone|went)\s+(?:down|dead|off|missing|loose|empty)\b"
    r"|\bout\s+of\s+(?:action|use|service|order)\b"
    r"|\b(?:not|never|n't)\s+(?:been\s+|be\s+)?(?:work|clean|empt|clos|open|lock|flush|cool|heat|charg|connect)\w*"
    r"|\bcan(?:no|'|\u2019)t\s+(?:connect|open|close|lock|hear|see|log|print)\b",
    re.IGNORECASE,
)
_REPORT_ID_RE = re.compile(r"\bREP-[A-Z0-9]{6}\b")
#: Messages gone back over for what was said to be wrong.
_LOOK_BACK = 12


def asks_for_somebody(message: str) -> bool:
    """Whether a message only asks that somebody comes or puts it right, and not what."""
    return bool(_FOR_SOMEBODY_RE.match(message or ""))


def whom_to_send_for() -> str:
    """The reply to a request for a repairer that does not say what is broken."""
    said = NOTHING_SAID_REPLY.replace("I can record that for", "I can record a fault for", 1)
    return f"I can't telephone anyone. {said}"


def says_something_is_wrong(message: str) -> bool:
    """Whether a message tells of something that is not as it should be, and asks nothing."""
    said = (message or "").strip()
    if not said or "?" in said or _QUESTION_OPENER_RE.search(said):
        return False
    return states_a_fault_or_hazard(said) or bool(_TROUBLE_RE.search(said))


def order_in_full(latest: str, before: Sequence[Tuple[str, str]]) -> Optional[str]:
    """An order that leaves out what is wrong, with what the person said of it, or None.

    "The wifi keeps dropping on four", and three turns later "can you report it for me", was
    answered "What is wrong, and where is it?". "Can someone come and have a look?", after a
    complaint that had been logged, was told about a leak alarm of August (BUG-2154).

    ``before`` is the conversation up to this message, as (role, text). What was logged since it
    was said is not logged a second time: the person is told how that report stands.
    """
    if not (orders_and_says_nothing(latest) or asks_for_somebody(latest)):
        return None
    turns = list(before)[-_LOOK_BACK:]
    for i in range(len(turns) - 1, -1, -1):
        role, text = turns[i]
        if role != "user" or not says_something_is_wrong(text):
            continue
        logged = [
            r for who, said in turns[i:] if who != "user" for r in _REPORT_ID_RE.findall(said)
        ]
        if logged:
            return f"What is the status of {logged[0]}?"
        from orchestrator.services.referent_resolver import floor_in_short

        floor = floor_in_short(text)
        where = f" (floor {floor})" if floor is not None else ""
        return f"Log a fault: {text.strip().rstrip('.!')}{where}"
    return None


NOTHING_SAID_REPLY = (
    "I can record that for the building team. **What is wrong, and where is it?** One sentence is "
    "enough, for example *the radiator in the meeting room on floor 3 is cold*. Nothing has been "
    "filed yet; you will get a reference number when it is."
)


QUESTION_REPLY = (
    "**I read that as a question, so nothing has been filed.** If something is broken or unsafe, "
    "tell me what it is and where and I will log it; otherwise ask again as a question about the "
    "building's records, equipment or readings."
)


#: "Is it OK if I bring pizza to our meeting?" asks what is allowed, and no verdict on a building.
_MAY_IT_BE_DONE_RE = re.compile(
    r"\bis\s+it\s+(?:ok(?:ay)?|all\s*right|alright|fine|allowed|permitted|possible)\s+"
    r"(?:if\b|for\s+(?:me|us|them|visitors?|guests?|somebody|someone|an?)\b|to\s+(?!be\b))",
    re.IGNORECASE,
)


def is_building_verdict_request(message: str) -> bool:
    """True for "is the building safe?" and its variants, naming no fault, hazard or place.

    Narrower than :func:`is_not_a_report` on purpose: a message that is merely HEDGED ("whether CO2
    is high") is a data question whichever way it is phrased. Only a verdict on the whole building is
    a request no lane can answer as asked — the records show checks and equipment, never "safe".
    """
    m = (message or "").strip()
    if not m or not _VERDICT_RE.search(m) or _WH_RE.search(m) or _MAY_IT_BE_DONE_RE.search(m):
        return False
    return not (states_a_fault_or_hazard(m) or names_a_place_or_thing(m))


def is_safety_ask(message: str) -> bool:
    """True when the message is about safety in general."""
    return bool(_SAFETY_WORD_RE.search(message or ""))


SAFETY_REPLY = (
    "**I can't certify a building as safe, and nothing has been filed** — no report was made, "
    "because nothing was described. What the records CAN show is whether safety checks are overdue "
    "and whether fire-safety equipment is defective. Try *which compliance checks are overdue?* or "
    "*which fire safety assets are defective?* — or, if you have seen a specific hazard, tell me "
    "what it is and where, and I will file it."
)

GENERIC_REPLY = (
    "**Nothing has been filed** — I need to know what is wrong and where. Tell me the fault and the "
    "room, floor or equipment and I will log it, or ask me a question about the building instead."
)


def reply_for(message: str) -> str:
    """What to say to a message that is not a report: an honest answer, never a tracking number."""
    return SAFETY_REPLY if is_safety_ask(message) else GENERIC_REPLY


def clarification_for(message: str) -> Optional[str]:
    """The clarification text when ``message`` is not a report, else None."""
    if orders_and_says_nothing(message):
        return NOTHING_SAID_REPLY
    return reply_for(message) if is_not_a_report(message) else None
