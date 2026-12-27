"""Part C of the final run: questions people wrote, graded by two people who cannot see which system.

    python -m scripts.keyed_bench.part_c draw --seed 4711            # 100 questions, five shapes
    #   now write what counts as right in criteria.csv, from the building's records
    python -m scripts.keyed_bench.part_c ask --tag studied           # once per configuration
    python -m scripts.keyed_bench.part_c ask --tag new
    python -m scripts.keyed_bench.part_c pack --a studied --b new --seed 4712
    #   two people fill in copies of pack.csv, each alone
    python -m scripts.keyed_bench.part_c tally first.csv second.csv

Parts A and B are drawn from the building's records, so each of their questions has an answer
there. People also ask what the assistant can do and how the building works, and the two parts
hold almost none of that. Part C draws from the 6,117 questions of the survey.

The order is enforced, because each step can spoil the next. Nothing is asked while a criterion
is empty; the answers carry the fingerprint of the criteria they were asked under; the pack is
refused when that has changed; and which side is which is in a file of its own.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import re
import sys
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import ask as asking
from .building import REPO

CORPUS = REPO / "Datasets/Survey analysis and results/inputs/questions_by_user_unique.csv"
#: Question sets used while the system was changed. Their questions are not drawn.
SPENT = REPO / "outputs/devprobe"
#: Another held-out set drawn from the same corpus. Its questions are left to it, unread here.
#: One of them was once drawn into a development set, and from there into two test files.
SEALED = REPO / "tasks/gate_a"
OUT = REPO / "outputs/keyed_bench"

#: The first shape that fits a question is its stratum.
SHAPES: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    (
        "ability",
        re.compile(
            r"\b(?:can|could|will|would|may)\s+(?:you|i|we|it|the\s+(?:system|building|assistant))\b"
            r"|\bdo\s+i\s+(?:get|have)\b|\bare\s+you\s+able\b",
            re.IGNORECASE,
        ),
    ),
    ("how", re.compile(r"\bhow\s+(?:do|does|did|is|are|can)\b", re.IGNORECASE)),
    (
        "is_there",
        re.compile(
            r"\b(?:is|are)\s+there\b|\bdo(?:es)?\s+(?:the|this|your)\s+\w+\s+have\b", re.IGNORECASE
        ),
    ),
    ("what_or_which", re.compile(r"\b(?:what|which|when|where|who)\b", re.IGNORECASE)),
)
OTHER = "other"
GRADES = ("good", "partial", "bad")


def shape_of(question: str) -> str:
    """The stratum a question belongs to."""
    return next((name for name, shape in SHAPES if shape.search(question)), OTHER)


def _plain(question: str) -> str:
    return re.sub(r"\W+", " ", question.lower()).strip()


def spent_questions(folders: Optional[Sequence[Path]] = None) -> frozenset:
    """Every question used in development or sealed for another purpose, in plain letters."""
    held = set()
    folders = (SPENT, SEALED) if folders is None else folders
    for path in (
        p for folder in folders if folder.is_dir() for p in sorted(folder.glob("*.jsonl"))
    ):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("question"):
                held.add(_plain(str(row["question"])))
    return frozenset(held)


def draw(questions: Iterable[str], n: int, seed: int, spent: Iterable[str]) -> Dict[str, Any]:
    """``n`` questions, as many from each shape, with each shape's share of the corpus."""
    seen, free = set(spent), defaultdict(list)
    for q in questions:
        q = " ".join(q.split())
        if len(q.split()) < 4 or _plain(q) in seen:
            continue
        seen.add(_plain(q))
        free[shape_of(q)].append(q)
    names = [name for name, _ in SHAPES] + [OTHER]
    total = sum(len(v) for v in free.values())
    rng = random.Random(seed)
    rows: List[Dict[str, str]] = []
    for at, name in enumerate(names):
        want = n // len(names) + (1 if at < n % len(names) else 0)
        if len(free[name]) < want:
            raise ValueError(f"only {len(free[name])} questions of the shape {name}")
        rows += [{"shape": name, "question": q} for q in rng.sample(sorted(free[name]), want)]
    rng.shuffle(rows)
    return {
        "questions": [{"id": f"C{i:03d}", **r} for i, r in enumerate(rows, 1)],
        "share": {name: round(len(free[name]) / total, 4) for name in names},
        "seed": seed,
    }


def fingerprint(path: Path) -> str:
    """What the criteria say, whatever the file's line ends."""
    held = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    return hashlib.sha256(held.encode("utf-8")).hexdigest()[:16]


def read_criteria(path: Path) -> Dict[str, str]:
    """What counts as right, by question id."""
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return {r["id"]: (r.get("criterion") or "").strip() for r in csv.DictReader(fh)}


