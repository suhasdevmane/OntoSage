"""Part C of the final run keeps its order: criteria, then answers, then two blind graders."""

import csv
import json

import pytest

from scripts.keyed_bench import part_c

pytestmark = pytest.mark.unit


def _corpus(each=8):
    made = {
        "ability": "Can you tell me about thing {}?",
        "how": "How does the thing {} work here?",
        "is_there": "Is there a thing {} in here?",
        "what_or_which": "What colour is the thing {} now?",
        "other": "Tell me about the thing {} please",
    }
    return [text.format(i) for text in made.values() for i in range(each)]


def test_the_draw_takes_each_shape_alike_and_leaves_out_what_was_used():
    corpus = _corpus()
    used = {part_c._plain("Can you tell me about thing 3?")}
    drawn = part_c.draw(corpus + corpus[:4], 20, 5, used)
    assert drawn == part_c.draw(corpus, 20, 5, used)  # a repeated question changes nothing
    shapes = [q["shape"] for q in drawn["questions"]]
    assert {s: shapes.count(s) for s in set(shapes)} == {
        "ability": 4, "how": 4, "is_there": 4, "what_or_which": 4, "other": 4,
    }  # fmt: skip
    assert "Can you tell me about thing 3?" not in [q["question"] for q in drawn["questions"]]
    assert sum(drawn["share"].values()) == pytest.approx(1, abs=0.001)
    with pytest.raises(ValueError, match="only 7 questions of the shape ability"):
        part_c.draw(corpus, 40, 5, used)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(part_c, "OUT", tmp_path)
    monkeypatch.setattr(part_c, "SPENT", tmp_path / "none")
    monkeypatch.setattr(part_c, "SEALED", tmp_path / "none")
    corpus = tmp_path / "corpus.csv"
    with corpus.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Question"])
        writer.writerows([[q] for q in _corpus()])
    monkeypatch.setattr(part_c, "CORPUS", corpus)
    monkeypatch.setattr(part_c.asking, "server_ready", lambda url: True)
    monkeypatch.setattr(part_c.asking, "pipeline_key", lambda: "k")
    monkeypatch.setattr(part_c.asking, "flush", lambda *a: None)
    monkeypatch.setattr(part_c.asking, "purge_chats", lambda *a: None)
    assert part_c.main(["draw", "--seed", "1", "--n", "10"]) == 0
    return tmp_path / "bldg1" / "c"


def _fill(folder, text="says so"):
    path = folder / "criteria.csv"
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    part_c._write_csv(
        path, ("id", "question", "criterion"), [{**r, "criterion": text} for r in rows]
    )


def _grade(folder, name, by_side):
    """A grader who knows good from bad by the answer's own text."""
    with (folder / "pack.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        for side in ("1", "2"):
            r[f"grade_{side}"] = by_side(r[f"answer_{side}"], r["id"])
    part_c._write_csv(folder / name, list(rows[0]), rows)
    return str(folder / name)


def test_nothing_is_asked_before_the_criteria_and_nothing_packed_after_a_change(
    folder, monkeypatch
):
    asked = []

    def _answer(messages, *rest):
        asked.append(messages[0]["content"])
        return {"status": "OK", "answer": "well said" if len(asked) > 10 else "no idea"}

    monkeypatch.setattr(part_c.asking, "ask_pipeline", _answer)
    assert part_c.main(["draw", "--seed", "2"]) == 2  # no second draw
    assert part_c.main(["ask", "--tag", "studied"]) == 2 and not asked
    _fill(folder)
    assert part_c.main(["ask", "--tag", "studied"]) == 0 and len(asked) == 10
    assert part_c.main(["pack", "--a", "studied", "--b", "new", "--seed", "3"]) == 2
    assert part_c.main(["ask", "--tag", "new"]) == 0 and len(asked) == 20
    _fill(folder, "says something else")
    assert part_c.main(["pack", "--a", "studied", "--b", "new", "--seed", "3"]) == 2
    _fill(folder)
    assert part_c.main(["pack", "--a", "studied", "--b", "new", "--seed", "3"]) == 0
    text = (folder / "pack.csv").read_text(encoding="utf-8-sig")
    assert "studied" not in text and "new" not in text.split("\n")[0]
    key = json.loads((folder / "pack_key.json").read_text(encoding="utf-8"))
    assert {tuple(v) for v in key.values()} == {("studied", "new"), ("new", "studied")}

    sure = _grade(folder, "one.csv", lambda a, i: "good" if a == "well said" else "bad")
    unsure = _grade(
        folder,
        "two.csv",
        lambda a, i: "bad" if a != "well said" else ("partial" if i == "C001" else "good"),
    )
    assert part_c.main(["tally", sure, unsure]) == 0
    result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    assert result["systems"]["new"]["good"] == 9  # a disagreement is not counted as good
    assert result["systems"]["new"]["one_grader_says_good"] == 1
    assert result["systems"]["studied"]["good"] == 0
    assert result["paired"] == {"only_new_good": 9, "only_studied_good": 0, "exact_p": 0.0039}
    assert 0.8 < result["kappa"] < 1


def test_questions_of_a_development_set_and_of_a_sealed_one_are_known(tmp_path):
    for name in ("used", "sealed"):
        (tmp_path / name).mkdir()
        line = json.dumps({"question": f"Is the {name} one here?"})
        (tmp_path / name / "q.jsonl").write_text(line + "\n\nnot json\n", encoding="utf-8")
    held = part_c.spent_questions([tmp_path / "used", tmp_path / "sealed", tmp_path / "none"])
    assert held == {"is the used one here", "is the sealed one here"}


def test_an_empty_grade_is_an_error_and_not_a_bad_answer(tmp_path):
    part_c._write_csv(
        tmp_path / "g.csv",
        ("id", "grade_1", "grade_2"),
        [{"id": "C001", "grade_1": "Good ", "grade_2": "bad"}, {"id": "C002", "grade_1": "good"}],
    )
    assert part_c.read_grades(tmp_path / "g.csv", ["C001"]) == {"C001": ("good", "bad")}
    with pytest.raises(ValueError, match="C002"):
        part_c.read_grades(tmp_path / "g.csv", ["C001", "C002"])


def test_kappa_and_the_sign_test_give_known_values():
    assert part_c.kappa(["a"] * 4, ["a"] * 4) == 1.0
    assert part_c.kappa(["a", "a", "b", "b"], ["a", "b", "a", "b"]) == 0.0
    assert part_c.sign_test(0, 0) == 1.0
    assert part_c.sign_test(1, 9) == pytest.approx(0.0215, abs=1e-4)
