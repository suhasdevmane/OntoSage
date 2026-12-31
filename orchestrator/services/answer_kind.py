# -*- coding: utf-8 -*-
"""What kind of answer a turn gave, decided once, from facts the turn already recorded.

Plan of 24 December 2026, W1 (the typed result).

WHY ONE MORE NAME FOR A TURN
----------------------------
The parts already exist. `retrieval_outcome` names seven kinds of nothing, `turn_outcome`
says whether the machinery ran, the relevance check records its verdict, the referent gate
records what it could not find, and the publication and disclosure gates record what they
withheld. Each is read by the code next to it. Nothing reads them together, so nothing can
say of a finished turn the one thing a second attempt needs to know: **did this turn answer,
and if it did not, was that established or did a lookup simply come back empty?**

The keyed benchmark measured what that costs (bldg1, development half, three runs): of the
50 single-turn questions whose answer the data hold, the pipeline left 15 or 16 unanswered,
and on all 12 questions whose answer the data do not hold it refused correctly. To a reader,
and to the code, the two groups looked the same.

WHAT THIS MODULE DOES AND DOES NOT DO
-------------------------------------
It reads the bus and the final text and returns a kind, whether the kind is ESTABLISHED,
and the fact it rests on. It changes no answer and words nothing. `facts` and `classify` are
separate so the facts can be returned with an answer and the rule that reads them can be
measured, and changed, against answers already collected.

``established`` is the point. A refusal is established when a recorded fact stands behind
it: the referent gate did not find the place, a lane classified the nothing as "not
declared" or "no observations", a policy refused. A refusal with none of those is a lookup
that came back empty, and "the building does not hold this" may not be said on its strength.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Dict, Optional


class AnswerKind(str, Enum):
    """The kinds a finished turn can be told apart into."""

    ANSWERED = "answered"
    #: Answered, and the relevance check objected to how fully.
    IN_PART = "answered_in_part"
    #: The turn asked the reader a question back.
    NEEDS_A_CHOICE = "needs_a_choice"
    NOT_PERMITTED = "not_permitted"
    #: The place, thing or quantity asked about is not in the building's graph.
    NOT_IN_MODEL = "not_in_model"
    #: It is in the graph, its series was read, and the window asked about is empty.
    NO_ROWS_IN_WINDOW = "no_rows_in_window"
    #: No answer, and nothing on record establishes why there could not be one.
    DID_NOT_ANSWER = "did_not_answer"


#: Retrieval outcomes that establish an absence, and the kind each one is.
_ESTABLISHED_OUTCOMES = {
    "not_declared": AnswerKind.NOT_IN_MODEL,
    "no_observations": AnswerKind.NO_ROWS_IN_WINDOW,
    "access_restricted": AnswerKind.NOT_PERMITTED,
}

#: Retrieval outcomes that are the system's own failure. `retrieval_outcome` already says a
#: lane must never narrate these as absence (BUG-475); here they are a turn that did not answer.
_UNESTABLISHED_OUTCOMES = frozenset(
    {"reference_missing", "series_unresolved", "backend_unavailable", "insufficient_quality"}
)

#: The first sentence of an answer that declines in the model's own words. The response node
#: has the same test (`_DECLINE_FIRST_SENTENCE_RE`); it is restated here so a service does not
#: import the workflow module, and `tests/test_answer_kind.py` holds the two to one reading.
_DECLINE_FIRST_SENTENCE_RE = re.compile(
    r"^\W*(?:i['’]m\s+sorry|sorry|unfortunately|i\s+apologi[sz]e)\b"
    r"|\bthere\s+(?:is|are)\s+no\s+(?:[\w‑-]+\s+){0,4}?(?:sensors?|data|readings?|records?)\b",
    re.IGNORECASE,
)

#: Leads this codebase writes when it has no answer and `publication_gate.is_decline` does
#: not carry (the response node matches the same literals for the same reason, CAVEAT-952).
_DECLINE_LEADS = (
    "i couldn't answer that",
    "i couldn't look that up",
    "i could not find this in",
    "i couldn't put an answer together",
    "i could not put an answer together",
    "i couldn't find",
    "i could not find",
    "i did not find",
    "i didn't find",
    "i couldn't tie that question to",
)


def _declines(text: str) -> bool:
    """Whether the final text OPENS as having no answer. Wording only; never decides alone.

    Only the first sentence is read. `publication_gate.is_decline` looks for its markers
    anywhere, which is right for its purpose and wrong for this one: an answer that gives the
    mean and then notes "no readings after 15:40" has answered. The benchmark's own scorer
    made that mistake on unseen answers and called two right answers refusals (CAVEAT-1751).
    """
    body = (text or "").strip()
    if not body:
        return True
    low = body.lower().replace("’", "'")
    if low.lstrip("#>*- \n").startswith(_DECLINE_LEADS):
        return True
    first = re.split(r"(?<=[.!?])\s+|\n", body, maxsplit=1)[0]
    if _DECLINE_FIRST_SENTENCE_RE.search(first):
        return True
    try:
        from orchestrator.services.publication_gate import is_decline

        return bool(is_decline(first))
    except Exception:  # pragma: no cover - the gate module is plain Python
        return False


def _rows(payload: Any) -> int:
    """How many rows a lane result visibly holds; 0 when it holds none or is not a result."""
    if not isinstance(payload, dict):
        return 0
    for key in ("rows", "data", "results", "figures", "standardized"):
        value = payload.get(key)
        if isinstance(value, list):
            return len(value)
        if isinstance(value, dict):
            bindings = (value.get("results") or {}).get("bindings")
            if isinstance(bindings, list):
                return len(bindings)
            if value:
                return len(value)
    return 0


def _claim_counts(binding: Dict[str, Any]) -> Dict[str, Any]:
    """The claim binder's COUNTS, never its claims.

    The binder's report carries each claim with the sentence it came from; the evidence record
    already returns that. Copied here it was 6 kB on every answer (measured on the first live
    turn), on a value whose purpose is to be read by code.
    """
    if not binding:
        return {}
    counts = binding.get("counts") if isinstance(binding.get("counts"), dict) else {}
    completeness = binding.get("completeness")
    out: Dict[str, Any] = {
        "mode": str(binding.get("mode") or ""),
        "evidence_available": bool(binding.get("evidence_available")),
        "completeness": (
            str(completeness.get("status") or "") if isinstance(completeness, dict) else ""
        ),
    }
    for key in ("total", "bound", "derived", "unbound", "skipped"):
        if isinstance(counts.get(key), (int, float)):
            out[key] = counts[key]
    return out


def facts(results: Optional[Dict[str, Any]], text: str, intent: str = "") -> Dict[str, Any]:
    """The recorded facts a kind is decided from. Small, plain values only; never raises."""
    bus = results if isinstance(results, dict) else {}
    relevance = bus.get("relevance_gate") if isinstance(bus.get("relevance_gate"), dict) else None
    publication = bus.get("publication_decision")
    disclosure = bus.get("disclosure_decision")
    outcome = None
    try:
        from orchestrator.services.retrieval_outcome import from_state

        stamped = from_state(bus)
        if isinstance(stamped, dict):
            outcome = str(stamped.get("outcome") or "") or None
    except Exception:  # pragma: no cover - reading the bus must never cost an answer
        outcome = None
    turn = bus.get("turn_outcome") if isinstance(bus.get("turn_outcome"), dict) else {}
    binding = bus.get("claim_binding") if isinstance(bus.get("claim_binding"), dict) else {}
    return {
        "intent": str(intent or ""),
        "clarification": bool(bus.get("needs_clarification_payload"))
        or str(intent or "") == "clarification",
        "disclosure_refused": isinstance(disclosure, dict) and bool(disclosure.get("refused")),
        # A privacy class refused the question, or the policy decision point refused a lane.
        # Read from what those wrote, because such a refusal's WORDING is any refusal's.
        "policy_refused": bool(bus.get("privacy_refusal_result"))
        or any(
            key.endswith("_result") and isinstance(value, dict) and value.get("denied_by_policy")
            for key, value in bus.items()
        ),
        "publication_withheld": isinstance(publication, dict)
        and not bool(publication.get("published")),
        "relevance_label": str(relevance.get("label") or "") if relevance else "",
        "relevance_replaced": bool(relevance.get("replaced")) if relevance else False,
        "relevance_protected": bool(relevance.get("withheld_because")) if relevance else False,
        "referent": str(bus.get("referent_resolution") or ""),
        "referent_refused": bool(bus.get("referent_refusal_result")),
        "retrieval_outcome": outcome,
        "absence_corrected": bool(bus.get("absence_correction")),
        "machinery": str(turn.get("outcome") or ""),
        "error": bool(bus.get("error")),
        # How many figures the answer states and how many point at a row. Recorded for the
        # measurement only: no rule reads it yet.
        "claims": _claim_counts(binding),
        "rows": {
            name: _rows(bus.get(name))
            for name in ("sql_result", "aggregate_result", "analytics_result", "sparql_result")
            if _rows(bus.get(name))
        },
        "declines": _declines(text),
    }


def _kind(kind: AnswerKind, established: bool, why: str) -> Dict[str, Any]:
    return {"kind": kind.value, "established": established, "why": why}


def classify(known: Dict[str, Any]) -> Dict[str, Any]:
    """The kind of a turn, from `facts`. The earliest recorded fact that settles it wins."""
    if known.get("clarification"):
        return _kind(AnswerKind.NEEDS_A_CHOICE, True, "the turn asked the reader a question")
    if known.get("disclosure_refused"):
        return _kind(AnswerKind.NOT_PERMITTED, True, "a disclosure policy refused")
    if known.get("policy_refused"):
        return _kind(AnswerKind.NOT_PERMITTED, True, "a privacy or access policy refused")
    referent = known.get("referent") or ""
    if referent == "ambiguous":
        return _kind(AnswerKind.NEEDS_A_CHOICE, True, "the name matches more than one thing")
    if referent == "not_found" or known.get("referent_refused"):
        return _kind(AnswerKind.NOT_IN_MODEL, True, "the referent gate did not find what was named")
    outcome = known.get("retrieval_outcome")
    if outcome in _ESTABLISHED_OUTCOMES:
        return _kind(_ESTABLISHED_OUTCOMES[outcome], True, f"a lane classified it as {outcome}")
    if outcome in _UNESTABLISHED_OUTCOMES:
        return _kind(AnswerKind.DID_NOT_ANSWER, False, f"a lane classified it as {outcome}")
    if known.get("relevance_replaced"):
        label = known.get("relevance_label") or "off topic"
        return _kind(
            AnswerKind.DID_NOT_ANSWER, False, f"the relevance check replaced the draft ({label})"
        )
    if known.get("publication_withheld"):
        return _kind(AnswerKind.DID_NOT_ANSWER, False, "the answer was withheld unverified")
    if known.get("declines"):
        machinery = known.get("machinery") or ""
        if machinery not in ("", "ok"):
            return _kind(
                AnswerKind.DID_NOT_ANSWER, False, f"the turn's machinery reported {machinery}"
            )
        return _kind(
            AnswerKind.DID_NOT_ANSWER,
            False,
            "the text declines and no recorded fact establishes an absence",
        )
    if known.get("relevance_protected"):
        label = known.get("relevance_label") or "incomplete"
        return _kind(AnswerKind.IN_PART, False, f"the relevance check objected ({label})")
    return _kind(AnswerKind.ANSWERED, True, "an answer was given and nothing objected")


def worth_keeping(decided: Optional[Dict[str, Any]]) -> bool:
    """Whether an answer may be given again from the cache; ``decided`` is what `stamp` returned.

    The network was away for a minute, the turn ran out of time, and its answer said that asking
    again usually helps. It was kept, so for an hour asking again gave the same failure back
    (31 December 2026). What a turn could not find out is no fact about the building.
    """
    if not isinstance(decided, dict):
        return True
    known = decided.get("facts") if isinstance(decided.get("facts"), dict) else {}
    return (
        decided.get("kind") != AnswerKind.DID_NOT_ANSWER.value
        and str(known.get("machinery") or "ok") == "ok"
    )


def stamp(results: Optional[Dict[str, Any]], text: str, intent: str = "") -> Dict[str, Any]:
    """The kind of this turn with the facts it rests on, for the bus and the HTTP payload."""
    known = facts(results, text, intent)
    decided = classify(known)
    if decided["kind"] == AnswerKind.NOT_PERMITTED.value:
        # This value is returned to the asker. A refusal that came with "sql_result: 212"
        # would tell them how many rows exist behind the policy that refused them.
        known = {**known, "rows": {}, "claims": {}}
    return {**decided, "facts": known}