def _rows(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _write_csv(path: Path, fields: Sequence[str], rows: Iterable[Dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(fields))
        writer.writeheader()
        writer.writerows(rows)


def pack(
    questions: Sequence[Dict[str, str]],
    criteria: Dict[str, str],
    sides: Dict[str, Dict[str, str]],
    seed: int,
) -> Tuple[List[Dict[str, str]], Dict[str, List[str]]]:
    """(one row a question with its two answers in a random order, which side is which)."""
    a, b = sides
    rng = random.Random(seed)
    rows, key = [], {}
    for q in questions:
        order = [a, b] if rng.random() < 0.5 else [b, a]
        key[q["id"]] = order
        rows.append(
            {
                "id": q["id"],
                "question": q["question"],
                "criterion": criteria[q["id"]],
                "answer_1": sides[order[0]][q["id"]],
                "answer_2": sides[order[1]][q["id"]],
                "grade_1": "",
                "grade_2": "",
                "note": "",
            }
        )
    return rows, key


def kappa(first: Sequence[str], second: Sequence[str]) -> float:
    """Cohen's kappa of two graders over the same answers."""
    n = len(first)
    agree = sum(x == y for x, y in zip(first, second)) / n
    one, two = Counter(first), Counter(second)
    chance = sum(one[g] * two[g] for g in set(one) | set(two)) / n**2
    return 1.0 if chance == 1 else (agree - chance) / (1 - chance)


def sign_test(only_a: int, only_b: int) -> float:
    """The exact two-sided probability of so uneven a split of the pairs that differ."""
    n, k = only_a + only_b, min(only_a, only_b)
    if not n:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n)


def tally(
    graded: Sequence[Dict[str, Tuple[str, str]]],
    key: Dict[str, List[str]],
    shapes: Dict[str, str],
    share: Dict[str, float],
) -> Dict[str, Any]:
    """Each configuration's grades, the graders' agreement and the paired comparison.

    An answer is good when both graders say so. One "good" is reported apart and not counted,
    so a disagreement is never resolved in the system's favour.
    """
    names = sorted({s for order in key.values() for s in order})
    said: Dict[str, Dict[str, List[str]]] = {name: {} for name in names}
    for sheet in graded:
        for qid, grades in sheet.items():
            for name, grade in zip(key[qid], grades):
                said[name].setdefault(qid, []).append(grade)
    flat = [pair for name in names for _, pair in sorted(said[name].items())]
    out: Dict[str, Any] = {
        "graded": len(flat),
        "same_grade": round(sum(x == y for x, y in flat) / len(flat), 3),
        "kappa": round(kappa([x for x, _ in flat], [y for _, y in flat]), 3),
        "systems": {},
    }
    held: Dict[str, set] = {}
    for name in names:
        good = held[name] = {q for q, g in said[name].items() if g == ["good", "good"]}
        by_shape = {
            s: (sum(q in good for q in ids), len(ids))
            for s in sorted(set(shapes.values()))
            for ids in [[q for q in said[name] if shapes[q] == s]]
        }
        out["systems"][name] = {
            "good": len(good),
            "one_grader_says_good": sum(g.count("good") == 1 for g in said[name].values()),
            "bad_by_both": sum(g == ["bad", "bad"] for g in said[name].values()),
            "of": len(said[name]),
            "good_by_shape": {s: f"{k} of {n}" for s, (k, n) in by_shape.items()},
            "good_weighted_to_the_corpus": round(
                sum(share[s] * k / n for s, (k, n) in by_shape.items() if n), 3
            ),
        }
    a, b = names
    only_a, only_b = len(held[a] - held[b]), len(held[b] - held[a])
    out["paired"] = {
        f"only_{a}_good": only_a,
        f"only_{b}_good": only_b,
        "exact_p": round(sign_test(only_a, only_b), 4),
    }
    return out


def read_grades(path: Path, ids: Iterable[str]) -> Dict[str, Tuple[str, str]]:
    """One grader's sheet. An empty or unknown grade is an error and not a "bad"."""
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = {r["id"]: r for r in csv.DictReader(fh)}
    out, wrong = {}, []
    for qid in ids:
        grades = tuple(
            (rows.get(qid, {}).get(k) or "").strip().lower() for k in ("grade_1", "grade_2")
        )
        if any(g not in GRADES for g in grades):
            wrong.append(qid)
        out[qid] = grades
    if wrong:
        raise ValueError(f"{path.name}: no grade of {', '.join(GRADES)} for {', '.join(wrong)}")
    return out  # type: ignore[return-value]


# --- the commands -------------------------------------------------------------------------------


def _draw(args: argparse.Namespace, folder: Path) -> int:
    if (folder / "questions.jsonl").exists():
        print(f"already drawn in {folder}; a second draw would let a choice be made")
        return 2
    with CORPUS.open(encoding="utf-8-sig", newline="") as fh:
        corpus = [r["Question"] or "" for r in csv.DictReader(fh)]
    drawn = draw(corpus, args.n, args.seed, spent_questions())
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "questions.jsonl").open("w", encoding="utf-8", newline="\n") as out:
        out.writelines(json.dumps(q, ensure_ascii=False) + "\n" for q in drawn["questions"])
    (folder / "draw.json").write_text(
        json.dumps({k: drawn[k] for k in ("seed", "share")}, indent=1), encoding="utf-8"
    )
    _write_csv(
        folder / "criteria.csv",
        ("id", "question", "criterion"),
        ({"id": q["id"], "question": q["question"], "criterion": ""} for q in drawn["questions"]),
    )
    print(f"{len(drawn['questions'])} questions in {folder}; now fill in criteria.csv")
    return 0


