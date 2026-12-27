# -*- coding: utf-8 -*-
"""BUG-200: a fault STATEMENT must be filed, not summarised.

"The toilet on floor 1 is leaking." is someone reporting a problem. The word
"report" sits in the same semantic neighbourhood as the summary-generation
intent, so the classifier reaches for it and produces an executive summary
*about* the leak. The intake override that exists to catch exactly this only
ran for a short allow-list of intents, and "report" was not among them — so the
one misclassification most likely to happen was the one not rescued, and
nothing recorded the fault.
"""

from __future__ import annotations

import pytest

from orchestrator.services.routing_contract import _r_report_intake
from orchestrator.services.semantic_router import SemanticRouter

pytestmark = pytest.mark.unit


class _Ctx:
    """Minimal stand-in for the rule context: intent, query, and the guards."""

    def __init__(self, intent, query):
        self.intent = intent
        self.query = query
        self.ql = query.lower()
        self.sr = SemanticRouter


STATEMENTS = [
    ("The toilet on floor 1 is leaking.", "maintenance"),
    ("the light in RM101 is broken", "maintenance"),
    ("Suggestion: add more bike racks", "suggestion"),
]

REPORT_REQUESTS = [
    "give me a report on energy use",
    "generate a summary report for floor 2",
    "report on CO2 last week",
    "I need a report of all anomalies",
    "show me the monthly report",
]


class TestAFaultStatementIsRescued:
    @pytest.mark.parametrize("query,kind", STATEMENTS)
    def test_misclassified_as_report_it_still_goes_to_intake(self, query, kind):
        assert _r_report_intake(_Ctx("report", query)) == kind

    @pytest.mark.parametrize("query,kind", STATEMENTS)
    def test_the_previously_covered_intents_still_work(self, query, kind):
        for intent in ("capability", "general", "metadata", None):
            assert _r_report_intake(_Ctx(intent, query)) == kind


class TestAGenuineReportRequestIsLeftAlone:
    @pytest.mark.parametrize("query", REPORT_REQUESTS)
    def test_the_summary_lane_is_not_hijacked(self, query):
        """The rescue is conditional on intake detection, which these do not trip."""
        assert SemanticRouter.report_intake_intent(query) is None
        assert _r_report_intake(_Ctx("report", query)) is None


class TestUnrelatedIntentsAreStillExcluded:
    @pytest.mark.parametrize("intent", ["sensor_data", "analytics", "control", "floor_plan"])
    def test_widening_did_not_open_the_gate_generally(self, intent):
        """A data or control question is never re-routed to intake."""
        assert _r_report_intake(_Ctx(intent, "The toilet on floor 1 is leaking.")) is None


@pytest.mark.parametrize(
    "said, kind, asks_what",
    [
        ("log a fault for it then", "maintenance", True),
        ("Log a fault for Room 5.01.", "maintenance", True),
        ("can you report this for me?", "maintenance", True),
        ("Could you log a fault for the coldest room?", "maintenance", True),
        ("log a fault for the radiator in the meeting room", "maintenance", False),
        ("ok, file a complaint", "complaint", True),
        ("file a complaint about the noise in 3.08", "complaint", False),
        ("log a fault: the radiator in 4.53 is cold", "maintenance", False),
        ("raise a ticket, the lift is stuck", "maintenance", False),
        ("I want to report a problem with the projector in 0.01", "maintenance", False),
    ],
)
def test_an_order_to_log_a_report_is_one(said, kind, asks_what):
    """It was answered "I cannot log a fault", by an assistant that records them."""
    from orchestrator.services import report_statement as rs

    assert rs.order_to_log(said) == kind
    assert SemanticRouter.report_intake_intent(said) == kind
    assert (rs.clarification_for(said) == rs.NOTHING_SAID_REPLY) is asks_what


@pytest.mark.parametrize(
    "said",
    [
        "can I report a fault?", "How do I report a fault?", "report on energy", "open a window",
        "report this week's energy", "log in to the portal", "which faults were reported?",
        "open it", "record temperatures in 5.01",
    ],
)  # fmt: skip
def test_what_only_sounds_like_an_order_to_log_is_not(said):
    from orchestrator.services import report_statement as rs

    assert rs.order_to_log(said) == "" and rs.clarification_for(said) is None
