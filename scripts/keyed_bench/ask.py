"""Ask one half of the keyed benchmark of the running system and record what came back.

    python -m scripts.keyed_bench.ask --half dev                    # the pipeline, through /v1
    python -m scripts.keyed_bench.ask --half dev --system loop      # the tool-calling assistant
    python -m scripts.keyed_bench.ask --half dev --system agent     # the product's own loop, alone

The pipeline is asked through the call Open WebUI makes: ``/v1/chat/completions`` with a chat id
and a forwarded user, the model's decision caches flushed before every turn so each answer is
a first pass. A conversation keeps one chat id and sends its history, as the client does.

Open WebUI streams, and sends each earlier answer back with its progress panel in front. Every
run up to 26 December 2026 asked in one piece and sent back the plain answer, which hid a fault
that only follow-ups in the chat window have (BUG-2059). ``--stream`` asks as the window does.

The asker never reads a key's value. For "right now" questions it records, straight after the
answer, what the series held in the minutes around the ask, because that is the only moment a
"now" key can be taken.

Writes ``answers_<system>_run<N>.jsonl`` beside the questions.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .building import REPO, Building, UnsupportedStore, load_env
from .generate import half_folder

#: Caches that hold a model's decision about a question; flushed before every turn.
_DECISION_CACHES = ("resp_cache:*", "cache:intent:*", "cqir_compile:*")
#: The row cache; flushed once per run, because within a run the rows do not change.
_ROW_CACHE = "cache:sparql*"
#: How far back a "right now" answer may reach and still be the current reading.
NOW_REACH = timedelta(minutes=20)


def _redis(container: str, script: str, timeout: int = 60) -> bool:
    try:
        done = subprocess.run(
            ["docker", "exec", container, "sh", "-c", script], capture_output=True, timeout=timeout
        )
        return done.returncode == 0
    except Exception:  # noqa: BLE001 - a failed flush is reported by the caller
        return False


def flush(container: str, patterns: Sequence[str]) -> bool:
    """Delete every Redis key matching the patterns."""
    script = " ; ".join(
        f'redis-cli --scan --pattern "{p}" | xargs -r redis-cli DEL >/dev/null' for p in patterns
    )
    return _redis(container, script)


def forget_askers(container: str, emails: Sequence[str]) -> List[str]:
    """Remove the alerts and preferences the test askers left behind, and nobody else's.

    The same few accounts ask in every run, so an alert set in one run made the next one say that it
    exists already (CAVEAT-2757). Only accounts with a test address are touched.
    """
    names = {e.split("@")[0] for e in emails if e.endswith("@example.com")}
    ours = sorted(n for n in names if re.fullmatch(r"[a-z]+\d{2}", n))
    patterns = [p for n in ours for p in (f"user:alert:*:{n}:*", f"user:pref:{n}:*")]
    if patterns:
        flush(container, patterns)
    return ours


def purge_chats(container: str, chat_ids: Sequence[str]) -> None:
    """Remove the conversation state this run created, and only that."""
    ids = sorted({c for c in chat_ids if c.startswith("rehearsal-")})
    for start in range(0, len(ids), 40):
        chunk = " ".join(ids[start : start + 40])
        _redis(
            container,
            f'for id in {chunk}; do for pat in "conversation:owui_${{id}}*" "messages:owui_${{id}}*"; '
            'do redis-cli --scan --pattern "$pat" | xargs -r redis-cli DEL >/dev/null; done; done',
            timeout=180,
        )


def pipeline_key() -> str:
    """The key ``/v1`` accepts, from the active building's env file."""
    return load_env(REPO / ".env").get("PIPELINE_API_KEY", "").split("#")[0].strip()


