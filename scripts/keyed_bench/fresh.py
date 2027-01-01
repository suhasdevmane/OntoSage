"""Fresh questions for every round, drawn the same way each time, so the rounds can be compared.

    python -m scripts.keyed_bench.fresh draw --name d1 --seed 101      # singles and first turns
    docker exec ontosage-orchestrator sh -c "cd /app && python -m scripts.keyed_bench.fresh follow --name d1"
    python -m scripts.keyed_bench.fresh ask --name d1 --tag start      # through the live endpoint
    python -m scripts.keyed_bench.fresh show --name d1 --tag start     # to be read and graded
    python -m scripts.keyed_bench.fresh pack --name held1 --a start --b end --seed 7
    docker exec ontosage-orchestrator sh -c "cd /app && python -m scripts.keyed_bench.fresh reach --name held5r"
    python -m scripts.keyed_bench.fresh tally --name held1 --grades grades.csv

Sets written by hand for one round and other sets written for the next cannot show that a system
got better: their questions differ. Here every set comes from the same place, the questions that
96 people wrote before the system existed, by a seeded draw that leaves out every question already
used. A conversation is one such question and three messages that a language model writes as the
same person, without seeing an answer, so nobody who changes the system chooses them.

A set whose name begins with ``held`` is asked before and after a round of work and read once, at
the end: ``show`` refuses it, ``pack`` puts the two answers of a question in a random order, and
the key to that order is in a file of its own.

A change of which part answers touches few questions, and a plain draw then mostly asks both sides
the same thing. ``draw --pool`` writes a larger draw to ``pool.jsonl``, and ``reach`` keeps of it
the questions that ``ONE_ENGINE_ENABLED`` sends elsewhere, by running the reading and the routing of
each and no more. It prints counts and no question; what it does not keep stays unused.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import re
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import ask as asking
from .building import REPO
from .part_c import (
    CORPUS,
    GRADES,
    SEALED,
    SPENT,
    _plain,
    _rows,
    _write_csv,
    sign_test,
    spent_questions,
)

OUT = REPO / "outputs/keyed_bench/fresh"
HELD = "held"
#: Whose questions are asked as the person who runs the building.
_RUNS_IT_RE = re.compile(r"facility|owner|health and safety|sustainab|IT/|developer", re.IGNORECASE)
MANAGER, OCCUPANT = "facility01@example.com", "occupant01@example.com"

_FOLLOW = """A person talks to an assistant that answers questions about the building they are in.
The person is: {who}.
Their first message was: "{first}"

Write the next three messages this same person sends. You do not see the assistant's answers, so
each message must make sense whatever the answer was. Write as people type in a chat: short,
plain, sometimes incomplete, leaning on what was said before ("and upstairs?", "why is that?",
"what about last week?", "who do I ask then?"). Stay on what a building could know about itself.
No greetings and no thanks. Answer with a JSON list of three strings and nothing else."""


def account_of(personas: str) -> str:
    """The account a question is asked from: the first role the person gave decides."""
    first = (personas or "").split(";")[0]
    return MANAGER if _RUNS_IT_RE.search(first) else OCCUPANT


def draw(
    corpus: Iterable[Dict[str, str]], singles: int, talks: int, seed: int, spent: Iterable[str]
) -> List[Dict[str, Any]]:
    """``singles`` questions and the first messages of ``talks`` conversations, a plain draw."""
    seen, free = set(spent), []
    for row in corpus:
        q = " ".join((row.get("Question") or "").split())
        if len(q.split()) < 4 or _plain(q) in seen:
            continue
        seen.add(_plain(q))
        free.append((q, row.get("Personas") or ""))
    if len(free) < singles + talks:
        raise ValueError(f"only {len(free)} questions are left")
    picked = random.Random(seed).sample(sorted(free), singles + talks)
    out = []
    for at, (q, who) in enumerate(picked):
        kind, n = ("single", at + 1) if at < singles else ("talk", at - singles + 1)
        name = f"{'S' if kind == 'single' else 'T'}{n:02d}"
        out.append(
            {"id": name, "kind": kind, "who": who, "email": account_of(who), "turns": [q]}
        )  # fmt: skip
    return out


def three_of(said: str) -> List[str]:
    """The three messages in a model's reply, or an empty list."""
    found = re.search(r"\[.*\]", said or "", re.DOTALL)
    try:
        held = json.loads(found.group(0)) if found else []
    except ValueError:
        return []
    held = [" ".join(str(x).split()) for x in held if str(x).strip()]
    return held if len(held) == 3 else []


