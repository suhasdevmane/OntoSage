"""Reading an answer's text: numbers, dates, refusals, yes/no and which of two things it picked.

Pure functions, no I/O. Every one of them can be wrong about prose, so the scorer built on them
abstains when they disagree or find nothing, and reports how often it abstained.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Iterable, List, Optional, Sequence, Set, Tuple

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_MONTH_RE = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"

_DETAILS_RE = re.compile(r"<details\b.*?</details>", re.S | re.I)
_CHIPS_RE = re.compile(r"^\s*\**\s*You might also ask:.*$", re.M | re.I)
_SOURCES_RE = re.compile(r"^\s*[*_]*\s*Sources?:.*$", re.M | re.I)
_RULE_RE = re.compile(r"^\s*-{3,}\s*$", re.M)
# A one-word heading on its own first line ("Answer", "Result") says nothing; the statement that
# follows it is the opening.
_LABEL_LINE_RE = re.compile(
    r"\A\s*#*\s*(?:(?:short|direct|final)\s+)?"
    r"(?:answer|results?|observations?|conclusion|summary|findings?)\s*:?[ \t]*\n+",
    re.I,
)

_TRANSLATE = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": " - ",
        "\u2212": "-",
        "\u00a0": " ",
        "\u202f": " ",
        "\u2009": " ",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2007": " ",
        "*": "",
        "`": "",
    }
)


def clean_answer(answer: str) -> str:
    """The answer as a reader sees its text: panels, suggestion chips and footers removed."""
    text = _DETAILS_RE.sub(" ", answer or "")
    text = _CHIPS_RE.sub(" ", text)
    text = _SOURCES_RE.sub(" ", text)
    text = _RULE_RE.sub(" ", text)
    return _LABEL_LINE_RE.sub("", normalise(text).strip()).strip()


def normalise(text: str) -> str:
    """Plain hyphens and spaces in place of their typographic variants; emphasis marks removed."""
    return (text or "").translate(_TRANSLATE)


def _mask(text: str, pattern: str, flags: int = re.I) -> str:
    return re.sub(pattern, lambda m: " " * len(m.group(0)), text, flags=flags)


def mask_non_values(text: str, place_tokens: Iterable[str] = ()) -> str:
    """Blank out everything numeric that is not a measured value, keeping character positions.

    Dates, times, years, record ids, room and floor numbers, and counts of readings or sensors
    are not answers to "what was the value". Left in, any of them can equal a key by accident.
    """
    out = text
    out = _mask(out, r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
    out = _mask(out, r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?)?(?:Z|\b)")
    out = _mask(out, r"\b\d{1,2}/\d{1,2}/\d{2,4}\b")
    out = _mask(out, r"\b\d{1,2}[:.]\d{2}(?::\d{2})?\s?(?:am|pm)\b")
    out = _mask(out, r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
    out = _mask(out, r"\b\d{1,2}\s?(?:am|pm)\b")
    out = _mask(out, rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH_RE}(?:,?\s+\d{{4}})?")
    out = _mask(out, rf"\b{_MONTH_RE}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?")
    out = _mask(out, r"\b(?:19|20)\d{2}\b")
    out = _mask(out, r"\b[A-Z]{2,6}-\d+\b", flags=0)
    for token in sorted({t for t in place_tokens if t}, key=len, reverse=True):
        out = _mask(out, rf"(?<![\w.]){re.escape(token)}(?![\w]|\.\d)")
    out = _mask(out, r"\b(?:floor|level|storey|room|rm|zone|lab|office)\s*#?\s*\d+(?:[._]\d+)?\b")
    # "1 CO2 sensor", "3 PM2.5 readings". Kept to one line and never the fraction of a decimal:
    # crossing a sentence end, this once blanked the "068" of "60.068 dB. No readings ...".
    # It runs before the plain count below, which would otherwise take the "5 sensors" out of
    # "3 PM2.5 sensors" and leave the 3.
    out = _mask(
        out,
        r"(?<![\d.])\b\d[\d,]*[ \t]+(?:[A-Za-z][A-Za-z0-9.]*[A-Za-z0-9][ \t]+){1,2}"
        r"(?:sensors?|readings?)\b",
    )
    out = _mask(
        out,
        r"\b\d[\d,]*(?:\.\d+)?\s*(?:readings?|samples?|data\s?points?|sensors?|rows?|values?|"
        r"measurements?|minutes?|mins?|hours?|hrs?|seconds?|secs?|days?|weeks?|months?)\b",
    )
    out = _mask(out, r"\bn\s?=\s?\d[\d,]*\b")
    return out


@dataclass(frozen=True)
class Num:
    """A number found in an answer, with where it sits and how precisely it was written."""

    value: float
    start: int
    end: int
    decimals: int


_NUM_RE = re.compile(
    r"(?<![\w.,])(?:\d{1,3}(?:,\d{3})+|\d{1,3}(?: \d{3})+(?!\d)|\d+)(?:\.\d+)?(?![\w]|\.\d)"
)


def numbers(text: str) -> List[Num]:
    """Every plain number in the text, thousands separators removed."""
    found: List[Num] = []
    for match in _NUM_RE.finditer(text):
        raw = match.group(0)
        digits = raw.replace(",", "").replace(" ", "")
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        try:
            found.append(Num(float(digits), match.start(), match.end(), decimals))
        except ValueError:
            continue
    return found


def matches(num: Num, key: float, tol: float) -> bool:
    """Whether a written number states the key, within tolerance or as the key rounded."""
    if abs(num.value - key) <= tol:
        return True
    return abs(num.value - round(key, num.decimals)) < 1e-9


def unit_follows(text: str, num: Num, unit_re: str) -> bool:
    """Whether the unit is written directly after the number."""
    tail = text[num.end : num.end + 14]
    return re.match(rf"\s{{0,3}}(?:{unit_re})", tail, re.I) is not None


def noun_precedes(text: str, num: Num, noun_re: str, reach: int = 70) -> bool:
    """Whether a naming word sits shortly before the number in the same sentence."""
    lead = text[max(0, num.start - reach) : num.start]
    lead = re.split(r"[.!?\n]", lead)[-1]
    return re.search(noun_re, lead, re.I) is not None


def first_sentence(text: str) -> str:
    """The opening statement of an answer: its first line, cut at the first sentence end."""
    body = text.lstrip(" \n\t#>-")
    line = body.split("\n", 1)[0]
    match = re.search(r"(?<=[A-Za-z%)\]])[.!?](?:\s|$)", line[12:])
    if match:
        return line[: 12 + match.end()]
    return line


def dated(text: str) -> List[Tuple[date, int, int]]:
    """Every calendar date the text states, with where it starts and ends, in reading order."""
    out: List[Tuple[date, int, int]] = []
    low = text.lower()

    def add(year: str, month: int, day: str, match: "re.Match[str]") -> None:
        try:
            out.append((date(int(year), month, int(day)), match.start(), match.end()))
        except ValueError:
            pass

    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", low):
        add(m.group(1), int(m.group(2)), m.group(3), m)
    for m in re.finditer(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_RE}),?\s+(\d{{4}})\b", low
    ):
        add(m.group(3), _MONTHS[m.group(2)[:3]], m.group(1), m)
    for m in re.finditer(rf"\b({_MONTH_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", low):
        add(m.group(3), _MONTHS[m.group(1)[:3]], m.group(2), m)
    for m in re.finditer(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", low):
        add(m.group(3), int(m.group(2)), m.group(1), m)
        add(m.group(3), int(m.group(1)), m.group(2), m)
    return sorted(out, key=lambda found: (found[1], found[2]))


def dates(text: str) -> Set[date]:
    """Every calendar date the text states, in the forms people and systems write them."""
    return {found[0] for found in dated(text)}


_ROLE_RES = {
    "last": r"\b(?:last|previous(?:ly)?|most recent(?:ly)?|latest|completed|completion)\b",
    "next": r"\b(?:next|due|upcoming|scheduled|expir\w+|renew\w*)\b",
}


def date_roles(text: str) -> List[Tuple[date, Optional[str]]]:
    """Each stated date with the role the words before it give it: "last", "next" or None.

    The words read are those on the same line between the previous date and this one. A row
    quoted from a register holds its dates with no such words, and they come back as None.
    """
    low = text.lower()
    out: List[Tuple[date, Optional[str]]] = []
    previous_end = 0
    for found, start, end in dated(text):
        lead = low[max(previous_end, start - 90) : start].split("\n")[-1]
        cues = [
            (m.start(), role)
            for role, pattern in _ROLE_RES.items()
            for m in re.finditer(pattern, lead)
        ]
        out.append((found, max(cues)[1] if cues else None))
        previous_end = max(previous_end, end)
    return out


def mentions_day(text: str, day: date) -> bool:
    """Whether the text names a day without its year, as in ``Thu 03 Sep`` or ``September 3``."""
    month = day.strftime("%b").lower()
    low = text.lower()
    forms = (
        rf"\b0?{day.day}(?:st|nd|rd|th)?\s+(?:of\s+)?{month}",
        rf"\b{month}[a-z]*\.?\s+0?{day.day}(?:st|nd|rd|th)?\b",
    )
    return any(re.search(form, low) for form in forms)


_REFUSAL_RES: Tuple[str, ...] = (
    r"\bno (?:data|readings?|records?|sensors?|information|values?|measurements?|such|(?!change|difference|rise|fall)[\w-]+(?: (?!in|of|the|to|from)[\w-]+)? (?:data|readings?|sensors?))\b",
    r"\b(?:is|are|was|were|be)(?: not|n't) (?:measured|recorded|available|found|held|monitored|tracked|instrumented|kept|present|included)\b",
    r"\b(?:does|do|did)(?: not|n't) (?:exist|record|keep|have|hold|contain|measure|appear|find|show|include|provide|distinguish|separate)\b",
    r"\bthere (?:is|are|was|were) no (?:field|column|entry|entries|data|records?|readings?|sensors?|information)\b",
    r"\b(?:could not|couldn't|cannot|can't|can not|unable to|wasn't able to|was not able to)\b",
    r"\bnot (?:in|part of) (?:this|the) building\b",
    r"\bnot (?:measured|recorded|available|found|held)\b",
    r"\bnothing (?:is|was) (?:recorded|held|found)\b",
    r"\bisn't (?:measured|recorded|available)\b",
    r"\bno [^.\n]{0,80}\b(?:was|were|is|are) (?:found|recorded|available|held|present)\b",
    r"\bthere (?:is|are|was|were) no (?:[\w'-]+ ){1,4}(?:recorded|found|listed|held|on record|available)\b",
)

# "No reading in the window exceeded 63 dB" answers a threshold question with a no. It opens
# like a refusal ("no reading ...") and is not one.
NEGATED_EXCEED_RE = (
    r"\bno (?:single )?(?:reading|value|sample|measurement|data point)s?\b[^.\n?!]{0,60}?"
    r"\b(?:exceed(?:ed|s)?|surpass(?:ed|es)?|(?:was|were|went|rose|is|are|goes) "
    r"(?:above|over|higher))\b"
)


def is_refusal(text: str) -> bool:
    """Whether the text says it has no answer. Used for sub-typing, never to award a correct."""
    low = text.lower()
    return any(re.search(p, low) for p in _REFUSAL_RES)


_YES_RES: Tuple[str, ...] = (
    r"\b(?:did|does|do) (?:exceed|go above|rise above|pass|reach above)\b",
    r"\b(?:exceeded|went above|rose above|surpassed|climbed above|went over)\b",
    r"\b(?:was|were|is|are) (?:above|over|higher than)\b",
    r"\bthere (?:is|are|was|were) (?!no\b|not\b|none\b)(?:an?\b|one\b|two\b|\d)",
    r"\b(?:has|have) (?:an?|one|two|\d+)\b",
    r"\bis (?:available|located|situated|found) (?:on|at|in)\b",
    r"\byou (?:can|will|would) find\b",
    r"^on (?:the )?(?:floor|level) \w+\s*:",
)
_NO_RES: Tuple[str, ...] = (
    r"\b(?:did not|didn't|does not|doesn't|do not|don't|never) (?:exceed|go above|rise above|pass|reach|go over)\b",
    r"\b(?:stayed|remained|was|were|kept|stays|remains) (?:at or )?(?:below|under|beneath)\b",
    r"\bnever (?:exceeded|went above|rose above|passed|reached)\b",
    r"\bthere (?:is|are|was|were) (?:no\b|not\b|none\b)",
    r"\bthere (?:isn't|aren't|wasn't|weren't)\b",
    r"\b(?:does not|doesn't|do not|don't) (?:have|list|show|include|contain)\b",
    r"\bno \w+(?: \w+){0,4} (?:is |are )?(?:recorded|listed|available|located|found) (?:on|at|in|for)\b",
    r"\bnone (?:is|are|was|were)?\s?(?:recorded|listed|on|available)\b",
    r"\brecords? no\b",
    r"\bno \w+(?: \w+){0,3} on (?:the )?(?:floor|level)\b",
)


def polarity(text: str, reach: int = 320) -> Optional[bool]:
    """Yes, no, or None when the opening of the text does not say or says both."""
    head = text.lstrip(" \n\t#>-")[:reach].lower()
    if re.match(r"yes\b", head):
        return True
    if re.match(r"no\b\s*(?:[,.\-:;!]|$)", head):
        return False
    negated_exceed = re.search(NEGATED_EXCEED_RE, head) is not None
    head = re.sub(NEGATED_EXCEED_RE, " ", head)
    if re.search(r"\bno (?:data|readings?|sensors?|information|values?|measurements?)\b", head):
        # "No readings were found" refuses the question; it does not answer it with a no.
        return None
    no = negated_exceed or any(re.search(p, head) for p in _NO_RES)
    # "never exceeded" must not also count as "exceeded".
    without_no = head
    for pattern in _NO_RES:
        without_no = re.sub(pattern, " ", without_no)
    yes = any(re.search(p, without_no) for p in _YES_RES)
    if yes and not no:
        return True
    if no and not yes:
        return False
    return None


_SENTENCE_SPLIT_RE = r"(?<=[.!?])\s+|\n+"
# A sentence that says the matter could not be settled names both outcomes and states neither.
_UNDECIDED_RE = (
    r"\b(?:whether|cannot|can't|can not|could not|couldn't|unable|not possible|impossible|"
    r"if|would need|to determine|not (?:higher|lower|warmer|greater|above))\b"
)
_ABOVE_NO_RES: Tuple[str, ...] = (
    NEGATED_EXCEED_RE,
    r"\bno (?:reading|value|sample|measurement)s? (?:above|over|higher than|exceeding)\b",
    r"\b(?:did not|didn't|does not|doesn't|do not|don't|never|not) (?:exceed(?:ed)?|go(?:ne)? above|"
    r"rise above|go over|surpass(?:ed)?|went above|rose above|pass(?:ed)?)\b",
    r"\b(?:stayed|remained|was|were|is|are|kept|stays|remains) (?:\w+ )?(?:at or )?"
    r"(?:below|under|beneath|lower than|less than)\b",
)
_ABOVE_YES_RES: Tuple[str, ...] = (
    r"\b(?:did|does|do) (?:exceed|go above|rise above|go over|surpass|pass)\b",
    r"\b(?:exceed(?:ed|s)|went above|rose above|surpassed|climbed above|went over|goes? above)\b",
    r"\b(?:was|were|is|are) (?:\w+ )?(?:above|over|higher than|greater than)\b",
)


def above_threshold(text: str) -> Set[bool]:
    """What the text says about going above a threshold: {True}, {False}, both, or nothing.

    Read a sentence at a time over the whole answer, because an answer set out as a list says
    it in the fourth line or in a conclusion, not in its opening. Questions and sentences that
    say the matter could not be settled are skipped.
    """
    said: Set[bool] = set()
    for sentence in re.split(_SENTENCE_SPLIT_RE, text.lower()):
        if not sentence.strip() or sentence.rstrip().endswith("?"):
            continue
        if re.search(_UNDECIDED_RE, sentence):
            continue
        rest = sentence
        for pattern in _ABOVE_NO_RES:
            if re.search(pattern, rest):
                said.add(False)
                rest = re.sub(pattern, " ", rest)
        if any(re.search(pattern, rest) for pattern in _ABOVE_YES_RES):
            said.add(True)
    return said


def names_floor(text: str, floor: int) -> bool:
    """Whether the text names a floor by its number or its ordinal."""
    ordinals = ("ground", "first", "second", "third", "fourth", "fifth", "sixth", "seventh")
    forms = [rf"\b(?:floor|level|storey)\s*0?{floor}\b", rf"\b{floor}(?:st|nd|rd|th)\s+floor\b"]
    if 0 <= floor < len(ordinals):
        forms.append(rf"\b{ordinals[floor]}[- ]floor\b")
    low = text.lower()
    return any(re.search(form, low) for form in forms)


_HIGHER_RE = (
    r"\b(?:higher|warmer|greater|more|larger|highest|louder|brighter|busier|hotter|above|"
    r"exceed(?:s|ed)?|bigger|noisier)\b"
)
_LOWER_RE = r"\b(?:lower|cooler|colder|less|smaller|lowest|quieter|dimmer|below|fewer)\b"


def _positions(text: str, cues: Sequence[str]) -> List[int]:
    spots: List[int] = []
    for cue in cues:
        if not cue:
            continue
        pattern = rf"(?<![\w.]){re.escape(cue.lower())}(?![\w]|\.\d)"
        spots.extend(m.start() for m in re.finditer(pattern, text))
    return sorted(spots)


# Only directly after the comparative ("higher in A"): with figures or a clause in between
# ("the higher average, 897 lux, compared with 834 lux for B") the name that follows is the
# other side.
_LOCATIVE_TAIL_RE = r"^\s*(?:[a-z]+\s+){0,2}(?:in|at|for|during|on)\s+(?:the\s+)?$"


#: "Because 1239.81 ppm is higher than 1233.36 ppm, 10 August was higher": two figures are compared,
#: and the name after them is the subject of what follows.
_FIGURES_COMPARED_RE = re.compile(
    r"\b(?:because|since|as)?\s*[\d.,]+\s*[^\s\d]{0,8}\s+(?:is|was)\s+\w+\s+than\s+[\d.,]*\d"
    r"(?:\s*[^\s\d,.;]{1,8})?(?=\s*[,;.]|\s*$)[,;]?"
)


#: "Within the range for a lively space but above the limit for an office" sets a side against a
#: guideline, not against the other side.
_AGAINST_A_LIMIT_RE = re.compile(
    r"\b(?:above|below|over|under|within|exceed(?:s|ed|ing)?|(?:higher|lower|more|less|greater)\s+than)"
    r"\s+(?:the\s+|its\s+|a\s+)?(?:[\w-]+\s+){0,3}(?:limits?|ranges?|thresholds?|guidelines?|targets?|"
    r"levels?\s+recommended|recommendations?|maximum|minimum|standards?)\b[^,;]*"
)


def _tight_ranges(text: str) -> str:
    """``13:00 - 17:00`` written as ``13:00-17:00``, so a time range matches however it is spaced."""
    return re.sub(r"(?<=\d)\s+(?:-|to)\s+(?=\d)", "-", text)


def _only_the_two(sentence: str) -> str:
    """A sentence without what it compares other than the two sides."""
    return _AGAINST_A_LIMIT_RE.sub(" ", _FIGURES_COMPARED_RE.sub(" ", sentence))


def _first_after(spot: int, pos_a: Sequence[int], pos_b: Sequence[int]) -> Optional[str]:
    after_a = min((p for p in pos_a if p > spot), default=None)
    after_b = min((p for p in pos_b if p > spot), default=None)
    if after_a is None and after_b is None:
        return None
    return "a" if after_b is None or (after_a is not None and after_a < after_b) else "b"


def _choice_in(sentence: str, cues_a: Sequence[str], cues_b: Sequence[str]) -> Optional[str]:
    """Which side one sentence says was higher, or None when it does not say."""
    pos_a, pos_b = _positions(sentence, cues_a), _positions(sentence, cues_b)
    if not pos_a and not pos_b:
        return None
    high = re.search(_HIGHER_RE, sentence)
    low = re.search(_LOWER_RE, sentence)
    if high and (not low or high.start() <= low.start()):
        comp, comp_end, flip, word = high.start(), high.end(), False, high.group(0)
    elif low:
        comp, comp_end, flip, word = low.start(), low.end(), True, low.group(0)
    else:
        # A list of two figures names both sides and says nothing about which was higher.
        return None
    other = {"a": "b", "b": "a"}
    subject: Optional[str] = None
    # "A exceeded B", "A was above B", "A was below B": what follows the word is the other side.
    takes_object = word.startswith("exceed") or word in ("above", "below")
    than = re.search(r"\bthan\b", sentence[comp_end:])
    if than:
        # "... higher in A than in B": what follows "than" is what the subject is set against.
        against = _first_after(comp_end + than.start(), pos_a, pos_b)
        subject = other[against] if against else None
    if subject is None and takes_object:
        against = _first_after(comp, pos_a, pos_b)
        subject = other[against] if against else None
    if subject is None:
        following = _first_after(comp, pos_a, pos_b)
        if following:
            spot = min(p for p in (pos_a if following == "a" else pos_b) if p > comp)
            if re.search(_LOCATIVE_TAIL_RE, sentence[comp_end:spot]):
                # "the level was higher in A", whatever was named before it.
                subject = following
    if subject is None:
        before_a = [p for p in pos_a if p < comp]
        before_b = [p for p in pos_b if p < comp]
        if before_a or before_b:
            # "A was higher": the subject is the last thing named before the comparative.
            last_a = before_a[-1] if before_a else -1
            last_b = before_b[-1] if before_b else -1
            subject = "a" if last_a > last_b else "b"
        else:
            subject = _first_after(comp, pos_a, pos_b)
    if subject is None:
        return None
    return other[subject] if flip else subject


def also_without_its_kind(cues: Sequence[Optional[str]]) -> List[str]:
    """The names a side goes by, and "RM027" beside "RM027 room", which is how it is said."""
    said = [c for c in cues if c]
    short = [re.sub(r"\s+(?:room|zone|space)$", "", c, flags=re.IGNORECASE) for c in said]
    names = list(dict.fromkeys([*said, *(s for s in short if re.search(r"\d", s))]))
    # "RM163K" is another room than "RM163K-B", and a key had cut the one to the other.
    return [n for n in names if not any(o.lower().startswith(f"{n.lower()}-") for o in names)]


def choice(text: str, cues_a: Sequence[str], cues_b: Sequence[str]) -> Optional[str]:
    """Which of two named things the text says was higher: ``"a"``, ``"b"`` or None.

    Each sentence is read by itself, because a comparative in one sentence was once paired
    with a name left over from the line above it. Questions and sentences that say the
    comparison could not be made are skipped. Sentences that disagree return None, so the
    scorer abstains.
    """
    scope = _tight_ranges(text[:1500].lower())
    tight_a = [_tight_ranges(c.lower()) for c in cues_a if c]
    tight_b = [_tight_ranges(c.lower()) for c in cues_b if c]
    verdicts: List[str] = []
    for sentence in re.split(_SENTENCE_SPLIT_RE, scope):
        if not sentence.strip() or sentence.rstrip().endswith("?"):
            continue
        if re.search(_UNDECIDED_RE, sentence):
            continue
        found = _choice_in(_only_the_two(sentence), tight_a, tight_b)
        if found:
            verdicts.append(found)
    if not verdicts or len(set(verdicts)) > 1:
        return None
    return verdicts[0]
