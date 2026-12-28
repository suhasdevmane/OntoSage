"""Fresh sets of questions: the same draw every round, and a held set nobody reads early."""

import json

import pytest

from scripts.keyed_bench import fresh

pytestmark = pytest.mark.unit

_ROLES = ("Guests/Visitors", "Facility Managers / Building Maintenance Teams")


def _corpus(n=40):
    return [
        {"Question": f"what is the thing number {i} here", "Personas": _ROLES[i % 2]}
        for i in range(n)
    ]


def test_a_draw_is_repeated_by_its_seed_and_leaves_out_what_was_used():
    spent = {fresh._plain("What is the thing number 3 here?")}
    one = fresh.draw(_corpus(), 6, 3, 11, spent)
    assert one == fresh.draw(list(reversed(_corpus())), 6, 3, 11, spent)
    assert one != fresh.draw(_corpus(), 6, 3, 12, spent)
    assert [x["id"] for x in one] == ["S01", "S02", "S03", "S04", "S05", "S06", "T01", "T02", "T03"]
    whole = fresh.draw(_corpus(), 30, 9, 1, spent)
    assert "what is the thing number 3 here" not in [x["turns"][0] for x in whole]
    with pytest.raises(ValueError):
        fresh.draw(_corpus(), 40, 1, 1, ())


@pytest.mark.parametrize(
    "roles, account",
    [
        ("Guests/Visitors; Facility Managers / Building Maintenance Teams", fresh.OCCUPANT),
        ("Facility Managers / Building Maintenance Teams", fresh.MANAGER),
        ("Building Owners/Property Managers", fresh.MANAGER),
        ("", fresh.OCCUPANT),
    ],
)
def test_the_first_role_decides_whose_account_asks(roles, account):
    assert fresh.account_of(roles) == account


def test_only_three_messages_are_taken_for_a_conversation():
    assert fresh.three_of('Here: ["and there?", " why  so? ", "who do I ask?"]') == [
        "and there?",
        "why so?",
        "who do I ask?",
    ]
    assert fresh.three_of('["one", "two"]') == []
    assert fresh.three_of("no list") == []


def test_the_way_a_turn_went_is_read_from_what_it_recorded():
    def row(ran, accepted, lane="metadata", status="OK"):
        loop = {"ran": ran, "accepted": accepted, "searched": ["read_now(place='x'): ok"]}
        return {"status": status, "lane": lane, "answer_kind": {"first_attempt": loop}}

    assert fresh.path_of(row(True, True)) == "loop"
    assert fresh.path_of(row(True, False)) == "lane metadata after the loop"
    assert fresh.path_of(row(False, False, "control")) == "lane control"
    assert fresh.path_of(row(True, True, status="TIMEOUT")) == "no answer (TIMEOUT)"
    assert fresh.tools_of(row(True, True)) == ["read_now"]


def test_a_conversation_keeps_one_order_and_the_grades_go_back_to_their_side():
    items = [
        {"id": "S01", "who": "v", "turns": ["a"]},
        {"id": "T01", "who": "v", "turns": ["b", "c", "d", "e"]},
    ]
    turns = ["S01.1", "T01.1", "T01.2", "T01.3", "T01.4"]
    sides = {s: {t: {"answer": f"{s} {t}"} for t in turns} for s in ("start", "end")}
    rows, key = fresh.pack(items, sides, 3)
    assert len({tuple(key[t]) for t in turns[1:]}) == 1
    for row in rows:
        assert row["answer_1"] == f"{key[row['id']][0]} {row['id']}"
        row["grade_1"], row["grade_2"] = (
            "good" if side == "end" else "bad" for side in key[row["id"]]
        )
    out = fresh.tally(rows, key)
    assert out["singles"]["end"] == {"good": 1} and out["conversation turns"]["start"] == {"bad": 4}
    assert out["all"]["paired"] == {"only_end_good": 5, "only_start_good": 0, "exact_p": 0.0625}
    rows[0]["grade_1"] = ""
    with pytest.raises(ValueError):
        fresh.tally(rows, key)


def test_a_held_set_is_not_shown_before_the_end(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fresh, "OUT", tmp_path)
    (tmp_path / "held1").mkdir()
    row = {"id": "S01.1", "question": "a secret question", "answer": "an answer",
           "status": "OK", "seconds": 1.0}  # fmt: skip
    (tmp_path / "held1" / "answers_start.jsonl").write_text(json.dumps(row), encoding="utf-8")
    assert fresh.main(["show", "--name", "held1", "--tag", "start"]) == 2
    assert "secret" not in capsys.readouterr().out
    assert fresh.main(["show", "--name", "held1", "--tag", "start", "--at-the-end"]) == 0
    assert "secret" in capsys.readouterr().out
