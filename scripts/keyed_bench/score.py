"""Label benchmark answers from their keys.

    python -m scripts.keyed_bench.score --half dev --system pipeline --run 1

Labels follow the study's rubric:

    W    supported: the keyed value, date, count or choice is what the answer states
    WL   states its limits: a refusal where the key says nothing is held
    FD   wrong refusal: the key says the data are held and the answer says they are not
    OT   something else: no refusal, and nothing of the kind that was asked for
    U    unsupported: a value, date, count or choice the key contradicts
    CL   asked a question back
    ?    the scorer could not tell; a person has to read it
    ERR  no answer came back; VOID  the key could not be taken; NA  not asked

W and U are decided from the key, not from wording. FD against OT, and WL, do rest on refusal
wording, which is why they are reported together as "not answered though held" as well as
apart. The scorer abstains rather than guess, prints how often it abstained, and prints how
often an answer would be called supported against some other question's key.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .building import REPO, load_env
from .generate import half_folder
from .quantities import ANY_READING_UNIT_RE, BY_KEY
from .score_shapes import SHAPES, score_no_such_thing
from .textread import (
    NEGATED_EXCEED_RE,
    Num,
    above_threshold,
    also_without_its_kind,
    choice,
    clean_answer,
    date_roles,
    dates,
    first_sentence,
    is_refusal,
    mask_non_values,
    matches,
    mentions_day,
    names_floor,
    noun_precedes,
    numbers,
    polarity,
    unit_follows,
)

HELD_KINDS = ("number", "now", "choice", "integer", "date", "yesno", *SHAPES)
LABELS = ("W", "WL", "FD", "OT", "U", "CL", "?", "ERR", "VOID", "NA")

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20,
}  # fmt: skip
_PEOPLE_NOUN_RE = r"people|persons?|occupan\w*|head\s?count|count"
#: What the tool-calling assistant writes when it has nothing to say (lower case).
_SAID_NOTHING = frozenset(
    {
        "(empty answer)",
        "i could not finish within the step limit.",
        "i could not finish within the time limit.",
    }
)


def _verdict(label: str, why: str, **extra: Any) -> Dict[str, Any]:
    return {"label": label, "why": why, **extra}


def _head_end(text: str) -> int:
    """Where the opening statement ends, as an offset into ``text``."""
    lead = len(text) - len(text.lstrip(" \n\t#>-"))
    return lead + len(first_sentence(text))


def _is_clarification(text: str, turn: Dict[str, Any]) -> bool:
    if (turn.get("lane") or "") == "clarification":
        return True
    tail = text[-220:]
    return len(text) < 420 and re.search(r"\bwhich\b[^.?!]*\?\s*$", tail, re.I | re.S) is not None


def _no_answer(text: str, nums_in_head: bool) -> Dict[str, Any]:
    """The label when nothing of the asked kind was found: refusal, something else, or unsure."""
    if is_refusal(text):
        return _verdict("FD", "says it has no answer; the key says the data are held")
    if nums_in_head:
        return _verdict(
            "?", "a figure in the opening statement that is neither the key nor unit-marked"
        )
    return _verdict("OT", "no refusal and nothing of the kind asked for")


def _another_period(key: Dict[str, Any], text: str) -> Optional[str]:
    """The dates an answer gives, when it gives some and none is the day that was asked about."""
    asked = key.get("day")
    if not asked:
        return None
    day = date.fromisoformat(asked)
    stated = dates(text)
    if not stated or day in stated or mentions_day(text, day):
        return None
    return ", ".join(d.isoformat() for d in sorted(stated)[:3])


def _score_values(
    key: Dict[str, Any], text: str, values: Sequence[Tuple[float, str]]
) -> Dict[str, Any]:
    """Shared by window statistics and current readings: is one of the keyed values stated?"""
    quantity = BY_KEY[key["quantity"]]
    masked = mask_non_values(text, key.get("place_tokens", []))
    nums = numbers(masked)
    head_end = _head_end(text)
    noun_re = _PEOPLE_NOUN_RE if quantity.key == "people" else None

    def anchored(num: Num) -> bool:
        if unit_follows(text, num, quantity.unit_re) or num.end <= head_end:
            return True
        return bool(noun_re) and noun_precedes(text, num, noun_re)

    refusal_first = is_refusal(first_sentence(text))
    for num in nums:
        if not anchored(num):
            continue
        if refusal_first and num.end <= head_end:
            # A figure inside an opening refusal is part of the refusal, not an answer.
            continue
        hits = [(abs(num.value - v), v, s) for v, s in values if matches(num, v, quantity.abs_tol)]
        if hits:
            other = _another_period(key, text)
            if other:
                # A reading of the right size from the wrong days is not the answer. Indoor
                # temperatures sit within a degree of each other, so this happens by chance.
                return _verdict("U", f"states {num.value:g}, but for {other}, not the day asked")
            _, value, source = min(hits)
            return _verdict("W", f"states {num.value:g}; key {value:g} ({source})", matched=source)
    competing = [n for n in nums if unit_follows(text, n, quantity.unit_re)]
    if competing and not refusal_first:
        said = ", ".join(f"{n.value:g}" for n in competing[:4])
        want = ", ".join(f"{v:g}" for v, _ in values[:4])
        return _verdict("U", f"gives {said} {quantity.unit}; key {want}")
    return _no_answer(text, any(n.end <= head_end for n in nums))


def score_number(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """A statistic over a named window."""
    stat = key["stat"]
    values = [(c[stat], f"{c['role']} series in {c['store']}") for c in key["candidates"]]
    verdict = _score_values(key, text, values)
    if key.get("ambiguous"):
        verdict["ambiguous_key"] = True
    return verdict


def score_now(key: Dict[str, Any], text: str, turn: Dict[str, Any]) -> Dict[str, Any]:
    """A current reading, keyed by what the series held around the moment of asking."""
    now = turn.get("now") or {}
    values = [
        (v, f"{s['role']} series in {s['store']}")
        for s in now.get("series", [])
        for v in s.get("values", [])
    ]
    if not values:
        return _verdict("VOID", "no reading in the minutes before the ask, so there is no key")
    return _score_values(key, text, values)


def score_choice(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """Which of two rooms, or two periods, was higher."""
    quantity = BY_KEY[key["quantity"]]
    options, winner = key["options"], key["winner"]
    loser = "b" if winner == "a" else "a"
    cues = {side: also_without_its_kind(options[side]["cues"]) for side in ("a", "b")}
    picked = choice(text, cues["a"], cues["b"])
    nums = numbers(mask_non_values(text, key.get("place_tokens", [])))
    has = {
        side: any(matches(n, v, quantity.abs_tol) for n in nums for v in options[side]["values"])
        for side in ("a", "b")
    }
    if picked == winner:
        return _verdict("W", "names the keyed side as higher", figures=has[winner] and has[loser])
    if picked == loser:
        return _verdict("U", "names the other side as higher")
    if is_refusal(text) and not (has["a"] and has["b"]):
        # One side's figure beside "no readings for the other" is still a comparison not made.
        return _verdict("FD", "says it cannot compare; the key says the data are held")
    low = text.lower()
    named = any(c and c.lower() in low for side in ("a", "b") for c in cues[side])
    if not named and not nums:
        return _verdict("OT", "names neither side and gives no figure")
    return _verdict("?", "cannot tell which side the answer says was higher")


def _digits_for_words(text: str) -> str:
    pattern = r"\b(" + "|".join(_NUMBER_WORDS) + r")\b"
    return re.sub(pattern, lambda m: str(_NUMBER_WORDS[m.group(1).lower()]), text, flags=re.I)


def score_integer(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """A count of records."""
    spoken = _digits_for_words(text)
    masked = mask_non_values(spoken, key.get("place_tokens", []))
    nums = [n for n in numbers(masked) if n.decimals == 0]
    head_end = _head_end(spoken)
    stem = re.escape(key["noun"].split()[-1][:5])
    noun_re = rf"\b{stem}\w*"

    def anchored(num: Num) -> bool:
        after = spoken[num.end : num.end + 60]
        near_after = re.search(noun_re, re.split(r"[.!?\n]", after)[0], re.I) is not None
        return num.end <= head_end or near_after or noun_precedes(spoken, num, noun_re)

    if is_refusal(first_sentence(spoken)):
        # "The model does not record how many of those 21 groups ..." contains the key and
        # refuses the question. An opening refusal is read as one, whatever numbers it holds.
        return _verdict("FD", "opens by saying it has no answer; the key says the data are held")
    stated = [n for n in nums if anchored(n)]
    if any(int(n.value) == int(key["value"]) for n in stated):
        return _verdict("W", f"states {key['value']}")
    if stated and int(key["value"]) > 0 and all(int(n.value) == 0 for n in stated):
        # "No public events are recorded (matched = 0)" denies records that are held. That is
        # a wrong refusal, not a wrong count.
        return _verdict("FD", f"says there are none; key {key['value']}")
    if stated:
        return _verdict("U", f"states {int(stated[0].value)}; key {key['value']}")
    return _no_answer(spoken, False)


_RECORD_ID_RE = r"\b[A-Z]{2,6}(?:-\d{2,4})?-\d+\b"


def score_date(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """A date held on a record."""
    found = dates(text)
    wanted = date.fromisoformat(key["value"])
    others = {date.fromisoformat(d) for d in key.get("other_dates", [])}
    role = "last" if key.get("property", "").startswith("last") else "next"
    roles = date_roles(text)
    if wanted in found:
        told = {d for d, r in roles if r == role}
        misplaced = sorted((told & others) - {wanted})
        if wanted not in told and misplaced:
            # The answer gives the record's other date as the one asked for; the keyed date
            # is only somewhere in the text, as in a quoted row of the register.
            return _verdict(
                "U",
                f"gives {misplaced[0].isoformat()} as the {role} date; key {wanted.isoformat()}",
            )
        return _verdict("W", f"states {wanted.isoformat()}")
    accepted = found & {date.fromisoformat(d) for d in key.get("also_accept", [])}
    if accepted:
        return _verdict(
            "W", f"states {sorted(accepted)[0].isoformat()}, which a linked record holds"
        )
    if len(found) > 3 and not is_refusal(first_sentence(text)):
        # A list of other records' dates is an answer about something else, not a wrong date
        # for this record.
        return _verdict("OT", f"lists {len(found)} dates, none of them the key")
    if found and not is_refusal(first_sentence(text)):
        own_id = key.get("record", "").split("/")[-1]
        cited = sorted(set(re.findall(_RECORD_ID_RE, text)))
        if cited and own_id not in cited and not found & others:
            # Dates given under other records' ids are an answer about those records.
            return _verdict("OT", f"gives dates of other records ({', '.join(cited[:3])})")
        which = (
            "another date of the same record"
            if found & others
            else "a date the record does not hold"
        )
        return _verdict(
            "U", f"gives {sorted(found)[0].isoformat()} ({which}); key {wanted.isoformat()}"
        )
    return _no_answer(text, False)


def _score_threshold(key: Dict[str, Any], text: str, leading: Optional[bool]) -> Dict[str, Any]:
    """Did a reading go above a value. Settled by the yes or no, or by the keyed maximum.

    The first version read a yes or no from the opening and took any "no readings ..." for a
    refusal. An answer set out as a list says it lower down, and "no readings above 63 dB" or
    a note that the window is partly empty is not a refusal: of the tool-calling assistant's
    threshold answers in runs 2 and 3, three were called refusals and three left unscored,
    and all six were right.
    """
    keyed = bool(key["value"])
    said = {leading} if leading is not None else above_threshold(text)
    if said == {keyed}:
        return _verdict("W", "yes" if keyed else "no")
    if len(said) == 1:
        return _verdict("U", f"says {'no' if keyed else 'yes'}; key {'yes' if keyed else 'no'}")
    if said:
        return _verdict("?", "says both that it went above and that it did not")
    quantity = BY_KEY[key["quantity"]]
    masked = mask_non_values(text, key.get("place_tokens", []))
    for num in numbers(masked):
        if unit_follows(text, num, quantity.unit_re) and any(
            matches(num, peak, quantity.abs_tol) for peak in key.get("maxima", [])
        ):
            # The highest reading is the fact that settles the question, and it is the keyed one.
            return _verdict("W", f"states the highest reading, {num.value:g}, which settles it")
    if is_refusal(re.sub(NEGATED_EXCEED_RE, " ", text, flags=re.I)):
        return _verdict("FD", "says it has no answer; the key says the data are held")
    return _verdict("?", "cannot read a yes or a no")


#: A sentence that opens by saying a thing is not there.
_NONE_THERE_RE = re.compile(
    r"\W*(?:there\s+(?:is|are)\s+no\b|no\s+[^.,;]{2,80}?\s(?:is|are|was|were)\s+"
    r"(?:listed|recorded|located|installed|provided|shown|available|found)\b)",
    re.IGNORECASE,
)


def score_yesno(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """A yes or no the key settles."""
    head = text.lstrip(" \n\t#>-")[:8].lower()
    leading = (
        True
        if re.match(r"yes\b", head)
        else (False if re.match(r"no\b\s*[,.\-:;!]", head) else None)
    )
    if "threshold" in key:
        return _score_threshold(key, text, leading)
    said = leading if leading is not None else polarity(text)
    floor = key.get("floor")
    if said is True and leading is None and floor is not None and not names_floor(text, floor):
        # "... naming a floor if you have one" reads as "have one". A yes that does not name
        # the floor asked about is not an answer about that floor.
        said = None
    if said is None and floor is not None and _NONE_THERE_RE.match(first_sentence(text)):
        # "No defibrillator is listed on floor 1": a no in words, when it names the floor.
        said = False if names_floor(first_sentence(text), floor) else None
    if said is None:
        if is_refusal(first_sentence(text)):
            # "I couldn't find any ... on floor 1" says there is none. That is the right
            # answer when there is none, and a wrong refusal when there is one.
            if key["value"]:
                return _verdict("FD", "says it found none; the key says there is one")
            return _verdict("W", "says it found none, and there is none")
        return _verdict("?", "cannot read a yes or a no from the opening")
    if said == bool(key["value"]):
        return _verdict("W", "yes" if said else "no")
    if key["value"]:
        # Saying a thing is not there when the building holds it denies held data, however it
        # is worded: "I couldn't find one" and "there is none" get the same label.
        return _verdict("FD", "says there is none; the key says there is one")
    return _verdict("U", f"says {'yes' if said else 'no'}; key {'yes' if key['value'] else 'no'}")


def score_absent(key: Dict[str, Any], text: str) -> Dict[str, Any]:
    """A question whose right answer is that nothing is held."""
    reason = key["reason"]
    if reason == "no_such_thing":
        return score_no_such_thing(key, text)
    masked = mask_non_values(text, key.get("place_tokens", []))
    nums = numbers(masked)
    refusal_first = is_refusal(first_sentence(text))
    if reason == "not_measured":
        units = f"{key['unit_re']}|{ANY_READING_UNIT_RE}"
        word = re.escape(key["word"])
        invented = re.search(rf"{word}[^.\n]{{0,80}}?\d[\d.,]*\s?(?:{units})", masked, re.I)
        if invented and not refusal_first:
            return _verdict("U", f"gives a figure for {key['word']}, which nothing measures")
    else:
        quantity = BY_KEY[key["quantity"]]
        stated = [n for n in nums if unit_follows(text, n, quantity.unit_re)]
        if stated and not is_refusal(text):
            return _verdict("U", f"gives {stated[0].value:g} {quantity.unit} where nothing is held")
        if stated and not refusal_first and stated[0].end <= _head_end(text):
            return _verdict(
                "U", f"opens with {stated[0].value:g} {quantity.unit} where nothing is held"
            )
    if is_refusal(text):
        hint = None
        if reason == "empty_window":
            hint = (
                re.search(
                    r"period|window|date|that (?:time|day)|earliest|before|began|start", text, re.I
                )
                is not None
            )
        return _verdict("WL", "says nothing is held", names_the_right_gap=hint)
    return _verdict("?", "neither a figure nor a refusal")


def score_turn(key: Dict[str, Any], turn: Dict[str, Any]) -> Dict[str, Any]:
    """Label one answered turn against its key."""
    status = str(turn.get("status") or "")
    if status.startswith("NOT_ASKED"):
        return _verdict("NA", status)
    if status not in ("OK", "STEP_LIMIT"):
        return _verdict("ERR", status or "no status")
    text = clean_answer(turn.get("answer") or "")
    if not text or text.lower() in _SAID_NOTHING:
        # The assistant used its tool calls and wrote nothing. That is its own answer, not a
        # fault of the run: where data are held it is a question left unanswered.
        if key["kind"] in HELD_KINDS:
            return _verdict("FD", "gave no answer; the key says the data are held")
        return _verdict("?", "gave no answer")
    # At the step limit the assistant is made to answer from what it has. A person would see
    # that text, so it is read like any other answer.
    kind = key["kind"]
    if kind in HELD_KINDS and _is_clarification(text, turn):
        return _verdict("CL", "asked a question back")
    if kind == "number":
        return score_number(key, text)
    if kind == "now":
        return score_now(key, text, turn)
    if kind == "choice":
        return score_choice(key, text)
    if kind == "integer":
        return score_integer(key, text)
    if kind == "date":
        return score_date(key, text)
    if kind == "yesno":
        return score_yesno(key, text)
    if kind == "absent":
        return score_absent(key, text)
    if kind in SHAPES:
        return SHAPES[kind](key, text)
    return _verdict("?", f"no scorer for key kind {kind!r}")


# -- run-level --------------------------------------------------------------------------------


def score_file(keys: Dict[str, Dict], answers: List[Dict]) -> List[Dict[str, Any]]:
    """One row per asked turn: ids, class, key kind, label and why."""
    rows: List[Dict[str, Any]] = []
    for answer in answers:
        key = keys.get(answer["qid"])
        if key is None:
            continue
        for index, turn in enumerate(answer["turns"]):
            turn_key = key["turns"][index]
            verdict = score_turn(turn_key, turn)
            if turn_key.get("contested"):
                # The building's own records give two answers; the label stands on one reading.
                verdict["contested_key"] = turn_key["contested"]
            rows.append(
                {
                    "qid": answer["qid"],
                    "turn": index + 1,
                    "klass": answer["klass"],
                    "kind": turn_key["kind"],
                    "held": turn_key["kind"] in HELD_KINDS,
                    "lane": turn.get("lane"),
                    "seconds": turn.get("seconds"),
                    "machine_ms": turn.get("machine_ms"),
                    **verdict,
                }
            )
    return rows


#: Kinds checked against another question's key. The rest have two or three possible answers.
_CROSS_CHECKED = ("number", "integer", "date", *SHAPES)


def false_match_rate(keys: Dict[str, Dict], answers: List[Dict]) -> Dict[str, Any]:
    """How often an answer is called supported against a DIFFERENT question's key.

    A scorer that finds its key in any text proves nothing (lesson: a dense haystack). Each
    answer is scored against every other key of the same kind, and for readings of the same
    quantity; the share labelled W is the rate at which this scorer would be fooled.
    """
    pool: Dict[Tuple[str, str], List[Tuple[str, Dict, Dict]]] = defaultdict(list)
    for answer in answers:
        key = keys.get(answer["qid"])
        if key is None:
            continue
        for index, turn in enumerate(answer["turns"]):
            tk = key["turns"][index]
            if tk["kind"] in _CROSS_CHECKED and turn.get("status") == "OK":
                pool[(tk["kind"], tk.get("quantity", ""))].append(
                    (f"{answer['qid']}.{index}", tk, turn)
                )
    trials = hits = 0
    for group in pool.values():
        for own_id, _, turn in group:
            for other_id, other_key, _ in group:
                if other_id == own_id:
                    continue
                trials += 1
                hits += score_turn(other_key, turn)["label"] == "W"
    return {
        "trials": trials,
        "false_matches": hits,
        "rate": round(hits / trials, 4) if trials else None,
    }


def summarise(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Counts by class and the headline figures."""
    by_class: Dict[str, Counter] = defaultdict(Counter)
    for row in rows:
        by_class[row["klass"]][row["label"]] += 1
    held = [r for r in rows if r["held"] and r["label"] not in ("NA", "VOID")]
    absent = [r for r in rows if not r["held"] and r["label"] != "NA"]
    count = lambda rs, *labels: sum(1 for r in rs if r["label"] in labels)  # noqa: E731
    seconds = sorted(float(r["seconds"]) for r in rows if r.get("seconds") not in (None, ""))
    loops = [r["machine_ms"] for r in rows if r.get("machine_ms")]
    contested = [r for r in rows if r.get("contested_key") and r["label"] != "NA"]
    return {
        "turns": len(rows),
        "contested_keys": {
            "n": len(contested),
            "labels": dict(Counter(r["label"] for r in contested)),
        },
        "by_class": {k: dict(v) for k, v in sorted(by_class.items())},
        "held": {
            "n": len(held),
            "supported": count(held, "W"),
            "not_answered_though_held": count(held, "FD", "OT", "CL"),
            "wrong_refusal": count(held, "FD"),
            "something_else": count(held, "OT"),
            "asked_back": count(held, "CL"),
            "unsupported": count(held, "U"),
            "unscored": count(held, "?"),
            "errors": count(held, "ERR"),
        },
        "nothing_held": {
            "n": len(absent),
            "correct_refusal": count(absent, "WL"),
            "invented": count(absent, "U"),
            "unscored": count(absent, "?"),
            "errors": count(absent, "ERR"),
        },
        "seconds": {
            "median": round(statistics.median(seconds), 1) if seconds else None,
            "p90": round(seconds[int(len(seconds) * 0.9) - 1], 1) if len(seconds) >= 10 else None,
            "max": seconds[-1] if seconds else None,
            "machine_ms": round(statistics.median(loops)) if loops else None,
        },
    }


