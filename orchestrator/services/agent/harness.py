"""Ask the second attempt's loop a file of questions, on its own. A measuring entry, not a lane.

    python -m orchestrator.services.agent.harness --in questions.jsonl --out answers.jsonl

Run INSIDE the orchestrator container, where the graph, the stores and the model route resolve
as they do for the running system (``scripts/keyed_bench/ask.py --system agent`` does that).
Each input line is ``{"qid": ..., "turns": [...]}``: one question, or a conversation asked in
order with the earlier turns given to the loop as the running system gives them. Each output
line holds, per turn, the answer, how the loop ended, every lookup with its status, and the
verdict the second attempt would reach on it (``second_attempt.decide``), so the acceptance rule
is measured on the same run.

Nothing in the orchestrator imports this module.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from . import loop as agent_loop
from . import second_attempt
from .toolbox import Toolbox, compact


def _step_for_file(step: Dict[str, Any]) -> Dict[str, Any]:
    """A step as it is kept: what was asked, its status, and the result cut to a readable size."""
    return {
        "tool": step.get("tool"),
        "arguments": step.get("arguments"),
        "status": step.get("status"),
        "seconds": step.get("seconds"),
        "result": compact(step.get("result") or {}, budget=1500),
    }


def _row(question: str, started: datetime, result: Dict[str, Any]) -> Dict[str, Any]:
    """One answered turn as it is written out."""
    steps: List[Dict[str, Any]] = result.get("steps") or []
    binding = second_attempt.bind(str(result.get("answer") or ""), steps, question)
    verdict = second_attempt.decide(result, binding)
    return {
        "question": question,
        "answer": result.get("answer") or "",
        "outcome": result.get("outcome"),
        "started_at": started.isoformat(timespec="seconds"),
        "seconds": result.get("seconds"),
        "model_calls": result.get("model_calls"),
        "tool_calls": result.get("tool_calls"),
        "hit_call_limit": result.get("hit_call_limit"),
        "error": result.get("error") or "",
        "established": result.get("established"),
        "binding": {k: v for k, v in binding.items() if k != "report"},
        "accepted": bool(verdict.get("accepted")),
        "verdict": verdict.get("tally"),
        "verdict_reason": verdict.get("reason"),
        "steps": [_step_for_file(s) for s in steps],
    }


async def run(path_in: str, path_out: str, limit: int = 0, role: str = "occupant") -> int:
    """Ask each question once; one output line a question, written as it finishes.

    ``role`` is the reader the access policy is consulted for, as the RBAC session would give it.
    """
    from orchestrator.llm_manager import llm_manager
    from orchestrator.services.requested_interval import building_local_now

    with open(path_in, encoding="utf-8") as fh:
        questions = [json.loads(line) for line in fh if line.strip()]
    if limit:
        questions = questions[:limit]
    toolbox = await Toolbox.live(fresh_process=True, role=role)
    with open(path_out, "w", encoding="utf-8", newline="\n") as out:
        for index, item in enumerate(questions, 1):
            history: List[Dict[str, Any]] = []
            carried: List[Dict[str, Any]] = []
            rows: List[Dict[str, Any]] = []
            for question in item.get("turns") or [str(item.get("question") or "")]:
                toolbox.question = question  # what the access policy reads for this question
                started = datetime.now(timezone.utc)
                result = await agent_loop.answer(
                    question,
                    toolbox,
                    llm_manager.generate_with_tools,
                    building_local_now().strftime("%Y-%m-%d %H:%M (%A)"),
                    history=history,
                    earlier_focus=carried,
                )
                carried = result.get("focus") or []
                row = _row(question, started, result)
                rows.append(row)
                history += [
                    {"role": "user", "content": question},
                    {"role": "assistant", "content": row["answer"]},
                ]
                print(
                    f"[{index}.{len(rows)}] {item.get('qid')} {row['seconds']}s {row['outcome']} "
                    f"lookups={row['tool_calls']} verdict={row['verdict']}",
                    flush=True,
                )
            out.write(
                json.dumps({"qid": item.get("qid"), "turns": rows}, ensure_ascii=False, default=str)
                + "\n"
            )
            out.flush()
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command line entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--in", dest="path_in", required=True)
    ap.add_argument("--out", dest="path_out", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--role", default="occupant", help="the reader's RBAC role, for the policy")
    args = ap.parse_args(argv)
    return asyncio.run(run(args.path_in, args.path_out, args.limit, args.role))


if __name__ == "__main__":
    sys.exit(main())