def chip_temperature() -> Optional[int]:
    """The graphics chip's temperature in °C; None where there is none to read."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return int(out.stdout.split()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def wait_until_cool(limit: int, at_most_s: int = 180) -> Optional[int]:
    """Wait until the chip is at ``limit`` °C or below, and return its temperature.

    A laptop asked without a pause reached 87 °C and its clock was seen at 330 in place of
    2,250 MHz. Seconds measured there are the laptop's and not the system's.
    """
    until = time.time() + at_most_s
    now = chip_temperature()
    while limit and now is not None and now > limit and time.time() < until:
        time.sleep(5)
        now = chip_temperature()
    return now


def machine_ms() -> int:
    """How long this machine takes over a fixed loop now, in milliseconds.

    A laptop in its power-saving mode ran at a fifth of its speed for a night, and answers that
    took 19 s one evening took 28 s the next morning. Seconds are compared between two runs only
    where this is the same.
    """
    began, total = time.perf_counter(), 0
    for n in range(500_000):
        total += n
    return round(1000 * (time.perf_counter() - began))


def ask_pipeline(
    messages: List[Dict[str, str]],
    base_url: str,
    key: str,
    chat_id: str,
    email: str,
    timeout: int,
    stream: bool = False,
) -> Dict[str, Any]:
    """One turn through ``/v1/chat/completions``; never raises."""
    import requests

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "X-Chat-Id": chat_id,
        "X-OpenWebUI-User-Email": email,
    }
    body = {"model": "ontosage", "messages": messages, "stream": stream}
    try:
        resp = requests.post(
            f"{base_url.rstrip('/')}/v1/chat/completions",
            json=body,
            headers=headers,
            timeout=timeout,
            stream=stream,
        )
        if stream and resp.status_code == 200:
            raw, payload = read_stream(resp.iter_lines())
            said = _PANEL_RE.sub("", raw, count=1).strip()
            return {**_turn(said, payload), "sent_back": raw}
    except requests.exceptions.Timeout:
        return {"answer": "", "status": "TIMEOUT"}
    except Exception as exc:  # noqa: BLE001 - recorded as the turn's status
        if "timed out" in str(exc).lower():  # a stream that falls silent is a ConnectionError
            return {"answer": "", "status": "TIMEOUT"}
        return {"answer": "", "status": f"ERROR {type(exc).__name__}"}
    if resp.status_code != 200:
        return {"answer": resp.text[:400], "status": f"HTTP {resp.status_code}"}
    try:
        payload = resp.json()
        content = payload["choices"][0]["message"]["content"] or ""
    except Exception:  # noqa: BLE001
        return {"answer": resp.text[:400], "status": "BAD_RESPONSE"}
    return _turn(content, payload)


#: The progress panel a streamed answer begins with.
_PANEL_RE = re.compile(r"\A\s*<details\b.*?</details>\s*", re.DOTALL)


def read_stream(lines: Iterable[bytes]) -> Tuple[str, Dict[str, Any]]:
    """(everything streamed, the last chunk, which carries the ``ontosage_`` fields)."""
    raw, last = "", {}
    for line in lines:
        text = line.decode("utf-8") if isinstance(line, bytes) else line
        if not text.startswith("data: ") or text[6:].strip() == "[DONE]":
            continue
        chunk = json.loads(text[6:])
        choice = (chunk.get("choices") or [{}])[0]
        raw += (choice.get("delta") or {}).get("content") or ""
        if choice.get("finish_reason"):
            last = chunk
    return raw, last


def _turn(content: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """What one answer's payload says of itself, under this file's names."""
    # The payload's own names carry the ``ontosage_`` prefix. Until the six baseline runs had
    # been taken this read ``turn_outcome`` and ``retrieval_outcome`` without it, so every
    # baseline row holds None for both: a fault of this script, not of the system.
    return {
        "answer": content,
        "status": "OK" if content.strip() else "EMPTY",
        "lane": payload.get("ontosage_intent"),
        "route": payload.get("ontosage_route"),
        "turn_outcome": payload.get("ontosage_turn_outcome"),
        "retrieval_outcome": payload.get("ontosage_retrieval_outcome"),
        "answer_kind": payload.get("ontosage_answer_kind"),
        "plan_trace": payload.get("ontosage_plan_trace"),
        "evidence_record": payload.get("ontosage_evidence_record"),
        "sources": payload.get("ontosage_sources"),
    }


def now_values(
    building: Building, key: Dict[str, Any], asked: datetime, finished: datetime
) -> Dict:
    """What each candidate series held around the ask: the key of a "right now" question."""
    start = (asked - NOW_REACH).replace(tzinfo=None)
    end = finished.replace(tzinfo=None) + timedelta(seconds=5)
    out: Dict[str, Any] = {"window_utc": [start.isoformat(), end.isoformat()], "series": []}
    for series in key.get("series", []):
        try:
            values = building.stores.values(series["uuid"], series["store"], start, end)
        except UnsupportedStore:
            values = []
        out["series"].append({**series, "values": sorted(set(values)), "n": len(values)})
    return out


def _run_stamp() -> str:
    """A name no other run started in the same second can share (CAVEAT-1772)."""
    return f"{datetime.now():%Y%m%d_%H%M%S}_{os.getpid()}"


def _load(folder: Path) -> tuple:
    questions = [
        json.loads(x)
        for x in (folder / "questions.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    keys = {
        json.loads(x)["qid"]: json.loads(x)
        for x in (folder / "keys.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    return questions, keys


def server_ready(base_url: str, wait_s: float = 300.0, pause_s: float = 3.0) -> bool:
    """Whether the server answers its health check, waiting for one that is starting."""
    until = time.time() + wait_s
    while True:
        try:
            with urllib.request.urlopen(f"{base_url.rstrip('/')}/health", timeout=5) as got:
                if got.status == 200:
                    return True
        except (OSError, ValueError):
            pass
        if time.time() >= until:
            return False
        time.sleep(pause_s)


def run_pipeline(args: argparse.Namespace, building: Building, folder: Path, out: Path) -> int:
    """Ask every instance of the half through ``/v1``."""
    if not server_ready(args.base_url):
        print(f"no healthy server at {args.base_url}; nothing was asked", file=sys.stderr)
        return 3
    key = pipeline_key()
    if not key:
        print("no PIPELINE_API_KEY in .env", file=sys.stderr)
        return 2
    questions, keys = _load(folder)
    if args.only:
        wanted = set(args.only.split(","))
        questions = [q for q in questions if q["klass"] in wanted or q["qid"] in wanted]
    if args.limit:
        questions = questions[: args.limit]
    done = set()
    if args.resume and out.is_file():
        done = {
            json.loads(x)["qid"] for x in out.read_text(encoding="utf-8").splitlines() if x.strip()
        }
    flush(args.redis_container, (_ROW_CACHE,))
    chats: List[str] = []
    asked_n = 0
    with out.open("a" if args.resume else "w", encoding="utf-8", newline="\n") as fh:
        for q in questions:
            if q["qid"] in done:
                continue
            chat_id = f"rehearsal-kb-{uuid.uuid4().hex[:12]}"
            chats.append(chat_id)
            messages: List[Dict[str, str]] = []
            turns: List[Dict[str, Any]] = []
            for index, text in enumerate(q["turns"]):
                flush(args.redis_container, _DECISION_CACHES)
                messages.append({"role": "user", "content": text})
                chip, machine = wait_until_cool(args.cool), machine_ms()
                asked = datetime.now(timezone.utc)
                t0 = time.time()
                res = ask_pipeline(
                    messages, args.base_url, key, chat_id, args.email, args.timeout, args.stream
                )
                sent_back = res.pop("sent_back", None) or res.get("answer", "")
                seconds = round(time.time() - t0, 1)
                finished = datetime.now(timezone.utc)
                if "ConnectionError" in str(res.get("status")):
                    # The question was never put. Going on would write a whole run of blanks, as
                    # it did on 25 December when the server was still starting.
                    print(f"lost the server at {q['qid']}; go on with --resume", file=sys.stderr)
                    return 3
                messages.append({"role": "assistant", "content": sent_back})
                turn = {
                    "question": text,
                    **res,
                    "seconds": seconds,
                    **({"streamed": True} if args.stream else {}),
                    **({} if chip is None else {"chip_c": chip}),
                    "machine_ms": machine,
                    "asked_utc": asked.isoformat(timespec="seconds"),
                    "finished_utc": finished.isoformat(timespec="seconds"),
                }
                turn_key = keys[q["qid"]]["turns"][index]
                if turn_key.get("kind") == "now":
                    turn["now"] = now_values(building, turn_key, asked, finished)
                turns.append(turn)
                asked_n += 1
                print(
                    f"[{asked_n}] {q['qid']}.{index + 1} {seconds:>6.1f}s {res.get('status')} "
                    f"lane={res.get('lane')}",
                    flush=True,
                )
            fh.write(
                json.dumps(
                    {
                        "qid": q["qid"],
                        "klass": q["klass"],
                        "system": "pipeline",
                        "run": args.run,
                        "turns": turns,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            fh.flush()
    purge_chats(args.redis_container, chats)
    return 0


def run_loop(args: argparse.Namespace, building: Building, folder: Path, out: Path) -> int:
    """Ask the single-turn instances of the half of the tool-calling assistant.

    The assistant keeps no conversation, so follow-up instances are left out and say so.
    """
    questions, keys = _load(folder)
    if args.only:
        wanted = set(args.only.split(","))
        questions = [q for q in questions if q["klass"] in wanted or q["qid"] in wanted]
    single = [q for q in questions if len(q["turns"]) == 1]
    if args.limit:
        single = single[: args.limit]
    stamp = _run_stamp()
    feed = folder / f"_loop_in_{stamp}.jsonl"
    feed.write_text(
        "".join(
            json.dumps({"qid": q["qid"], "question": q["turns"][0], "set": "DEV"}) + "\n"
            for q in single
        ),
        encoding="utf-8",
    )
    name = f"keyed_{building.building_id}_{args.part}_{args.half}_run{args.run}_{stamp}.jsonl"
    code = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts" / "instructed_baseline" / "launch.py"),
            "--in",
            str(feed),
            "--out",
            name,
        ]
    ).returncode
    produced = REPO / "outputs" / "instructed_baseline" / name
    rows = (
        [json.loads(x) for x in produced.read_text(encoding="utf-8").splitlines() if x.strip()]
        if produced.is_file()
        else []
    )
    by_qid = {r["qid"]: r for r in rows}
    with out.open("w", encoding="utf-8", newline="\n") as fh:
        for q in questions:
            row = by_qid.get(q["qid"])
            if row is None:
                reason = "NOT_ASKED (keeps no conversation)" if len(q["turns"]) > 1 else "NOT_ASKED"
                turns = [{"question": t, "answer": "", "status": reason} for t in q["turns"]]
            else:
                asked = datetime.fromisoformat(row["started_at"])
                finished = asked + timedelta(seconds=float(row.get("seconds") or 0))
                status = "OK" if (row.get("answer") or "").strip() else "EMPTY"
                if row.get("provider_failure"):
                    status = "PROVIDER_FAILURE"
                elif row.get("hit_step_limit"):
                    status = "STEP_LIMIT"
                turn = {
                    "question": q["turns"][0],
                    "answer": row.get("answer") or "",
                    "status": status,
                    "seconds": row.get("seconds"),
                    "asked_utc": asked.isoformat(timespec="seconds"),
                    "finished_utc": finished.isoformat(timespec="seconds"),
                    "tools": [s.get("action") for s in row.get("steps", [])],
                    "error": row.get("error"),
                }
                turn_key = keys[q["qid"]]["turns"][0]
                if turn_key.get("kind") == "now":
                    turn["now"] = now_values(building, turn_key, asked, finished)
                turns = [turn]
            fh.write(
                json.dumps(
                    {
                        "qid": q["qid"],
                        "klass": q["klass"],
                        "system": "loop",
                        "run": args.run,
                        "turns": turns,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    feed.unlink(missing_ok=True)
    return code


AGENT_CONTAINER = "ontosage-orchestrator"


def _agent_turn(
    building: Building, question: str, key: Dict[str, Any], row: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """One turn as the scorer reads it, from the harness's row for it."""
    if row is None:
        return {"question": question, "answer": "", "status": "NOT_ASKED"}
    asked = datetime.fromisoformat(row["started_at"])
    finished = asked + timedelta(seconds=float(row.get("seconds") or 0))
    status = "OK" if (row.get("answer") or "").strip() else "EMPTY"
    if row.get("outcome") == "provider_failed":
        status = "PROVIDER_FAILURE"
    elif row.get("hit_call_limit"):
        status = "STEP_LIMIT"
    steps = row.get("steps", [])
    turn = {
        "question": question,
        "answer": row.get("answer") or "",
        "status": status,
        "seconds": row.get("seconds"),
        "asked_utc": asked.isoformat(timespec="seconds"),
        "finished_utc": finished.isoformat(timespec="seconds"),
        "tools": [s.get("tool") for s in steps],
        "tool_statuses": [s.get("status") for s in steps],
    }
    for name in (
        "steps", "model_calls", "established", "binding", "accepted", "verdict",
        "verdict_reason", "error",
    ):  # fmt: skip
        turn[name] = row.get(name)
    if key.get("kind") == "now":
        turn["now"] = now_values(building, key, asked, finished)
    return turn