def path_of(row: Dict[str, Any]) -> str:
    """Which way a turn was answered: the tool loop, a lane after it, or neither."""
    kind = row.get("answer_kind") or {}
    loop = kind.get("first_attempt") or {}
    if row.get("status") != "OK":
        return f"no answer ({row.get('status')})"
    if loop.get("accepted"):
        return "loop"
    return f"lane {row.get('lane')}" + (" after the loop" if loop.get("ran") else "")


def tools_of(row: Dict[str, Any]) -> List[str]:
    """The names of the lookups a turn ran."""
    loop = ((row.get("answer_kind") or {}).get("first_attempt")) or {}
    return [str(x).split("(")[0] for x in loop.get("searched") or []]


def pack(
    items: Sequence[Dict[str, Any]], sides: Dict[str, Dict[str, Dict[str, Any]]], seed: int
) -> Tuple[List[Dict[str, str]], Dict[str, List[str]]]:
    """(a row a turn with its two answers in a random order, which side is which).

    The order is drawn once a conversation: turns that lean on each other must be read as one.
    """
    rng, (a, b) = random.Random(seed), tuple(sides)
    rows, key = [], {}
    for item in items:
        order = [a, b] if rng.random() < 0.5 else [b, a]
        for n, question in enumerate(item["turns"], 1):
            turn = f"{item['id']}.{n}"
            key[turn] = order
            one, two = (sides[s].get(turn, {}).get("answer") or "(no answer)" for s in order)
            rows.append(
                {
                    "id": turn, "who": item["who"], "question": question, "answer_1": one,
                    "answer_2": two, "grade_1": "", "grade_2": "", "note": "",
                }
            )  # fmt: skip
    return rows, key


def tally(rows: Sequence[Dict[str, str]], key: Dict[str, List[str]]) -> Dict[str, Any]:
    """Each side's grades, singles and conversations apart, and the paired comparison."""
    sides = sorted({s for order in key.values() for s in order})
    held: Dict[str, Dict[str, str]] = {s: {} for s in sides}
    for row in rows:
        for side, grade in zip(key[row["id"]], (row["grade_1"], row["grade_2"])):
            if grade not in GRADES:
                raise ValueError(f"{row['id']}: no grade of {', '.join(GRADES)}")
            held[side][row["id"]] = grade
    out: Dict[str, Any] = {}
    for name, starts in (("singles", "S"), ("conversation turns", "T"), ("all", "")):
        part = {s: {t: g for t, g in held[s].items() if t.startswith(starts)} for s in sides}
        said = {s: dict(Counter(part[s].values())) for s in sides}
        if len(sides) == 2:
            a, b = sides
            only_a = sum(part[a][t] == "good" != part[b][t] for t in part[a])
            only_b = sum(part[b][t] == "good" != part[a][t] for t in part[a])
            said["paired"] = {
                f"only_{a}_good": only_a,
                f"only_{b}_good": only_b,
                "exact_p": round(sign_test(only_a, only_b), 4),
            }
        out[name] = said
    return out


# --- the commands -------------------------------------------------------------------------------


