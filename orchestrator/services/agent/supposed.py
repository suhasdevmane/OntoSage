"""A thing that the person supposes, and that stands nowhere in the building's records.

"Who controls a smart plug when it is done remotely?" was answered "the smart plug is controlled by
the facility team through the building's management system", and the next two turns gave it a
network. "Can I check the status from the lobby kiosk?" was told yes, with what the kiosk shows.
Neither building nor lookup had a word of either: the question named them, and that was enough.

What a question names is compared with what the building's own texts say and with what the lookups
returned. Only a statement about the thing is objected to: "no smart plug is recorded" is right.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

#: Words that join or point, between which no name runs on.
_JOINS = frozenset(
    "the a an any our your this that these those its their my his her is are was were be been do "
    "does did can could will would should shall may might must of in on at to for by with from "
    "and or not no it he she they them we you i me us if when how what where who which why there "
    "here than then so but as about into out up down over under after before during while has "
    "have had get got between per via also just only very too more most much many some all each "
    "every both other another same such own still again now "
    # "How can we ensure every floor always has a first aider?" was opened with "This building's
    # records do not mention a floor always by that name".
    "always never usually often sometimes normally generally already ever enough really actually "
    "even yet currently rarely regularly properly correctly quickly slowly easily fully partly "
    "directly immediately simply mostly mainly especially possibly probably maybe perhaps "
    "together instead rather quite almost away back anywhere everywhere "
    "without within across through throughout around against near beside inside along towards "
    "toward behind above below versus vs becomes become becoming affects affect exceeds exceed "
    "needs need feels feel stays stay seems seem".split()
)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z]*|\d[\w.]*|[^\w\s]")
_SENTENCES_RE = re.compile(r"(?<=[.!?;])\s+|\n+")
_DENIED_RE = re.compile(
    r"\b(?:no|not|nor|none|never|nothing|neither|cannot|without|unable|unknown)\b|n['\u2019]t\b",
    re.IGNORECASE,
)
#: A short form of a word that the building writes in full: a "lab" is a laboratory. Four letters
#: are a word of their own: "plug" was taken for the beginning of "plugged".
_SHORT_FORM = 3
#: Words so general that a kind of them is a way of putting it, and no thing by itself: "the
#: central system" is whatever system the building has.
_GENERAL = frozenset(
    "system area place thing part side team staff people person service data information level "
    "value number time day hour week month year way kind type set group case state condition use "
    "usage rate amount cost change problem issue question answer reason purpose goal plan "
    # What is done has no name of its own: "This building's records do not mention a rescue
    # procedure by that name", before the call to Security that is recorded for it.
    "procedure process protocol policy step rule guideline guidance instruction method measure "
    "arrangement practice approach "
    # Nor is an amount, or how something is, a thing: "This building's records do not mention a
    # hvac load by that name" stood over what the fans use.
    "load demand consumption output capacity performance efficiency comfort impact effect risk "
    "pattern trend setting setpoint reading average limit target index feature option mode spike "
    "drop rise increase decrease reduction improvement energy power noise light temperature temp "
    "humidity heat cold air water electricity carbon emission saving benefit preference "
    "activity movement event source".split()
)

#: "Automatically", "detected": how something is done or what was done to it, in no name.
_HOW_NOT_WHAT_RE = re.compile(r"(?<!supp)(?<!assemb)(?<!fami)..ly$|...ed$", re.IGNORECASE)

#: "The warmest room", "a quieter floor": which one, found by looking and named by nobody. Taken for
#: the name of a room, a right answer to "what was the warmest room?" was set aside.
_WHICH_ONE_RE = re.compile(
    r"(?!(?:gu|t|r|w|n|v|p|z|qu|ch|cr|for|inter|harv|prot|cont|dig|arr|manif|pri|inv|requ|inqu|"
    r"conqu|sugg|midw|northw|southw|ret|pret)est$)[a-z]{2,}est$|"
    r"(?:warm|cold|cool|hott|quiet|loud|nois|bright|dark|dri|damp|stuff|fresh|busi|empti|full|"
    r"larg|bigg|small|tall|low|high|near|clos|long|short|old|new|earli|lat|cheap|clean|dirti|"
    r"saf|bett|wors|great|few|fast|slow|strong|weak|wid|narrow|deep)(?:i?er|e)$",
    re.IGNORECASE,
)

_DOES = (
    r"(?=\s+(?:is|are|was|were|has|have|can|will|does|do|(?:show|display|give|tell|run|work|control|"
    r"stand|sit|open|close|take|use|send|let|allow|offer|provide|serve|hold)s?)\b)"
)

Pair = Tuple[str, str]


def _stem(word: str) -> str:
    word = word.lower()
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _written(text: Any) -> List[str]:
    """The words and stops of a text, with the words of a joined name apart."""
    apart = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|[_-]|['\u2019]s\b", " ", str(text or ""))
    return [_stem(w) for w in _WORD_RE.findall(apart)]


def side_by_side(texts: Iterable[Any]) -> FrozenSet[Pair]:
    """Every two words that stand beside each other in any of the texts."""
    out: Set[Pair] = set()
    for text in texts:
        said = _written(text)
        out.update((a, b) for a, b in zip(said, said[1:]) if a[0].isalpha() and b[0].isalpha())
    return frozenset(out)


def names_in(question: str) -> List[Tuple[str, ...]]:
    """What a question may name: each two words side by side, and each word alone."""
    from .by_meaning import _ASKING, _OF_NO_KIND, _POLITE

    # "The nearest washroom" and "the current water flow" say which one, and name no kind of it.
    no_name = _JOINS | _ASKING | _OF_NO_KIND | _POLITE | {"building"}
    said = _WORD_RE.findall(re.sub(r"['\u2019]s\b", "", str(question or "")))
    told = [
        (
            w.lower()
            if w[0].isalpha() and w.lower() not in no_name and not _WHICH_ONE_RE.match(w)
            else ""
        )
        for w in said
    ]
    pairs = [(a, b) for a, b in zip(told, told[1:]) if len(a) > 1 and len(b) > 2]
    return [*pairs, *((w,) for w in told if len(w) > 3)]


def _speaks_of(name: Sequence[str]) -> "re.Pattern[str]":
    """The thing as something that is here: at the head of a sentence, or with "the" before it.

    One word alone counts at the head only. "It tracks the goals of the target register" was
    sent back for a thing called a goal.
    """
    said = r"[\s-]+".join(re.escape(re.sub(r"s$", "", w)) + r"(?:e?s)?" for w in name)
    of_it = r"(?:the|your|our|its|this|each|every|all|both|building['\u2019]s|including|such\sas)"
    before = rf"(?:^\W*(?:an?\s+)?|\b{of_it}\s+)" if len(name) > 1 else r"^\W*(?:the|an?)\s+"
    # "The central ..." names something else: one word is the thing when what it does comes next.
    after = "" if len(name) > 1 else _DOES
    return re.compile(rf"{before}{said}\b(?!\s*[\"\u201d\u2019]){after}", re.IGNORECASE)


def described_though_nowhere(
    question: str,
    answer: str,
    steps: Sequence[Dict[str, Any]],
    held: Optional[FrozenSet[Pair]],
    words: Iterable[str] = (),
) -> str:
    """The name of a thing from the question that an answer describes and nothing speaks of, or "".

    ``held`` is what stands side by side in the building's own texts and ``words`` the words of
    them; without the first, nothing can be said to stand nowhere.
    """
    if not held or not answer:
        return ""
    returned = []
    for step in steps:
        text = json.dumps(step.get("result"), default=str, ensure_ascii=False)
        for asked in (step.get("arguments") or {}).values():  # a result repeats what it was asked
            text = text.replace(str(asked), " . ") if len(str(asked)) > 3 else text
        returned.append(text)
    beside = held | side_by_side(returned)
    known = {w for pair in beside for w in pair} | {_stem(w) for w in words}
    told = [s for s in _SENTENCES_RE.split(re.sub(r"[*`|]", " ", answer)) if s.strip()]
    for name in names_in(question):
        stems = tuple(_stem(w) for w in name)
        if stems in beside or (len(stems) == 1 and stems[0] in known) or stems[-1] in _GENERAL:
            continue
        if any(_HOW_NOT_WHAT_RE.search(w) for w in name):
            continue
        short = [w for w in stems if len(w) <= _SHORT_FORM]
        if any(k.startswith(w) and len(k) > len(w) + 2 for w in short for k in known):
            continue
        speaks = _speaks_of(name)
        if any(speaks.search(x) and not _DENIED_RE.search(x) for x in told):
            return " ".join(name)
    return ""


def said_by(name: str, theirs: str) -> bool:
    """Whether the words of a name stand together in what somebody has said."""
    said = _written(theirs)
    stems = [_stem(w) for w in name.split()]
    n = len(stems)
    return bool(stems) and any(said[i : i + n] == stems for i in range(len(said) - n + 1))


def said_first(name: str, answer: str) -> str:
    """The answer, opened by what is so of the thing: told once, and described all the same."""
    return f"Nothing is recorded here under the name '{name}'. This is the nearest that is:\n\n{answer}"


#: Lookups that show the nearest few of what is held, and never all of it.
_NEAREST_FEW = frozenset({"search_everything", "search_documents", "find_facility_or_topic"})
_THE_ONLY_RE = re.compile(
    r"\bthe only\s+(?!thing I\b|one I\b|way I\b|exceptions?\b)[^.;:\n]{3,60}", re.IGNORECASE
)


def the_only_of_a_few(answer: str, steps: Sequence[Dict[str, Any]]) -> str:
    """What to say to "the only automatic shut-off is for water", said from the nearest eight.

    The search returns what is nearest the question. Nine other functions of that building shut
    something off by themselves, and none was among the eight that were shown.
    """
    said = _THE_ONLY_RE.search(answer or "")
    found = [s.get("tool") for s in steps if (s.get("result") or {}).get("status") == "ok"]
    if not said or not found or any(tool not in _NEAREST_FEW for tool in found):
        return ""
    return (
        f"it says '{' '.join(said.group(0).split())}', and the search shows the nearest few of what "
        "is held, not all of it: say that this one is recorded, without 'the only', or go through "
        "the whole register with query_records first"
    )


def objection(name: str) -> str:
    """What the model is told of a thing that it described and nobody recorded."""
    return (
        f"it describes a '{name}' as something of this building, and no lookup above and no record, "
        f"document or place here speaks of one: only the question does. When a result means the "
        f"same thing by another name, use that name. When none does, say first that no '{name}' is "
        "recorded here, then the nearest thing that is, by its own name"
    )
