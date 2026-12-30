# -*- coding: utf-8 -*-
"""A building without a store of events has none: its readings do not stand in for it.

The adapter registry answers for a store it does not know with the default one, which suits a
sensor whose store was never named. Asked for the events of a new building, it gave the store of
readings: the console said that unusual readings are kept, and a question about bookings was a
failed query and not "this building keeps no such records" (30 December 2026).
"""

import pytest

from orchestrator.services.adapters.registry import AdapterRegistry

pytestmark = pytest.mark.unit


@pytest.fixture
def one_store():
    made = AdapterRegistry()
    made._adapters = {"readings": object()}
    return made


def test_the_readings_do_not_stand_in_for_the_events(one_store):
    assert one_store.get("bldg:events_data") is None
    assert one_store.get("http://x/mill#events_data") is None


def test_an_unnamed_store_is_still_the_default_one(one_store):
    assert one_store.get("bldg:database7") is one_store._adapters["readings"]
    assert one_store.get(None) is one_store._adapters["readings"]


def test_a_store_of_events_that_is_there_is_given(one_store):
    one_store._adapters["events_data"] = events = object()
    assert one_store.get("bldg:events_data") is events