def _write_items(path: Path, items: Iterable[Dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as out:
        out.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in items)


def _draw(args: argparse.Namespace) -> int:
    path = OUT / args.name / ("pool.jsonl" if args.pool else "questions.jsonl")
    if path.exists():
        print(f"{path} is drawn already; a second draw would let a choice be made")
        return 2
    spent = set(spent_questions((SPENT, SEALED)))
    for other in OUT.glob("*/questions.jsonl"):
        spent |= {_plain(q) for item in _rows(other) for q in item["turns"]}
    with CORPUS.open(encoding="utf-8-sig", newline="") as fh:
        items = draw(csv.DictReader(fh), args.singles, args.talks, args.seed, spent)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_items(path, items)
    print(f"{args.singles} questions and {args.talks} first messages in {path}")
    return 0


async def _write_follow_ups(items: List[Dict[str, Any]], path: Path) -> int:
    from orchestrator.llm_manager import llm_manager

    async def write(item: Dict[str, Any]) -> bool:
        who = (item["who"] or "a visitor").split(";")[0]
        for _ in range(4):
            said = await llm_manager.generate(
                _FOLLOW.format(who=who, first=item["turns"][0]),
                provider_kwargs={"reasoning_effort": "low"},
            )
            more = three_of(said)
            if more:
                item["turns"] += more
                return True
        print(f"{item['id']}: no three messages came back")
        return False

    left = [x for x in items if x["kind"] == "talk" and len(x["turns"]) == 1]
    wrote = 0
    for at in range(0, len(left), 2):  # the model's server is shared: two at a time
        wrote += sum(await asyncio.gather(*(write(x) for x in left[at : at + 2])))
        _write_items(path, items)
    return wrote


def _follow(args: argparse.Namespace) -> int:
    path = OUT / args.name / "questions.jsonl"
    wrote = asyncio.run(_write_follow_ups(_rows(path), path))
    print(f"{wrote} conversations have their follow-ups; none is printed")
    return 0


async def _routed(item: Dict[str, Any], orchestrator: Any) -> Dict[str, str]:
    """How a question is read and who answers it, today and with the one engine; nothing is run."""
    from orchestrator.services.agent import first_attempt, one_engine
    from shared.models import ConversationState, Message

    question = item["turns"][0]
    state = ConversationState(
        conversation_id=f"rehearsal-kb-{uuid.uuid4().hex[:12]}",
        title="a scan of the routing",  # a conversation with a name of its own is not named again
        user_message=question,
        messages=[Message(role="user", content=question)],
        intermediate_results={"user_role": "occupant"},
    )
    state = await orchestrator._dialogue_node(state)
    target = orchestrator._route_to_lane(state)
    lane, bus = str(state.current_intent or ""), state.intermediate_results
    now, why = first_attempt._wanted_in_its_lanes(lane, target, question, bus, True)
    code = "" if now else one_engine.decided_by_code(lane, question, bus)
    return {
        "lane": lane, "node": str(target), "now": "loop" if now else "lane", "why": why,
        "then": "loop" if now or not code else "lane", "code": code,
    }  # fmt: skip


async def _scan(folder: Path, at_once: int) -> int:
    from orchestrator.redis_manager import redis_manager
    from orchestrator.workflow import WorkflowOrchestrator
    from shared.config import settings

    settings.AGENT_FIRST_EARLY = False  # the loop itself is not to start
    await redis_manager.connect()
    orchestrator = WorkflowOrchestrator(redis_manager=redis_manager)
    out = folder / "reach.jsonl"
    done = {r["id"]: r for r in _rows(out)} if out.is_file() else {}
    left = [x for x in _rows(folder / "pool.jsonl") if x["id"] not in done]
    ours = asyncio.Semaphore(at_once)

    async def read(item: Dict[str, Any], fh: Any) -> None:
        async with ours:
            try:
                routed = await _routed(item, orchestrator)
            except (ImportError, NameError, AttributeError, TypeError):
                raise  # a fault of this script, the same for every question
            except Exception as exc:
                print(f"{item['id']}: {type(exc).__name__}")
                return
        done[item["id"]] = {**item, **routed}
        fh.write(json.dumps(done[item["id"]], ensure_ascii=False) + "\n")
        fh.flush()

    with out.open("a", encoding="utf-8", newline="\n") as fh:
        await asyncio.gather(*(read(x, fh) for x in left))
    rows = list(done.values())
    if not rows:
        print("no question was read")
        return 1
    moved = [r for r in rows if r["now"] != r["then"]]
    keep = ("id", "kind", "who", "email", "turns")
    _write_items(folder / "questions.jsonl", [{k: r[k] for k in keep} for r in moved])
    stay = Counter(r["code"].split(" (")[0] for r in rows if r["then"] == "lane")
    print(f"{len(rows)} questions read; {sum(r['now'] == 'loop' for r in rows)} are the loop's now")
    print(f"{len(moved)} move to it: {dict(Counter(r['lane'] for r in moved))}")
    print(f"{sum(stay.values())} stay with code: {dict(stay)}")
    return 0


def _reach(args: argparse.Namespace) -> int:
    return asyncio.run(_scan(OUT / args.name, args.at_once))


def _ask(args: argparse.Namespace) -> int:
    folder = OUT / args.name
    items = _rows(folder / "questions.jsonl")
    short = [x["id"] for x in items if x["kind"] == "talk" and len(x["turns"]) < 4]
    if short and not args.short:
        print(f"{len(short)} conversations have no follow-ups; run follow, or say --short")
        return 2
    if args.only:
        items = [x for x in items if x["id"] in args.only.split(",")]
    if not asking.server_ready(args.base_url):
        print(f"no healthy server at {args.base_url}; nothing was asked")
        return 3
    out = folder / f"answers_{args.tag}.jsonl"
    done = {r["id"] for r in _rows(out)} if out.is_file() else set()
    key, quiet = asking.pipeline_key(), args.name.startswith(HELD)
    asking.flush(args.redis_container, (asking._ROW_CACHE,))
    if not done:
        asking.forget_askers(args.redis_container, [x["email"] for x in items])
    with out.open("a", encoding="utf-8", newline="\n") as fh:
        for item in items:
            if f"{item['id']}.{len(item['turns'])}" in done:
                continue
            chat, messages = f"rehearsal-kb-{uuid.uuid4().hex[:12]}", []
            asking.flush(args.redis_container, asking._DECISION_CACHES)
            for n, question in enumerate(item["turns"], 1):
                messages.append({"role": "user", "content": question})
                degrees = asking.wait_until_cool(args.cool)
                machine, began = asking.machine_ms(), time.time()
                res = asking.ask_pipeline(
                    messages, args.base_url, key, chat, item["email"], args.timeout, True
                )
                if "ConnectionError" in str(res.get("status")):
                    print(f"lost the server at {item['id']}.{n}; ask again to go on")
                    return 3
                # As the chat window does, the answer goes back with its progress panel.
                messages.append(
                    {"role": "assistant", "content": res.pop("sent_back", "") or res["answer"]}
                )
                row = {
                    "id": f"{item['id']}.{n}", "question": question, "answer": res["answer"],
                    "status": res["status"], "seconds": round(time.time() - began, 1),
                    "asked_at": int(began), "lane": res.get("lane"), "route": res.get("route"),
                    "answer_kind": res.get("answer_kind"), "machine_ms": machine,
                    "card_degrees": degrees,
                }  # fmt: skip
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                fh.flush()
                shown = "" if quiet else f"{path_of(row)} | {question[:70]}"
                print(f"{row['id']} {row['seconds']:>6.1f}s {row['status']} {shown}", flush=True)
            asking.purge_chats(args.redis_container, [chat])
    return 0


def _show(args: argparse.Namespace) -> int:
    if args.name.startswith(HELD) and not args.at_the_end:
        print("this set is read once, at the end of the round")
        return 2
    rows = _rows(OUT / args.name / f"answers_{args.tag}.jsonl")
    want = set(args.only.split(",")) if args.only else None
    for row in rows:
        if want and row["id"] not in want and row["id"].split(".")[0] not in want:
            continue
        loop = ((row.get("answer_kind") or {}).get("first_attempt")) or {}
        said = re.split(r"<details\b", row["answer"])[0].strip()
        print(f"\n### {row['id']} [{path_of(row)}, {row['seconds']} s] {row['question']}")
        print(said[: args.width])
        if args.lookups:
            print("  ~ " + "; ".join(str(x)[:200] for x in loop.get("searched") or [])[:900])
    return 0


def _paths(args: argparse.Namespace) -> int:
    rows = _rows(OUT / args.name / f"answers_{args.tag}.jsonl")
    print(json.dumps(Counter(path_of(r) for r in rows).most_common(), indent=0))
    print(json.dumps(Counter(t for r in rows for t in set(tools_of(r))).most_common(20)))
    times = sorted(r["seconds"] for r in rows)
    slow = times[min(len(times) - 1, int(0.9 * len(times)))]
    print(f"{len(times)} turns, median {times[len(times) // 2]} s, 90th percentile {slow} s")
    loops = sorted(r["machine_ms"] for r in rows if r.get("machine_ms"))
    if loops:
        print(f"the machine took {loops[len(loops) // 2]} ms over the fixed loop")
    return 0


def _pack(args: argparse.Namespace) -> int:
    folder = OUT / args.name
    items = _rows(folder / "questions.jsonl")
    sides = {
        tag: {r["id"]: r for r in _rows(folder / f"answers_{tag}.jsonl")}
        for tag in (args.a, args.b)
    }
    for side in sides.values():
        for row in side.values():
            row["answer"] = re.split(r"<details\b", row["answer"])[0].strip()
    rows, key = pack(items, sides, args.seed)
    _write_csv(folder / "pack.csv", list(rows[0]), rows)
    (folder / "pack_key.json").write_text(json.dumps(key, indent=0), encoding="utf-8")
    print(f"{len(rows)} turns in pack.csv; pack_key.json says which side is which")
    return 0


def _tally(args: argparse.Namespace) -> int:
    folder = OUT / args.name
    key = json.loads((folder / "pack_key.json").read_text(encoding="utf-8"))
    with Path(args.grades).open(encoding="utf-8-sig", newline="") as fh:
        result = tally(list(csv.DictReader(fh)), key)
    (folder / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result, indent=1))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command line entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    parts = {
        name: sub.add_parser(name)
        for name in ("draw", "follow", "reach", "ask", "show", "paths", "pack", "tally")
    }
    for part in parts.values():
        part.add_argument("--name", required=True, help="the set, such as d1 or held1")
    parts["draw"].add_argument("--seed", type=int, required=True)
    parts["draw"].add_argument("--singles", type=int, default=30)
    parts["draw"].add_argument("--talks", type=int, default=10)
    parts["draw"].add_argument("--pool", action="store_true", help="for reach: to pool.jsonl")
    parts["reach"].add_argument("--at-once", type=int, default=2)
    for name in ("ask", "show", "paths"):
        parts[name].add_argument("--tag", required=True, help="which code or setting answered")
    for name in ("ask", "show"):
        parts[name].add_argument("--only", default="", help="ids, with commas")
    parts["ask"].add_argument("--base-url", default="http://127.0.0.1:8000")
    parts["ask"].add_argument("--timeout", type=int, default=300)
    parts["ask"].add_argument("--short", action="store_true", help="ask one-turn conversations")
    parts["ask"].add_argument(
        "--cool", type=int, default=0, help="wait for the graphics card to be this cool, in C"
    )
    parts["ask"].add_argument("--redis-container", default="redis-memory-store")
    parts["show"].add_argument("--width", type=int, default=900)
    parts["show"].add_argument("--lookups", action="store_true")
    parts["show"].add_argument("--at-the-end", action="store_true")
    parts["pack"].add_argument("--a", required=True)
    parts["pack"].add_argument("--b", required=True)
    parts["pack"].add_argument("--seed", type=int, required=True)
    parts["tally"].add_argument("--grades", required=True)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return globals()[f"_{args.command}"](args)


if __name__ == "__main__":
    raise SystemExit(main())
