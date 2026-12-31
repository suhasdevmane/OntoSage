"""The kind of answer a turn gave is decided from recorded facts, and says if it is established.

Plan of 24 December 2026, W1. The benchmark found the pipeline refusing 15 or 16 of 50
questions whose answer the data hold, and refusing correctly on all 12 whose answer they do
not. This module is what tells the two apart, so every rule has a case on each side.
"""

import pytest

from orchestrator.services import answer_kind as ak

pytestmark = pytest.mark.unit

ANSWER = "The average temperature in Room 7.31 in the period was 23.0 °C."
DECLINE = "I'm sorry, but I don't have any data for that sensor, so I can't tell you."


def _kind(results, text=ANSWER, intent="sensor_data"):
    return ak.stamp(results, text, intent)


def test_an_answer_nothing_objected_to_is_answered():
    out = _kind({"sql_result": {"rows": [1, 2, 3]}})
    assert (out["kind"], out["established"]) == ("answered", True)
    assert out["facts"]["rows"] == {"sql_result": 3}


def test_a_question_back_to_the_reader_is_a_choice_not_a_refusal():
    assert (
        _kind({"needs_clarification_payload": {"options": ["a", "b"]}})["kind"] == "needs_a_choice"
    )
    assert _kind({}, "Which room do you mean?", intent="clarification")["kind"] == "needs_a_choice"
    assert _kind({"referent_resolution": "ambiguous"}, DECLINE)["kind"] == "needs_a_choice"


def test_a_place_the_referent_gate_did_not_find_is_established_as_not_in_the_model():
    out = _kind({"referent_resolution": "not_found"}, "Room 9.95 is not in this building.")
    assert (out["kind"], out["established"]) == ("not_in_model", True)
    refused = _kind({"referent_refusal_result": {"kind": "referent_not_found"}}, DECLINE)
    assert (refused["kind"], refused["established"]) == ("not_in_model", True)


@pytest.mark.parametrize(
    "outcome, kind, established",
    [
        ("not_declared", "not_in_model", True),
        ("no_observations", "no_rows_in_window", True),
        ("access_restricted", "not_permitted", True),
        ("reference_missing", "did_not_answer", False),
        ("series_unresolved", "did_not_answer", False),
        ("backend_unavailable", "did_not_answer", False),
        ("insufficient_quality", "did_not_answer", False),
    ],
)
def test_a_classified_nothing_is_established_only_when_it_is_the_buildings(
    outcome, kind, established
):
    results = {"sparql_result": {"retrieval_outcome": {"outcome": outcome}}}
    out = _kind(results, "There is nothing to read.")
    assert (out["kind"], out["established"]) == (kind, established)
    assert outcome in out["why"]


def test_a_policy_refusal_is_not_permitted():
    out = _kind({"disclosure_decision": {"refused": True, "policy_iri": "p"}}, DECLINE)
    assert (out["kind"], out["established"]) == ("not_permitted", True)


@pytest.mark.parametrize(
    "results",
    [
        {"privacy_refusal_result": {"formatted_response": "I can't say where a person is."}},
        {"sql_result": {"success": False, "denied_by_policy": "bldg:OccupantPolicy"}},
        {"sparql_result": {"denied_by_policy": "bldg:OccupantPolicy", "results": {"data": []}}},
    ],
)
def test_a_privacy_or_access_refusal_is_established_whatever_its_wording(results):
    """Such a refusal reads like any other; left unestablished it would be looked at again."""
    out = _kind(results, DECLINE)
    assert (out["kind"], out["established"]) == ("not_permitted", True)
    assert out["facts"]["policy_refused"] is True
    assert _kind({"sql_result": {"success": True}}, DECLINE)["facts"]["policy_refused"] is False


def test_a_draft_the_relevance_check_replaced_did_not_answer():
    results = {"relevance_gate": {"label": "OFF_TOPIC", "replaced": True, "lane": "register"}}
    out = _kind(results, "I couldn't put an answer together that addresses what you asked.")
    assert (out["kind"], out["established"]) == ("did_not_answer", False)
    assert "OFF_TOPIC" in out["why"]


