# -*- coding: utf-8 -*-
"""What could still be done to use less: the measures that are not done yet, the quickest first.

"Are there any quick wins to cut energy use?" was answered with a measure that was done a year
before and with one that takes 48 years to pay back, because the whole register was read in the
order of its rows (28 December 2026). What is still open, and how soon it pays, are both columns.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from . import one_sentence

REGISTER = "Saving measure"
#: The states of a measure somebody can still decide on or wait for (``saving_measure.yaml``).
STILL_OPEN = ("Approved", "Proposed", "Under way")

_LESS = r"(?:sav(?:e|ing|ings)|reduc(?:e|ing|tions?)|cut(?:ting)?(?:\s+down)?(?:\s+on)?|lower(?:ing)?|bring(?:ing)?\s+down|us(?:e|ing)\s+less)"
_SUPPLY = (
    r"(?:energy|electricity|electric|power|gas|heat(?:ing)?|cooling|water|carbon|co2|emissions?|"
    r"footprint|consumption|bills?|costs?|money)"
)
_WAYS = (
    r"(?:quick\s+wins?|low[\s-]hanging\s+fruits?|(?:sav\w+|efficiency|retrofit|improvement|reduction)\s+"
    r"(?:measures?|opportunit(?:y|ies)|options?|ideas?|projects?)|opportunit(?:y|ies)|retrofits?)"
)
_WE = r"(?:we|the\s+(?:building|site|team|estate|university|company)|this\s+building)"
_ABOUT_LESS_RE = one_sentence.compiled(
    rf"\b{_LESS}\b[^.?!]{{0,45}}\b{_SUPPLY}\b|\b{_SUPPLY}[\s-]+(?:sav\w+|reduction|efficiency)\b",
    re.IGNORECASE,
)
_WAYS_RE = re.compile(rf"\b{_WAYS}\b", re.IGNORECASE)
_WHAT_COULD_WE_RE = one_sentence.compiled(
    rf"\b(?:how|what|where)\s+(?:\w+\s+)?(?:can|could|should|might|do|would)\s+{_WE}\b"
    rf"|\bhow\s+(?:to|might\s+one)\b"
    rf"|\b(?:suggest\w*|recommend\w*|propose|ideas?|ways?|tips?|advice)\b",
    re.IGNORECASE,
)
_PAYS_BACK_RE = re.compile(
    r"\b(?:pay[\s-]*back|roi|return\s+on\s+investment|pays?\s+for\s+itself)\b", re.IGNORECASE
)
#: "The most cost-effective upgrades" are the open ones, in the order in which they pay back. A
#: measure that was done a year ago was recommended (30 December 2026).
_PAYS_BEST_RE = one_sentence.compiled(
    r"\b(?:cost[\s-]*(?:effective|efficient)|cheapest|best\s+(?:value|return))\b[^.?!]{0,40}"
    r"\b(?:upgrades?|measures?|improvements?|investments?|retrofits?|options?|projects?)\b",
    re.IGNORECASE,
)
#: A longer message tells a story, and asks something of its own at the end of it.
_LONG = 130
#: What was done, one person's own habits, and one reading or period are other questions.
_ANOTHER_QUESTION_RE = re.compile(
    r"\b(?:have\s+(?:we|been|you)|has\s+(?:been|the)|did|saved|already|so\s+far|yesterday|last|"
    r"today|tonight|right\s+now|currently|this\s+moment|\d{4}|notif\w+|alert\w*|visuali[sz]\w*|chart|"
    r"graph|plot|can\s+i|should\s+i|do\s+i|could\s+i|do\s+you|are\s+you|can\s+you\s+(?:reduce|save|"
    r"optimi[sz]e|automatically|help)|if\s+(?:the|we|i)|route|elevators?|lifts?|time|data)\b",
    re.IGNORECASE,
)

_WEIGHS_RE = one_sentence.compiled(
    rf"^\W*(?:[\w']+[\s,]+){{0,4}}?(?:(?:can|could|should|shall)\s+(?:they|{_WE})\s+(?:\w+\s+)"
    r"{0,2}?(?:consider|look\s+(?:at|into)|think\s+about|explore)\b"
    r"|(?:is|would)\s+it\s+(?:be\s+)?(?:worth(?:while)?|feasible|sensible|make\s+sense)\b"
    r"|(?:have|has)\s+(?:we|anyone|anybody|you|the\s+\w+)\s+(?:ever\s+)?(?:considered|looked\s+(?:at|into)|"
    r"thought\s+(?:about|of))\b)",
    re.IGNORECASE,
)
#: "Is it worth opening the window?" is of now, and "is it worth fitting solar panels?" of a measure.
_A_CHANGE_RE = re.compile(
    r"\b(?:consider\w*|look\w*\s+(?:at|into)|th(?:ink|ought)\s+(?:about|of)|explor\w+|add\w*|"
    r"install\w*|replac\w+|fit(?:ting)?|switch\w*\s+to|mov\w+\s+to|upgrad\w+|buy\w*|put\w*\s+in)\b",
    re.IGNORECASE,
)
_A_SUPPLY_RE = re.compile(
    r"\b(?:energy|electric\w*|power|gas|heat\w*|cool\w*|water\w*|light\w*|lamps?|led|solar|panels?|"
    r"batter\w+|insulat\w+|glaz\w+|boilers?|chillers?|pumps?|fans?|taps?|toilets?|urinals?|carbon|"
    r"emissions?|sav\w+)\b",
    re.IGNORECASE,
)


def weighs_an_idea(question: str) -> bool:
    """Whether something is asked about an idea, which files nothing: "can we consider ...?"."""
    return bool(_WEIGHS_RE.search(question or ""))


def _of_which_supply(text: str) -> Dict[str, List[str]]:
    """The supply a measure must save, when the question names one or two."""
    named = {
        "electricity": r"\b(?:electric\w*|power)\b",
        "gas": r"\bgas\b",
        "water": r"\bwater\b",
    }
    of = [name for name, words in named.items() if re.search(words, text, re.IGNORECASE)]
    if not of and re.search(r"\b(?:energy|heat\w*)\b", text, re.IGNORECASE):
        of = ["electricity", "gas", "heat"]
    return {"measureSaves": [o.capitalize() for o in of]} if of else {}


def lookups(question: str) -> List[Tuple[str, Dict[str, Any]]]:
    """What is read first for "how can we use less energy?" and "is this worth it?", or nothing."""
    text = question or ""
    search = ("search_everything", {"text": text})
    if weighs_an_idea(text) and _A_SUPPLY_RE.search(text) and _A_CHANGE_RE.search(text):
        # Rejected ones too: what was turned down, and why, is the answer.
        return [search, ("query_records", {"register": REGISTER})]
    if len(text) > _LONG or _ANOTHER_QUESTION_RE.search(text):
        return []
    less, ways = _ABOUT_LESS_RE.search(text), _WAYS_RE.search(text)
    quick = re.search(r"\bquick\s+wins?\b", text, re.IGNORECASE)
    ranked = (ways and _PAYS_BACK_RE.search(text)) or _PAYS_BEST_RE.search(text)
    if not (quick or ranked or (less and (ways or _WHAT_COULD_WE_RE.search(text)))):
        return []
    where = {"status": list(STILL_OPEN), **_of_which_supply(text)}
    return [
        ("query_records", {"register": REGISTER, "where": where, "sort_by": "payback"}),
        search,
    ]
