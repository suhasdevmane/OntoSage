"""The register of what a building does: a form a manager fills in, line by line."""

import re
from pathlib import Path

import pytest

import scripts.read_back as files
from orchestrator.services.agent import read_back
from orchestrator.services.record_documents import lift_document, load_mapping

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
MAPPINGS = ROOT / "ontology" / "record_documents"
FORM = ROOT / "config" / "building_template" / "documents" / "building_function_register.md"
NS = "http://example.net/barn#"


def _filled(tmp_path, **cells):
    """The form with one line answered, as a manager would."""
    text = FORM.read_text(encoding="utf-8").replace("{NAME}", "The Barn")
    line = next(x for x in text.splitlines() if x.startswith("| BF-012"))
    head = next(x for x in text.splitlines() if x.startswith("| code | function"))
    names = [c.strip() for c in head.strip("|").split("|")]
    held = dict(zip(names, (c.strip() for c in line.strip("|").split("|"))))
    held.update(cells)
    folder = tmp_path / "documents"
    folder.mkdir()
    path = folder / FORM.name
    path.write_text(
        text.replace(line, "| " + " | ".join(held[n] for n in names) + " |"), encoding="utf-8"
    )
    return path


ANSWERED = {
    "in_place": "Yes",
    "how_it_works": "The fans run faster when a room gets stuffy.",
    "acts": "Automatic",
    "owner": "Building manager",
}


def test_an_empty_form_is_no_record_and_no_error():
    done = lift_document(FORM, NS, MAPPINGS)
    assert done.errors == [] and done.instances == 0 and done.unanswered >= 80


def test_one_line_filled_in_is_one_record(tmp_path):
    done = lift_document(_filled(tmp_path, **ANSWERED), NS, MAPPINGS)
    assert done.errors == [] and done.instances == 1
    held = {p.split("#")[-1]: o for _, p, o in done.triples}
    assert held["functionInPlace"] == "yes" and held["functionActs"] == "by itself"
    assert held["howItWorks"].startswith("The fans")


def test_a_wrong_cell_is_said_before_anything_is_started(tmp_path):
    _filled(tmp_path, **{**ANSWERED, "in_place": "perhaps"})
    read, wrong = files._registers(read_back, tmp_path, NS)
    assert read == [] and "building_function_register.md" in wrong[0]["what"]
    assert "in_place" in wrong[0]["what"]


def test_the_report_says_how_many_lines_were_read(tmp_path):
    _filled(tmp_path, **ANSWERED)
    read, wrong = files._registers(read_back, tmp_path, NS)
    assert wrong == [] and re.match(r"building_function_register\.md: 1 records, \d+ not", read[0])


def test_a_register_that_is_no_form_still_refuses_an_empty_required_cell():
    assert load_mapping("building_function", MAPPINGS).answered_in == "in_place"
    others = [p.stem for p in MAPPINGS.glob("*.yaml") if p.stem != "building_function"]
    assert all(load_mapping(n, MAPPINGS).answered_in == "" for n in others)


def test_the_form_names_no_building_and_every_code_once():
    text = FORM.read_text(encoding="utf-8")
    assert not re.search(r"abacws|cardiff|bldg\d", text, re.IGNORECASE)
    codes = re.findall(r"^\| (BF-\d+) ", text, re.MULTILINE)
    assert len(codes) == len(set(codes)) >= 80