def test_an_objection_that_did_not_replace_the_answer_is_an_answer_in_part():
    results = {
        "relevance_gate": {
            "label": "INCOMPLETE",
            "replaced": False,
            "withheld_because": "figures computed in the store",
        }
    }
    out = _kind(results)
    assert (out["kind"], out["established"]) == ("answered_in_part", False)


def test_a_withheld_answer_did_not_answer():
    results = {"publication_decision": {"published": False, "reason": "verification failed"}}
    assert _kind(results, "I couldn't verify that figure.")["kind"] == "did_not_answer"


@pytest.mark.parametrize(
    "text",
    [
        DECLINE,
        "I did not find any atrium amplifier in the building's service schedule records.",
        "I couldn't put an answer together from the building's records.",
        "There are no CO2 sensors recorded for that room.",
        "",
    ],
)
def test_a_decline_with_no_fact_behind_it_is_not_established(text):
    out = _kind({}, text)
    assert (out["kind"], out["established"]) == ("did_not_answer", False)
    assert "no recorded fact" in out["why"]


def test_a_caveat_after_an_answer_is_not_a_decline():
    text = (
        "The mean noise level was 60.1 dB. No readings were available after 15:40, so the "
        "average covers only the period with data."
    )
    out = _kind({"sql_result": {"rows": [1]}}, text)
    assert out["kind"] == "answered" and out["facts"]["declines"] is False


def test_the_claim_counts_travel_with_the_facts():
    binding = {
        "mode": "record",
        "evidence_available": True,
        "completeness": {"status": "complete", "reason": "", "enforceable": True},
        "counts": {"total": 3, "bound": 2, "derived": 0, "unbound": 1, "skipped": 0, "numeric": 1},
        # The binder also returns each claim with its sentence. None of that is copied.
        "claims": [{"raw": "24", "sentence": "the average was 24"}],
        "evidence": {"available": True, "lanes": {"sql_result": 60}},
    }
    out = _kind({"claim_binding": binding})
    assert out["facts"]["claims"] == {
        "mode": "record",
        "evidence_available": True,
        "completeness": "complete",
        "total": 3,
        "bound": 2,
        "derived": 0,
        "unbound": 1,
        "skipped": 0,
    }
    assert _kind({})["facts"]["claims"] == {}


def test_a_decline_after_the_machinery_failed_says_so():
    out = _kind({"turn_outcome": {"outcome": "timeout"}}, DECLINE)
    assert out["kind"] == "did_not_answer" and "timeout" in out["why"]


def test_the_earliest_fact_wins():
    results = {
        "referent_resolution": "not_found",
        "relevance_gate": {"label": "OFF_TOPIC", "replaced": True},
        "publication_decision": {"published": False},
    }
    assert _kind(results, DECLINE)["kind"] == "not_in_model"
    results["needs_clarification_payload"] = {"options": ["a"]}
    assert _kind(results, DECLINE)["kind"] == "needs_a_choice"


@pytest.mark.parametrize(
    "results", [None, [], "text", {"relevance_gate": "broken"}, {"sql_result": 7}]
)
def test_it_never_raises_on_what_it_is_handed(results):
    out = ak.stamp(results, ANSWER, "sensor_data")
    assert out["kind"] == "answered" and isinstance(out["facts"], dict)


def test_the_first_sentence_test_is_the_response_nodes_own():
    from orchestrator.workflow import _orchestrator as node

    assert ak._DECLINE_FIRST_SENTENCE_RE.pattern == node._DECLINE_FIRST_SENTENCE_RE.pattern
    assert ak._DECLINE_FIRST_SENTENCE_RE.flags == node._DECLINE_FIRST_SENTENCE_RE.flags


def test_a_policy_refusal_does_not_return_how_many_rows_were_behind_it():
    results = {
        "disclosure_decision": {"refused": True},
        "sql_result": {"rows": [1, 2, 3]},
        "claim_binding": {"mode": "record", "claims": 4, "bound": 4},
    }
    out = _kind(results, "That is not something I can share with your role.")
    assert out["kind"] == "not_permitted"
    assert out["facts"]["rows"] == {} and out["facts"]["claims"] == {}
    # The same rows are reported on a turn no policy refused.
    assert _kind({"sql_result": {"rows": [1, 2, 3]}})["facts"]["rows"] == {"sql_result": 3}