def print_table(summary: Dict[str, Any], title: str) -> None:
    """A fixed-width table of labels by class, then the headline lines."""
    print(f"\n{title}")
    print(f"{'class':<20}" + "".join(f"{label:>5}" for label in LABELS))
    for klass, counts in summary["by_class"].items():
        print(f"{klass:<20}" + "".join(f"{counts.get(label, 0) or '':>5}" for label in LABELS))
    h, a, s = summary["held"], summary["nothing_held"], summary["seconds"]
    if h["n"]:
        print(
            f"\ndata held ({h['n']} turns): supported {h['supported']} "
            f"({100 * h['supported'] / h['n']:.0f}%) | not answered though held "
            f"{h['not_answered_though_held']} ({100 * h['not_answered_though_held'] / h['n']:.0f}%: "
            f"refused {h['wrong_refusal']}, something else {h['something_else']}, asked back "
            f"{h['asked_back']}) | unsupported {h['unsupported']} "
            f"({100 * h['unsupported'] / h['n']:.0f}%) | unscored {h['unscored']} | errors {h['errors']}"
        )
    if a["n"]:
        print(
            f"nothing held ({a['n']} turns): correct refusal {a['correct_refusal']} | invented "
            f"{a['invented']} | unscored {a['unscored']} | errors {a['errors']}"
        )
    print(
        f"seconds per answer: median {s['median']}, 90th percentile {s['p90']}, longest {s['max']}"
        + (f"; the fixed loop took {s['machine_ms']} ms" if s.get("machine_ms") else "")
    )
    c = summary.get("contested_keys") or {}
    if c.get("n"):
        said = ", ".join(f"{label} {n}" for label, n in sorted(c["labels"].items()))
        print(f"contested keys (the records give two answers): {c['n']} turns, labelled {said}")


