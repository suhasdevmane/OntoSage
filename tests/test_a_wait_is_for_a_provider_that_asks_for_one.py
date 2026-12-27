"""A retry waits 20 s only when the provider says that it is asked too often or is full.

BUG-2140: every retry on a hosted model waited as if for a rate limit, so one dropped connection
added 20 s to an answer that takes 10 s to look up.
"""

import importlib

import pytest

from orchestrator.services.deliberation.coverage_audit import load_modalities

pytestmark = pytest.mark.unit

#: The package gives its manager object under the module's own name.
lm = importlib.import_module("orchestrator.llm_manager")


class RateLimitError(Exception):
    pass


@pytest.mark.parametrize(
    "error, waits",
    [
        (RateLimitError("slow down"), True),
        (RuntimeError("Error code: 429 - too many requests"), True),
        (RuntimeError("the server is overloaded"), True),
        (RuntimeError("Error code: 503"), True),
        (RuntimeError("Connection error."), False),
        (RuntimeError("Error code: 500 - internal error"), False),
        (None, False),
    ],
)
def test_which_errors_ask_for_a_wait(error, waits):
    assert lm._asked_too_often(error) is waits


@pytest.mark.parametrize(
    "text, quantity, fits",
    [
        ("Floor4 pm1 [ug/m3] Floor4_sat_pm1", "pm25", False),
        ("PM1_Level_Sensor_7.31", "pm25", False),
        ("Floor4 pm10 [ug/m3] Floor4_sat_pm10", "pm25", False),
        ("Floor4 pm2.5 [ug/m3] Floor4_sat_pm25", "pm25", True),
        ("Floor4 pm1 [ug/m3] Floor4_sat_pm1", "pm10", False),
        ("Floor4 pm1 [ug/m3] Floor4_sat_pm1", "pm1", True),
    ],
)
def test_pm1_is_not_read_for_the_coarser_dust(text, quantity, fits):
    """BUG-2139: five floors were ranked by their PM1 for a question about PM2.5."""
    spec = next(m for m in load_modalities() if m.name == quantity)
    assert any(x.lower() in text.lower() for x in spec.label_excludes) is not fits
