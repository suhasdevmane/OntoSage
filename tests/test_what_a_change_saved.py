"""What a change saved is a record: what was expected is kept apart from what was measured."""

from pathlib import Path

import pytest

from orchestrator.services.record_documents import lift_document

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
O = "http://ontosage.org/capabilities#"
_HEAD = """---
record_type: saving_measure
owner: "Energy lead"
authority: "The owner"
source_system: "Savings"
effective_from: 2026-01-01
version: "1"
review_due: 2027-01-01
tables:
  - name: "Saving measures"
    maps_to: measures
---

# Savings

## Saving measures

| code | measure | system | saves | status | done_on | unit | expected_saving_per_year | measured_saving_per_year | owner |
|---|---|---|---|---|---|---|---|---|---|
"""


def _lift(tmp_path, *rows):
    doc = tmp_path / "saving_measure_register.md"
    doc.write_text(_HEAD + "\n".join(rows) + "\n", encoding="utf-8")
    return lift_document(doc, "http://example.org/b#", REPO / "ontology" / "record_documents")


def test_a_saving_nobody_measured_is_not_given_as_measured(tmp_path):
    lifted = _lift(
        tmp_path,
        "| S-1 | New lamps | lighting | Electricity | Done | 2025-03-01 | kWh | 5000 | 4200 | Energy lead |",
        "| S-2 | Earlier start | heating | Gas | Done | 2026-01-10 | kWh | 9000 |  | Energy lead |",
    )
    assert not lifted.errors and lifted.instances == 2
    said = " ".join(str(t) for t in lifted.triples)
    assert said.count(O + "expectedSavingPerYear") == 2
    assert said.count(O + "measuredSavingPerYear") == 1


def test_a_kind_of_energy_the_register_does_not_know_is_refused(tmp_path):
    lifted = _lift(
        tmp_path,
        "| S-1 | New lamps | lighting | Magic | Done | 2025-03-01 | kWh | 5000 | 4200 | Energy lead |",
    )
    assert lifted.errors
