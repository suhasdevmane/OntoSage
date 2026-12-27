"""T05 — ConceptResolver unit tests.

Covers:
  1. resolve() returns ConceptMatch objects
  2. Whole-word boundary: 'hot' in 'shot' does NOT match
  3. Longer lay terms sort before shorter ones
  4. resolve() returns [] on empty query
  5. resolve() returns [] when GraphDB unavailable (concept map empty)
  6. to_dict() produces expected keys
  7. Multiple concepts resolved from a single query
  8. resolve() is idempotent across calls with the same concept map
  9. invalidate_cache() does not raise when Redis unavailable
  10. Cache is bypassed on second call when concept map is already populated
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from orchestrator.services.concept_resolver import (
    ConceptMatch,
    ConceptResolver,
    _brick_local,
    _concept_id_from_uri,
    _parse_bindings,
)

# ── helpers ────────────────────────────────────────────────────────────────────


def _make_bindings(rows: List[Dict[str, Any]]) -> list:
    """Wrap plain dicts into SPARQL binding format."""
    result = []
    for row in rows:
        b: Dict[str, Any] = {}
        for k, v in row.items():
            b[k] = {"value": v}
        result.append(b)
    return result


_SAMPLE_BINDINGS = _make_bindings(
    [
        {
            "concept": "http://ontosage.org/hbco#stuffiness",
            "layTerm": "stuffy",
            "brickClass": "https://brickschema.org/schema/Brick#CO2_Level_Sensor",
            "recipe": "co2_threshold",
            "confidence": "high",
        },
        {
            "concept": "http://ontosage.org/hbco#stuffiness",
            "layTerm": "stale air",
            "brickClass": "https://brickschema.org/schema/Brick#CO2_Level_Sensor",
            "recipe": "co2_threshold",
            "confidence": "high",
        },
        {
            "concept": "http://ontosage.org/hbco#warmth",
            "layTerm": "warm",
            "brickClass": "https://brickschema.org/schema/Brick#Air_Temperature_Sensor",
            "recipe": "temperature_threshold_warm",
            "confidence": "medium",
        },
        {
            "concept": "http://ontosage.org/hbco#hotness",
            "layTerm": "hot",
            "brickClass": "https://brickschema.org/schema/Brick#Air_Temperature_Sensor",
            "recipe": "temperature_threshold_warm",
            "confidence": "low",
        },
    ]
)

_SAMPLE_MAP = _parse_bindings(_SAMPLE_BINDINGS)


def _resolver_with_map(concept_map: dict) -> ConceptResolver:
    """Return a ConceptResolver whose _load_concept_map is patched to return concept_map."""
    resolver = ConceptResolver()
    resolver._load_concept_map = AsyncMock(return_value=concept_map)
    return resolver


# ── unit tests ─────────────────────────────────────────────────────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_returns_concept_match():
    resolver = _resolver_with_map(_SAMPLE_MAP)
    results = await resolver.resolve("Is the room stuffy?")
    assert len(results) >= 1
    assert isinstance(results[0], ConceptMatch)
    assert results[0].concept_id == "stuffiness"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_whole_word_boundary_no_match():
    """'hot' should not match in 'shot' or 'cohort'."""
    resolver = _resolver_with_map(_SAMPLE_MAP)
    results = await resolver.resolve("I took a shot earlier in cohort 3")
    # 'hot' is in _SAMPLE_MAP; but 'shot' and 'cohort' should not trigger it
    concept_ids = [m.concept_id for m in results]
    assert "hotness" not in concept_ids


@pytest.mark.unit
@pytest.mark.asyncio
async def test_whole_word_boundary_does_match():
    """'hot' as a standalone word should match."""
    resolver = _resolver_with_map(_SAMPLE_MAP)
    results = await resolver.resolve("It is hot in here")
    concept_ids = [m.concept_id for m in results]
    assert "hotness" in concept_ids


@pytest.mark.unit
@pytest.mark.asyncio
async def test_longer_lay_term_first():
    """'stale air' (longer) should sort before 'stuffy' (shorter) when both match."""
    resolver = _resolver_with_map(_SAMPLE_MAP)
    results = await resolver.resolve("the stale air is stuffy today")
    # Both 'stale air' and 'stuffy' match the stuffiness concept; the concept is recorded ONCE,
    # represented by its LONGEST matching term (it used to be whichever term came first).
    concept_ids = [m.concept_id for m in results]
    assert "stuffiness" in concept_ids
    assert concept_ids.count("stuffiness") == 1
    assert next(m for m in results if m.concept_id == "stuffiness").lay_term == "stale air"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_concept_is_represented_by_its_longest_matching_term():
    """The cross-concept sort ranks by the recorded term's length, so the recorded term must be
    the most specific one that matched — whatever order the graph returned the terms in.

    Measured: 'how full is the recycling bin' was recorded as matching 'bin' (first in order)
    and then lost the sort to a concept whose single term was the longer word 'full'.
    """
    concept_map = {
        "waste_fill": {
            "concept_id": "waste_fill",
            # Short term deliberately FIRST, as an alphabetical graph ordering puts it.
            "lay_terms": ["bin", "recycling bin"],
            "brick_classes": ["ontosage:Waste_Fill_Sensor"],
        },
        "crowded": {
            "concept_id": "crowded",
            "lay_terms": ["full"],
            "brick_classes": ["brick:Occupancy_Count_Sensor"],
        },
    }
    resolver = _resolver_with_map(concept_map)
    results = await resolver.resolve("how full is the recycling bin")
    assert results[0].concept_id == "waste_fill"
    assert results[0].lay_term == "recycling bin"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_empty_query():
    resolver = _resolver_with_map(_SAMPLE_MAP)
    results = await resolver.resolve("")
    assert results == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resolve_empty_concept_map():
    resolver = _resolver_with_map({})
    results = await resolver.resolve("Is it stuffy?")
    assert results == []


@pytest.mark.unit
def test_to_dict_keys():
    match = ConceptMatch(
        concept_id="stuffiness",
        lay_term="stuffy",
        brick_classes=["brick:CO2_Level_Sensor"],
        recipe_id="co2_threshold",
        confidence="high",
    )
    d = match.to_dict()
    # `semantic` distinguishes a lay term the ontology knows from a concept the model reasoned out
    # when no term matched, so the two can be counted apart when the vocabulary is reviewed.
    assert set(d.keys()) == {
        "concept_id",
        "lay_term",
        "brick_classes",
        "recipe_id",
        "confidence",
        "semantic",
    }
    assert d["brick_classes"] == ["brick:CO2_Level_Sensor"]
    assert d["semantic"] is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_multiple_concepts_in_single_query():
    """Both 'stuffy' and 'warm' appear — two distinct concepts should match."""
    resolver = _resolver_with_map(_SAMPLE_MAP)
    results = await resolver.resolve("Is it stuffy and warm in here?")
    concept_ids = [m.concept_id for m in results]
    assert "stuffiness" in concept_ids
    assert "warmth" in concept_ids


@pytest.mark.unit
@pytest.mark.asyncio
async def test_idempotent_across_calls():
    resolver = _resolver_with_map(_SAMPLE_MAP)
    r1 = await resolver.resolve("Is it stuffy?")
    r2 = await resolver.resolve("Is it stuffy?")
    assert [m.concept_id for m in r1] == [m.concept_id for m in r2]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_invalidate_cache_no_raise_without_redis():
    """invalidate_cache must not raise even when Redis is unavailable."""
    resolver = ConceptResolver()
    mock_rm = MagicMock()
    mock_rm.delete_cache = AsyncMock(side_effect=ConnectionError("redis down"))
    with patch("orchestrator.redis_manager.redis_manager", mock_rm):
        await resolver.invalidate_cache()  # must not raise


# ── helper function tests ──────────────────────────────────────────────────────


@pytest.mark.unit
def test_brick_local():
    uri = "https://brickschema.org/schema/Brick#CO2_Level_Sensor"
    assert _brick_local(uri) == "brick:CO2_Level_Sensor"


@pytest.mark.unit
def test_concept_id_from_uri():
    assert _concept_id_from_uri("http://ontosage.org/hbco#stuffiness") == "stuffiness"


@pytest.mark.unit
def test_parse_bindings_groups_by_concept():
    parsed = _parse_bindings(_SAMPLE_BINDINGS)
    stuffiness_uri = "http://ontosage.org/hbco#stuffiness"
    assert stuffiness_uri in parsed
    entry = parsed[stuffiness_uri]
    assert "stuffy" in entry["lay_terms"]
    assert "stale air" in entry["lay_terms"]
    assert "brick:CO2_Level_Sensor" in entry["brick_classes"]
    assert entry["recipe_id"] == "co2_threshold"
    assert entry["confidence"] == "high"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_the_model_is_not_asked_when_the_caller_says_so(monkeypatch):
    """A turn the tool loop has answered needs the declared terms only (BUG-1815)."""
    resolver = _resolver_with_map(_SAMPLE_MAP)
    asked = []

    async def fallback(text, concept_map, exclude=()):
        asked.append(text)
        return []

    monkeypatch.setattr(resolver, "_semantic_fallback", fallback)
    assert [m.concept_id for m in await resolver.resolve("Is it stuffy?", ask_model=False)]
    assert await resolver.resolve("Which one hums?", ask_model=False) == [] and asked == []
    await resolver.resolve("Which one hums?")
    assert asked == ["Which one hums?"]
