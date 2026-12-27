"""Have a model write part B's sealed wordings, checked but never shown.

    docker exec -e PYTHONPATH=/app -w /app ontosage-orchestrator \\
        python -m scripts.keyed_bench.write_sealed_wordings

Whoever changes the system must not know how the sealed half words its questions, so neither the
person nor the assistant doing the work writes them. The model the building runs on is given each
class's meaning, its slots and the development wordings to stay away from. Every wording is
checked (every slot once, no other slot, not a development wording) and the file goes to
``outputs/keyed_bench/_sealed/``, which is outside the repository. Only counts are printed.

A LIMIT TO STATE WITH ANY RESULT: the wordings come from the same model that answers them, which
may find them easier to read than a person's. The owner is asked to read and edit them before the
sealed run (plan of 24 December 2026, section 6).
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from typing import Any, Dict, List

from .generate import phrasings_file
from .part_b import _SLOTS

MEANING: Dict[str, str] = {
    "which_records": "which entries of a register (records) hold a given value in a given field",
    "which_rooms": "which rooms of one floor averaged above a limit for a quantity, between two "
    "times on a date",
    "rank_rooms": "which single room of a floor had the highest or lowest (order) average of a "
    "quantity between two times on a date",
    "compare_days": "on which of two dates one room's average of a quantity, between the same two "
    "times, was higher",
    "events_count": "how many events happened in a period; events is a plural noun, verb a past "
    "tense verb that goes with it, when a phrase such as 'on 3 May 2026'",
    "events_in_room": "how many events one room had; when is a phrase such as 'on 3 May 2026'",
    "timetable_count": "how many timetabled sessions (records) a room has on a date",
    "timetable_start": "what time the first timetabled session in a room starts on a date",
    "timetable_what": "which sessions are timetabled in a room on a date",
    "where_is": "where in the building a facility is; a_thing already has its article",
    "who_contact": "who to contact about a topic, such as a fault to report",
    "no_facility": "where in the building a facility is; a_thing already has its article",
    "no_asset": "the date a piece of the building's equipment was last serviced",
    "talk_first": "a statistic (stat) of a quantity in a room between two times on a date",
    "talk_day_before": "a short follow-up asking for the same thing one day earlier",
    "talk_which_day": "a short follow-up asking on which of those two days it was higher",
    "talk_correction": "a short follow-up saying the speaker meant another room, place_b",
    "talk_highest": "a short follow-up asking for the maximum in that same room and period",
    "register_last": "the date something (label) was last done; done is a past participle",
    "talk_next_due": "a short follow-up asking when that same thing is next due",
    "amenity_on_floor": "whether a floor has a facility; a_amenity already has its article",
    "talk_other_floor": "a short follow-up asking the same about another floor",
}

PROMPT = """Write three different ways a person in a building would type this question to an assistant.

What it asks: {meaning}
It must contain each of these slots exactly once, written exactly like this: {slots}
Do not use any other text in curly brackets.
Vary the three: one short and casual, one a full polite sentence, one as a busy professional would type it.
Do not repeat or lightly edit any of these wordings: {avoid}

Reply with a JSON list of three strings and nothing else."""


def problem(text: Any, slots: List[str], avoid: List[str]) -> str:
    """Why a wording cannot be used, or ""."""
    if not isinstance(text, str) or not 4 <= len(text) <= 220:
        return "length"
    if sorted(re.findall(r"\{([^{}]*)\}", text)) != sorted(slots):
        return "slots"
    words = set(re.findall(r"[a-z]+", text.lower()))
    for other in avoid:
        theirs = set(re.findall(r"[a-z]+", other.lower()))
        if len(words & theirs) / max(1, len(words | theirs)) > 0.8:
            return "a development wording"
    return ""


async def write() -> int:
    """Write the file, or say which classes could not be worded."""
    from orchestrator.llm_manager import llm_manager

    target = phrasings_file("sealed", "b")
    if target.is_file():
        print(f"{target.name}: already written; left as it is")
        return 0
    dev = json.loads(phrasings_file("dev", "b").read_text(encoding="utf-8"))
    refused: Dict[str, int] = {}
    gate = asyncio.Semaphore(4)

    async def word(klass: str, slots: List[str]) -> List[str]:
        kept: List[str] = []
        for attempt in range(5):
            shown = ", ".join("{" + s + "}" for s in slots) or "(none)"
            async with gate:
                reply = await llm_manager.generate(
                    PROMPT.format(
                        meaning=MEANING[klass], slots=shown, avoid=json.dumps(dev[klass])
                    ),
                    temperature=0.4 + 0.15 * attempt,
                )
            found = re.search(r"\[.*\]", str(reply), re.S)
            try:
                candidates = json.loads(found.group(0)) if found else []
            except ValueError:
                candidates = []
            for text in candidates:
                why = problem(text, slots, dev[klass] + kept)
                if why:
                    refused[why] = refused.get(why, 0) + 1
                elif len(kept) < 3:
                    kept.append(text.strip())
            if len(kept) == 3:
                break
        return kept

    written = await asyncio.gather(*(word(k, slots) for k, slots in _SLOTS.items()))
    out = dict(zip(_SLOTS, written))
    short = {k: len(v) for k, v in out.items() if len(v) < 3}
    if short:
        print(f"too few usable wordings, nothing written: {short}")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{target.name}: {len(out)} classes, 3 wordings each; refused {refused}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(write()))
