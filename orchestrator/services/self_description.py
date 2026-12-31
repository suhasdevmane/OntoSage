"""Answer questions about OntoSage itself, from what it is actually configured to do.

Why this exists
---------------
"What can you do?" and "How do you work?" were reaching the open-domain answerer,
which has no knowledge of this system and supplied a plausible-sounding substitute.
Observed live: "How do you work?" replied *"I'm a large-language model built by
OpenAI"* — flatly wrong — and "What can you do?" offered guidance on BACnet, Modbus
and ISO 50001 while naming none of the things OntoSage actually does. "What is
OntoSage?" only worked by accident, because one building's governance document
happens to mention it; on a building without that document it would fail.

This is the same failure as BUG-123, in a new place: a question the system cannot
ground, answered anyway.

How the answer is grounded
--------------------------
Nothing here is a written-out blurb, because prose drifts from the system the
moment anyone changes it. Every part is read from live configuration:

  * what you can ask   → the INTENT REGISTRY, which already merges per-building
                         overlays, so a building that adds an intent gains it here
  * how it works       → the ontosage:SourceType terms in the shared schema, which
                         are the definition of what an answer may be grounded in
  * what it knows HERE → counts computed from the active building's own graph

So the answer differs per building because the building differs, and adding a
capability updates it without anyone remembering to edit a paragraph.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from shared.utils import get_logger

logger = get_logger(__name__)

# Questions about the assistant rather than the building. Kept tight: "what can
# you tell me about the chiller?" is about the building and must not land here.
_SELF_RE = re.compile(
    r"\bwhat (?:is|are) (?:ontosage|you)\b"
    r"|\bwho are you\b"
    r"|\bwhat (?:can|could) you (?:do|help|answer|tell me)\b(?!\s+about\s+(?:the|this)\s+\w)"
    r"|\bwhat do you (?:do|support|know how|offer)\b"
    r"|\bhow (?:do|does) (?:you|ontosage|this system|it) work\b"
    r"|\bwhat (?:kind|sort|type)s? of (?:questions?|things?) can i ask\b"
    r"|\bwhat are your (?:capabilities|features|abilities)\b"
    r"|\bwhat (?:questions?|else) can i ask\b"
    # "what can I ask you?" -- the first thing a trial user types (battery c20, 2026-10-02);
    # it reached general_knowledge and was declined. The pronoun keeps "what can I ask about
    # the building" where it is.
    r"|\bwhat (?:can|could|do|should) i ask you\b"
    # "What kind of user friendly features do you have?" — asked of the assistant, answered live
    # as a general chatbot ("I can summarize long documents, translate text, generate ideas"),
    # which is neither this system nor this building (2026-09-19). The pronoun is required, so
    # "what kind of sensors does the building have?" is untouched.
    r"|\bwhat (?:kind|sort|type)s? of\b[^?.!]{0,40}"
    r"\b(?:features?|capabilit\w+|abilit\w+|functions?|tools?|options?|commands?)\b"
    r"[^?.!]{0,20}\b(?:do|can|have)\s+you\b"
    r"|\bwhat\b[^?.!]{0,30}\b(?:features?|capabilit\w+|abilit\w+|functions?)\b"
    r"[^?.!]{0,15}\bdo you have\b"
    r"|\bintroduce yourself\b|\btell me about ontosage\b"
    # "QUESTIOND ABOUT UR SELF" was answered "I'm ChatGPT, developed by OpenAI".
    r"|\babout\s+(?:yo)?ur\s?-?self\b",
    re.IGNORECASE,
)

# Intent names that are plumbing rather than something a person would ask for.
#
# H3 (QA-trial plan, 2026-10-04): this list held five names for weeks while the number of
# INTERNAL deterministic-rule-only intents (declared as such in their own
# intent_definitions.yaml description -- "do not classify into this") grew to ten, so the
# five not listed here fell through `_capabilities()`'s "Other" bucket and printed their raw
# internal name to a reader asking "what can I ask you?" -- measured live, 2026-10-02,
# 11 names (13 as of this session's own fact_conflict addition). Every intent below is one
# the classifier is never asked to pick; a GENUINE capability among them (what you said
# earlier, which source is right) gets its own hand-written bullet in `describe()` instead
# of its bare intent name, the same way D14 added "How I know" for provenance.
_NOT_USER_FACING = {
    "general",
    "greeting",
    "clarification",
    "planner",
    "self_description",
    "privacy_refusal",
    "scope_boundary",
    "general_guidance",
    "session_recall",
    "fact_conflict",
    # BUG-1450 (2026-10-07): a comfort-HISTORY stand-down of readiness_check, never
    # classified directly. Its decline is worded inline in _comfort_history_node, not as a
    # standing capability a reader would ask for by name.
    "comfort_history",
}

# Grouped so the list reads as capabilities rather than as internal labels. An intent
# missing from every group still appears, under "Other" — the grouping is presentation,
# never a filter, so a new intent cannot be silently hidden; it can only be MISNAMED by
# landing in "Other" instead of a real group, which is what _NOT_USER_FACING above and the
# test deriving this list from the live registry both exist to catch.
_GROUPS: List[tuple] = [
    ("Live sensor data", ("sensor_data", "trend", "forecast", "visualization", "export")),
    (
        "Analysis",
        (
            "analytics",
            "compare",
            "anomaly",
            "compliance",
            "recommend",
            "report",
            "deliberate",
            "diagnosis",
        ),
    ),
    (
        "The building's structure",
        ("metadata", "discovery", "spatial_query", "floor_plan", "observability"),
    ),
    ("Facilities and policies", ("capability", "automation_capability", "asset_state")),
    (
        "Reporting a problem",
        ("maintenance", "complaint", "safety_report", "feedback", "suggestion"),
    ),
    ("Alerts and control", ("alert", "control", "preference_management")),
    ("Bookings and records", ("events", "register", "readiness_check", "lab_booking")),
]


# H3 (TRIAL_TRACKER, 2026-10-06): what a first-time tester sees before asking anything. Each
# is a question the GOOD_ANSWER label was given to in docs/phase0/demo_rehearsal_2026-09-18_
# run3_read.jsonl, phrased without any building's room numbers, floors or names. The label is
# a hand read of one run, not a guarantee for every ask -- the wording is a starting point.
SUGGESTED_PROMPTS: Tuple[str, ...] = (
    "Where's the coolest place to work in the building right now?",
    "Which room in the building is the quietest right now?",
    "How many open work orders are there, and which are overdue?",
    "Which floor is the warmest right now?",
    "Which shutters or doors fail open versus fail locked on power loss?",
    "Is it stuffy anywhere in the building?",
)


def suggested_prompts() -> List[str]:
    """Six starting questions for a first-time user, none naming an internal lane."""
    return list(SUGGESTED_PROMPTS)


def is_self_question(query: str) -> bool:
    """True when the user is asking about the assistant, not about the building."""
    q = (query or "").strip()
    return bool(q) and bool(_SELF_RE.search(q))


def _capabilities(registry: Any) -> List[tuple]:
    """(group, [intent names]) from the LIVE registry, including building overlays."""
    try:
        available = {i.name for i in registry.intents if i.name.lower() not in _NOT_USER_FACING}
    except Exception as e:
        logger.warning(f"[self_description] intent registry unavailable: {e}")
        return []

    out, claimed = [], set()
    for label, names in _GROUPS:
        present = [n for n in names if n in available]
        if present:
            out.append((label, present))
            claimed.update(present)
    leftover = sorted(available - claimed)
    if leftover:
        out.append(("Other", leftover))
    return out


def _pretty(name: str) -> str:
    return name.replace("_", " ")


#: Fact labels the caller computes, in the words a non-administrator reads them in. The
#: precise labels ("Sensors in the ontology") are kept for an administrator, who needs to know
#: which count is which; everyone else gets the same figure without the implementation.
_PLAIN_FACT_LABELS: Dict[str, str] = {
    "Sensors in the ontology": "Sensors in the building model",
    "Instrumented points": "Readings and settings described",
}


def _plain_fact(label: str, value: Any) -> Tuple[str, Any]:
    """(label, value) as a non-administrator should read them."""
    if label in _PLAIN_FACT_LABELS:
        return _PLAIN_FACT_LABELS[label], value
    if label == "Connected databases":
        # The values are store keys ("database1, database2") — meaningless to anyone who did
        # not configure them. The count is the fact a reader can use.
        n = len([v for v in str(value).split(",") if v.strip()])
        return "Connected data sources", f"{n:,}"
    return re.sub(r"\bontology\b", "building model", label, flags=re.IGNORECASE), value


def _plain_source(label: str) -> str:
    """A grounding-source label without its implementation: "Knowledge graph (SPARQL/GraphDB)"
    -> "Knowledge graph", "Building ontology (triples)" -> "Building model"."""
    text = re.sub(r"\s*\([^)]*\)", "", label).strip()
    return re.sub(r"\bontology\b", "model", text, flags=re.IGNORECASE)


def describe(
    registry: Any,
    building_name: str,
    facts: Optional[Dict[str, Any]] = None,
    source_types: Optional[List[str]] = None,
    for_admin: bool = False,
) -> str:
    """Compose the answer. ``facts`` and ``source_types`` are read from the live building.

    ``for_admin`` keeps the implementation terms — TTL, SPARQL, the ontology, store keys —
    and how to load a building with no data. Every other reader gets the same description in
    plain words and is never told to add or register anything (2026-09-17 user decision). The
    default is the plain form, so a caller that does not know who is reading fails toward it.
    """
    facts = facts or {}
    # WHAT ONTOSAGE IS does not change when the building changes. Saying "I am a
    # conversational layer over <this building>" made the identity sound like a
    # product built for one site; the building is what it is CONNECTED to, not what
    # it IS. The identity below is therefore constant on every building — including
    # one onboarded today with no data yet — and the site appears only under what is
    # currently connected.
    if for_admin:
        lines = [
            "I'm **OntoSage** — a building-agnostic framework for asking a building "
            "questions in plain English. I'm not built for any one site: connect a "
            "building's knowledge graph, point me at the databases holding its sensor "
            "readings, and I answer questions about it. Onboarding a new building is "
            "configuration and data — a TTL describing what exists, database credentials, "
            "optionally floor plans and documents — with no code changes.\n",
            "I'm meant for whoever needs to ask: facility managers, occupants, "
            "researchers, sustainability and safety officers, executives, visitors and "
            "administrators. You need no knowledge of SPARQL, SQL or the building's "
            "schema — everyday words are resolved to whatever the building actually "
            "calls things.\n",
            "**How I answer**\n",
            "Every answer is traced to a source rather than generated from memory. I look "
            "up what exists in the building's ontology, read live values from the "
            "databases those sensors are registered in, and compute anything that needs "
            "calculating. If the thing you asked about isn't in the connected building's "
            "model, I say so instead of giving you a number that looks right.\n",
        ]
    else:
        lines = [
            "I'm **OntoSage** — a building-agnostic framework for asking a building "
            "questions in plain English. I'm not built for any one site: I work from a "
            "building's own description of itself and the readings from its sensors, and "
            "answer questions about it. Connecting a different building is a matter of "
            "setup, with no code changes.\n",
            "I'm meant for whoever needs to ask: facility managers, occupants, "
            "researchers, sustainability and safety officers, executives, visitors and "
            "administrators. You don't need to know how the building's data is stored — "
            "everyday words are matched to whatever the building actually calls things.\n",
            "**How I answer**\n",
            "Every answer is traced to a source rather than generated from memory. I look "
            "up what exists in the building's own records, read live values from its "
            "sensors, and compute anything that needs calculating. If the thing you asked "
            "about isn't recorded for this building, I say so instead of giving you a "
            "number that looks right.\n",
        ]

    if source_types:
        shown = sorted(
            dict.fromkeys(source_types if for_admin else (_plain_source(s) for s in source_types))
        )
        lines.append("I can ground an answer in: " + ", ".join(shown) + ".\n")

    groups = _capabilities(registry)
    if groups:
        lines.append("**What you can ask me**\n")
        for label, names in groups:
            lines.append(f"- **{label}** — {', '.join(_pretty(n) for n in names)}")
        lines.append("")
        # D14 (QA-trial plan, 2026-10-04): the only place that enumerates what this
        # system can do said nothing about provenance -- the only route to it was
        # guessing a phrasing the detector happens to recognise (D7). One line,
        # multiplying D7's value for free.
        lines.append(
            "- **How I know** — ask how I know something, or which sources an answer used\n"
        )
        # H3: session_recall and fact_conflict are real capabilities, routed by a
        # deterministic rule rather than the classifier -- they get a plain bullet here
        # instead of leaking their internal lane name under "Other".
        lines.append("- **What we discussed** — ask what you said earlier in this conversation\n")
        lines.append(
            "- **Which is right** — ask which of two things I told you, or two things "
            "this building's own records state, is correct\n"
        )

    # The connected building goes LAST and is clearly framed as the current
    # connection, so the capabilities above read as the framework's and not as one
    # site's. A building with nothing loaded yet simply shows no figures.
    if building_name:
        lines.append(f"**Currently connected to: {building_name}**\n")
        if facts:
            for label, value in facts.items():
                if value:
                    if not for_admin:
                        label, value = _plain_fact(label, value)
                    lines.append(f"- {label}: **{value}**")
        elif for_admin:
            lines.append(
                "- No data loaded yet — add a TTL describing the building and register "
                "a database for its readings, and the questions above become answerable."
            )
        else:
            lines.append(
                "- No data loaded yet, so I can't answer questions about this building's "
                "figures at the moment."
            )
        lines.append("")

    lines.append(
        "*Everything above is read from my own configuration and the connected "
        "building's data, not from a fixed script — connect a different building and "
        "the capabilities stay the same while the figures change.*"
    )
    return "\n".join(lines)