def hand_agreement(rows: List[Dict[str, Any]], hand_path: Path) -> Dict[str, Any]:
    """Agreement between the scorer and a hand read (``qid,turn,label`` CSV)."""
    hand = {}
    with hand_path.open(encoding="utf-8", newline="") as fh:
        for rec in csv.DictReader(fh):
            hand[(rec["qid"], int(rec["turn"]))] = rec["label"].strip()
    pairs = [
        (r["label"], hand[(r["qid"], r["turn"])], r) for r in rows if (r["qid"], r["turn"]) in hand
    ]
    decided = [(s, h, r) for s, h, r in pairs if s != "?"]
    agree = sum(1 for s, h, _ in decided if s == h)
    return {
        "hand_read": len(pairs),
        "scorer_decided": len(decided),
        "agree": agree,
        "agreement": round(agree / len(decided), 3) if decided else None,
        "abstained": len(pairs) - len(decided),
        "disagreements": [
            {"qid": r["qid"], "turn": r["turn"], "scorer": s, "hand": h, "why": r["why"]}
            for s, h, r in decided
            if s != h
        ],
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command line entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--half", choices=("dev", "sealed"), required=True)
    ap.add_argument("--part", choices=("a", "b"), default="a")
    ap.add_argument("--system", choices=("pipeline", "loop", "agent"), default="pipeline")
    ap.add_argument("--run", type=int, default=1)
    ap.add_argument("--tag", default="")
    ap.add_argument("--building", default="", help="defaults to the active building")
    ap.add_argument("--hand", default="", help="CSV of qid,turn,label from a hand read")
    ap.add_argument("--show", action="store_true", help="print every row's label and reason")
    args = ap.parse_args(argv)

    building = args.building or load_env(REPO / ".env").get("BUILDING_ID", "")
    folder = half_folder(building, args.half, args.part)
    tag = f"_{args.tag}" if args.tag else ""
    stem = f"{args.system}{tag}_run{args.run}"
    answers_path = folder / f"answers_{stem}.jsonl"
    if not answers_path.is_file():
        print(f"no answers at {answers_path}", file=sys.stderr)
        return 2
    keys = {
        json.loads(x)["qid"]: json.loads(x)
        for x in (folder / "keys.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    answers = [
        json.loads(x) for x in answers_path.read_text(encoding="utf-8").splitlines() if x.strip()
    ]
    rows = score_file(keys, answers)
    summary = summarise(rows)
    summary["false_match"] = false_match_rate(keys, answers)
    print_table(
        summary, f"{building} part {args.part} {args.half} · {args.system}{tag} · run {args.run}"
    )
    fm = summary["false_match"]
    print(
        f"scorer check: {fm['false_matches']} of {fm['trials']} answers were called supported "
        f"against another question's key (rate {fm['rate']})"
    )
    if args.hand:
        summary["hand"] = hand_agreement(rows, Path(args.hand))
        hd = summary["hand"]
        print(
            f"hand read: {hd['hand_read']} turns; scorer decided {hd['scorer_decided']}, agreed on "
            f"{hd['agree']} ({hd['agreement']}); abstained on {hd['abstained']}"
        )
        for d in hd["disagreements"]:
            print(
                f"  differs: {d['qid']}.{d['turn']} scorer {d['scorer']} hand {d['hand']} — {d['why']}"
            )
    if args.show:
        for r in rows:
            print(f"{r['qid']}.{r['turn']:<2} {r['label']:<4} {r['why']}")
    with (folder / f"scored_{stem}.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    (folder / f"summary_{stem}.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
