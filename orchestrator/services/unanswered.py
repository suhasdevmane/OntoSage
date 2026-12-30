# -*- coding: utf-8 -*-
"""The questions people asked and got no answer to, for the person who can add what is missing.

A building's next file is best chosen by what was asked for and not found. Each turn keeps the kind
of answer it gave (``answer_kind.py``) in ``turn_memory``; this counts the ones that fell short,
the same question once however often it was asked. It says nothing about who asked.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from orchestrator.services.pii_redaction import redact_pii

#: What each kind of shortfall means, and where in the console it is put right.
WHY: Dict[str, Dict[str, str]] = {
    "not_in_model": {
        "says": "The building's model has no such thing",
        "do": "Add it to the model, or add another name people use for it",
        "open": "model",
    },
    "not_held": {
        "says": "Nothing that the building holds says it",
        "do": "Write the answer on the Ontology page, or add a register or a document that says it",
        "open": "ontology",
    },
    "no_rows_in_window": {
        "says": "There are no readings for that time",
        "do": "Load the readings, or check that the sensor still reports",
        "open": "readings",
    },
    "did_not_answer": {
        "says": "No source had an answer",
        "do": "Add a register or a document that says it",
        "open": "records",
    },
    "took_too_long": {
        "says": "The answer took too long and was given up",
        "do": "Ask it again. If it happens often, choose a faster model or a computer with more power",
        "open": "ai",
    },
    "answered_in_part": {
        "says": "Only a part was answered",
        "do": "Look at what the answer says is missing",
        "open": "records",
    },
}

_COLUMN = "ALTER TABLE turn_memory ADD COLUMN IF NOT EXISTS outcome JSONB"


#: "The building's records do not list a prayer room", "the supplier is not recorded".
_NOT_HELD_RE = re.compile(
    r"\b(?:do(?:es)?\s+not|don['\u2019]t|doesn['\u2019]t)\s+(?:\w+\s+)?"
    r"(?:records?|list|mention|contain|hold|say|state|include|have|show|give|specify|name)\b"
    r"|\b(?:is|are)\s+(?:not|n['\u2019]t)\s+(?:\w+\s+)?"
    r"(?:recorded|listed|mentioned|held|stated|documented|named|specified)\b"
    r"|\bno\s+[^.;:]{2,60}?\s(?:is|are|was|were)\s+(?:recorded|listed|mentioned|documented|held)\b"
    r"|\b(?:is|are|has|have|holds?|found)\s+no\s+(?:\w+\s+)?(?:records?|information|mention|entry|details?)\b",
    re.IGNORECASE,
)


def _only_says_it_is_not_held(results: Dict[str, Any], said: str) -> bool:
    """Whether a turn searched, found the nearest there is, and said that it is not what was asked.

    Such a turn is an answer ("there is no prayer room on record"), and it is also the best hint
    there is of what to add. An answer read from a register or from readings is never one: "the
    records list no open work order" tells what was asked.
    """
    if not ((results or {}).get("evidence_record") or {}).get("only_searched"):
        return False
    first = re.split(r"(?<=[.!?])\s+|\n", (said or "").strip(), maxsplit=1)[0]
    return bool(_NOT_HELD_RE.search(first))


def outcome_of(results: Dict[str, Any], said: str = "") -> str:
    """What a turn keeps of the kind of answer it gave, as JSON text, or ''."""
    kind = (results or {}).get("answer_kind")
    if not isinstance(kind, dict) or not kind.get("kind"):
        return ""
    kept = {k: kind.get(k) for k in ("kind", "established")}
    if kept["kind"] == "answered" and _only_says_it_is_not_held(results, said):
        kept["lacks"] = "not_held"
    return json.dumps(kept)


def _same(question: str) -> str:
    """A question as it is counted: small letters, no closing marks."""
    return re.sub(r"\s+", " ", re.sub(r"[?!.]+\s*$", "", question.strip().lower()))


def gathered(rows: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """The same question once, with how often and when it was last asked, most often first."""
    held: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        said = row["outcome"]
        said = json.loads(said) if isinstance(said, str) else said
        known = WHY.get(str((said or {}).get("lacks") or (said or {}).get("kind")))
        if known is None:
            continue
        question = redact_pii(row["user_query"].strip())[0][:300]
        one = held.setdefault(_same(question), {"question": question, "times": 0, **known})
        one["times"] += 1
        at = row["created_at"].isoformat(timespec="minutes")
        one["last"] = max(one.get("last", ""), at)
    out = sorted(held.values(), key=lambda q: q["last"], reverse=True)
    return sorted(out, key=lambda q: -q["times"])[:limit]


async def questions(pool: Any, days: int = 30, limit: int = 100) -> Dict[str, Any]:
    """The questions of the last days that fell short, and how many were asked in all."""
    async with pool.acquire() as conn:
        await conn.execute(_COLUMN)
        counted = await conn.fetchrow(
            "SELECT COUNT(*) AS asked, COUNT(outcome) AS kept FROM turn_memory "
            "WHERE created_at > NOW() - make_interval(days => $1)",
            days,
        )
        rows = await conn.fetch(
            "SELECT user_query, outcome, created_at FROM turn_memory WHERE "
            "COALESCE(outcome->>'lacks', outcome->>'kind') = ANY($1) AND created_at > NOW() - make_interval(days => $2) "
            "ORDER BY created_at DESC LIMIT 5000",
            list(WHY),
            days,
        )
    return {
        "days": days,
        "asked": counted["asked"],
        "with_outcome": counted["kept"],
        "fell_short": len(rows),
        "questions": gathered([dict(r) for r in rows], limit),
    }