# --- wiring -------------------------------------------------------------------------------
# Source-pinned, as the other `_response_node` wiring tests are: the node has no isolated
# fixture, and what matters here is WHERE the stamp sits and that every envelope returns it.


def _response_node_source() -> str:
    import inspect

    from orchestrator.workflow._orchestrator import WorkflowOrchestrator

    # The end of the step is shared with the loop's own answers, so it is a method.
    return inspect.getsource(WorkflowOrchestrator._response_node) + inspect.getsource(
        WorkflowOrchestrator._finish_response
    )


def test_the_kind_is_stamped_after_the_last_pass_that_rewrites_the_text():
    src = _response_node_source()
    stamped = src.index('state.intermediate_results["answer_kind"] = _answer_kind')
    assert src.index("_polish_answer(") < stamped
    assert src.index('_bus["claim_binding"] = _claim_report') < stamped


def test_the_kind_is_stamped_before_the_evidence_panel_and_the_message():
    src = _response_node_source()
    stamped = src.index('state.intermediate_results["answer_kind"] = _answer_kind')
    assert stamped < src.index("_render_evidence(")
    assert stamped < src.index("state.messages.append(")


def test_the_stamp_reads_the_text_and_never_assigns_it():
    src = _response_node_source()
    start = src.index("_stamp_answer_kind(")
    # The stamp's own block ends where the next one (the second attempt, W2) begins.
    block = src[start : src.index("# Plan of 24 December 2026, W2", start)]
    assert "final_response =" not in block and "final_response +=" not in block
    assert "[answer_kind] skipped" in block  # fails open, and says so


def test_a_kind_does_not_outlive_its_turn():
    from orchestrator.workflow._orchestrator import _PER_TURN_LANE_KEYS

    assert "answer_kind" in _PER_TURN_LANE_KEYS


def test_every_envelope_returns_the_kind():
    import inspect

    from orchestrator import main

    src = inspect.getsource(main)
    # /v1: the non-streamed body, the final streamed chunk, the aborted stream, the timeout.
    assert src.count('"ontosage_answer_kind"') == 4
    assert src.count('"ontosage_answer_kind": None') == 2
    # /chat and the websocket carry it unprefixed, beside `turn_outcome`.
    assert src.count('"answer_kind": updated_state.intermediate_results.get("answer_kind")') == 1
    assert src.count('"answer_kind": final_state.intermediate_results.get("answer_kind")') == 1


# ------------------------------------------------------- what may be given again from the cache
@pytest.mark.parametrize(
    "bus, text, kept",
    [
        ({}, "The mean temperature in Room 1.01 was 21.4 °C.", True),
        ({"referent_resolution": "not_found"}, "There is no Room 9.99 in this building.", True),
        ({}, "I couldn't answer that from the building's records.", False),
        (
            {"turn_outcome": {"outcome": "timeout"}},
            "I couldn't answer that from the building's records.",
            False,
        ),
        # Half of an answer, because a store was away, is not the answer of the next hour.
        (
            {"turn_outcome": {"outcome": "backend_unavailable"}},
            "The mean temperature in Room 1.01 was 21.4 °C.",
            False,
        ),
        ({"turn_outcome": {"outcome": "ok"}}, "Room 1.01 has three sensors.", True),
    ],
)
def test_what_a_turn_could_not_find_out_is_not_kept(bus, text, kept):
    assert ak.worth_keeping(ak.stamp(bus, text)) is kept
    assert ak.worth_keeping(None) is True


def test_the_answer_cache_asks_before_it_keeps():
    import inspect

    from orchestrator.workflow import _orchestrator

    src = inspect.getsource(_orchestrator)
    before = src[: src.index("await self.response_cache.put(")]
    assert '_worth_keeping(results.get("answer_kind"))' in before[-600:]