def run_agent(args: argparse.Namespace, building: Building, folder: Path, out: Path) -> int:
    """Ask the half of the PRODUCT's own tool-calling loop, conversations included.

    ``orchestrator/services/agent`` on its own, not as the second attempt of a turn: every
    question goes to the loop, whatever the pipeline would have answered. It is what the plan's
    "loop first, by measurement" needs class by class, and each row also carries the verdict the
    second attempt would reach on that answer (accepted or not, and why). A conversation's
    earlier turns are given to the loop as the running system would give them.

    The work is split over ``--shards`` processes, interleaved so each gets some of every class.
    Do not stop this command by killing it: the processes it started in the container go on.
    Two is the most the reading store allows: each process opens a pool per store, and a third
    one lost 13 stores to "too many connections" (CAVEAT-1772's sibling fault, 25 December).
    """
    questions, keys = _load(folder)
    if args.only:
        wanted = set(args.only.split(","))
        questions = [q for q in questions if q["klass"] in wanted or q["qid"] in wanted]
    asked = questions[: args.limit] if args.limit else questions
    stamp = _run_stamp()
    inside = f"/app/outputs/{folder.relative_to(REPO / 'outputs').as_posix()}"
    # Longest first, so the processes finish together.
    ordered = sorted(asked, key=lambda q: -len(q["turns"]))
    parts = [x for x in (ordered[i :: args.shards] for i in range(args.shards)) if x]
    running = []
    for index, part in enumerate(parts):
        feed = folder / f"_agent_in_{stamp}_{index}.jsonl"
        produced = folder / f"_agent_out_{stamp}_{index}.jsonl"
        feed.write_text(
            "".join(json.dumps({"qid": q["qid"], "turns": q["turns"]}) + "\n" for q in part),
            encoding="utf-8",
        )
        command = ["docker", "exec", "-e", "PYTHONPATH=/app", "-w", "/app"]
        if args.provider:
            # Only inside the container: the loop runs there, so this shell's own
            # MODEL_PROVIDER changes nothing (25 December: a "local" run used the gateway).
            command += ["-e", f"MODEL_PROVIDER={args.provider}"]
        command.append(AGENT_CONTAINER)
        command += ["python", "-m", "orchestrator.services.agent.harness"]
        command += ["--in", f"{inside}/{feed.name}", "--out", f"{inside}/{produced.name}"]
        running.append((subprocess.Popen(command), feed, produced))
        time.sleep(3)
    code = 0
    by_qid: Dict[str, List[Dict[str, Any]]] = {}
    for process, feed, produced in running:
        code = process.wait() or code
        if produced.is_file():
            for line in produced.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    by_qid[row["qid"]] = row["turns"]
            produced.unlink()
        feed.unlink(missing_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as fh:
        for q in questions:
            rows = by_qid.get(q["qid"]) or []
            turns = [
                _agent_turn(
                    building,
                    text,
                    keys[q["qid"]]["turns"][i],
                    rows[i] if i < len(rows) else None,
                )
                for i, text in enumerate(q["turns"])
            ]
            record = {"qid": q["qid"], "klass": q["klass"], "system": "agent", "run": args.run}
            if args.provider:
                record["provider"] = args.provider
            fh.write(json.dumps({**record, "turns": turns}, ensure_ascii=False) + "\n")
    return code


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command line entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--half", choices=("dev", "sealed"), required=True)
    ap.add_argument("--part", choices=("a", "b"), default="a")
    ap.add_argument("--system", choices=("pipeline", "loop", "agent"), default="pipeline")
    ap.add_argument("--run", type=int, default=1)
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--email", default="occupant01@example.com")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--redis-container", default="redis-memory-store")
    ap.add_argument("--only", default="", help="comma-separated classes or qids")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--shards", type=int, default=2, choices=(1, 2), help="agent only")
    ap.add_argument(
        "--provider",
        default="",
        choices=("", "local", "hosted", "cloud", "openai"),
        help="agent only: the model provider to use in place of the server's own",
    )
    ap.add_argument(
        "--cool",
        type=int,
        default=0,
        help="pipeline only: wait before each turn until the graphics chip is at this °C or below",
    )
    ap.add_argument("--resume", action="store_true", help="keep answers already written")
    ap.add_argument("--stream", action="store_true", help="ask as the chat window does")
    ap.add_argument("--tag", default="", help="suffix for the answers file, e.g. a flag setting")
    args = ap.parse_args(argv)

    building = Building.active()
    folder = half_folder(building.building_id, args.half, args.part)
    if not (folder / "questions.jsonl").is_file():
        print(f"no questions at {folder}; run generate first", file=sys.stderr)
        return 2
    tag = f"_{args.tag}" if args.tag else ""
    out = folder / f"answers_{args.system}{tag}_run{args.run}.jsonl"
    runner = {"pipeline": run_pipeline, "loop": run_loop, "agent": run_agent}[args.system]
    code = runner(args, building, folder, out)
    building.stores.close()
    print(f"written: {out}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