def _ask(args: argparse.Namespace, folder: Path) -> int:
    questions, criteria = _rows(folder / "questions.jsonl"), read_criteria(folder / "criteria.csv")
    empty = [q["id"] for q in questions if not criteria.get(q["id"])]
    if empty:
        print(f"{len(empty)} criteria are empty; they are written before any answer is seen")
        return 2
    if not asking.server_ready(args.base_url):
        print(f"no healthy server at {args.base_url}; nothing was asked")
        return 3
    print_of, out = fingerprint(folder / "criteria.csv"), folder / f"answers_{args.tag}.jsonl"
    done = {r["id"] for r in _rows(out)} if out.is_file() else set()
    key, chats = asking.pipeline_key(), []
    asking.flush(args.redis_container, (asking._ROW_CACHE,))
    with out.open("a", encoding="utf-8", newline="\n") as fh:
        for q in questions:
            if q["id"] in done:
                continue
            chat = f"rehearsal-kb-{uuid.uuid4().hex[:12]}"
            chats.append(chat)
            asking.flush(args.redis_container, asking._DECISION_CACHES)
            asking.wait_until_cool(args.cool)
            began = time.time()
            res = asking.ask_pipeline(
                [{"role": "user", "content": q["question"]}],
                args.base_url, key, chat, args.email, args.timeout, True,
            )  # fmt: skip
            if "ConnectionError" in str(res.get("status")):
                print(f"lost the server at {q['id']}; ask again to go on")
                return 3
            res.pop("sent_back", None)
            row = {
                "id": q["id"],
                "answer": res.get("answer", ""),
                "status": res.get("status"),
                "seconds": round(time.time() - began, 1),
                "criteria": print_of,
                "answer_kind": res.get("answer_kind"),
            }
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"{q['id']} {row['seconds']:>6.1f}s {row['status']}", flush=True)
    asking.purge_chats(args.redis_container, chats)
    return 0


def _pack(args: argparse.Namespace, folder: Path) -> int:
    questions, now = _rows(folder / "questions.jsonl"), fingerprint(folder / "criteria.csv")
    sides: Dict[str, Dict[str, str]] = {}
    for tag in (args.a, args.b):
        path = folder / f"answers_{tag}.jsonl"
        rows = {r["id"]: r for r in _rows(path)} if path.is_file() else {}
        missing = [q["id"] for q in questions if q["id"] not in rows]
        if missing:
            print(f"{tag}: {len(missing)} questions have no answer yet")
            return 2
        if any(r["criteria"] != now for r in rows.values()):
            print(f"{tag} was asked under other criteria than criteria.csv holds now")
            return 2
        sides[tag] = {i: r["answer"] or "(no answer came back)" for i, r in rows.items()}
    rows_out, key = pack(questions, read_criteria(folder / "criteria.csv"), sides, args.seed)
    _write_csv(folder / "pack.csv", list(rows_out[0]), rows_out)
    (folder / "pack_key.json").write_text(json.dumps(key, indent=0), encoding="utf-8")
    print("pack.csv is for the graders; pack_key.json says which side is which and stays here")
    return 0


def _tally(args: argparse.Namespace, folder: Path) -> int:
    key = json.loads((folder / "pack_key.json").read_text(encoding="utf-8"))
    share = json.loads((folder / "draw.json").read_text(encoding="utf-8"))["share"]
    shapes = {q["id"]: q["shape"] for q in _rows(folder / "questions.jsonl")}
    graded = [read_grades(Path(p), key) for p in (args.first, args.second)]
    result = tally(graded, key, shapes, share)
    (folder / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result, indent=1))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command line entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--building", default="bldg1", help="whose answers these are")
    sub = ap.add_subparsers(dest="command", required=True)
    one = sub.add_parser("draw")
    one.add_argument("--seed", type=int, required=True)
    one.add_argument("--n", type=int, default=100)
    two = sub.add_parser("ask")
    two.add_argument("--tag", required=True)
    two.add_argument("--base-url", default="http://127.0.0.1:8000")
    two.add_argument("--email", default="occupant01@example.com")
    two.add_argument("--timeout", type=int, default=300)
    two.add_argument("--cool", type=int, default=0)
    two.add_argument("--redis-container", default="redis-memory-store")
    three = sub.add_parser("pack")
    three.add_argument("--a", required=True)
    three.add_argument("--b", required=True)
    three.add_argument("--seed", type=int, required=True)
    four = sub.add_parser("tally")
    four.add_argument("first")
    four.add_argument("second")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    folder = OUT / args.building / "c"
    return {"draw": _draw, "ask": _ask, "pack": _pack, "tally": _tally}[args.command](args, folder)


if __name__ == "__main__":
    raise SystemExit(main())
