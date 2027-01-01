"""The benchmark asks a server that is there, and stops when it is not.

On 25 December 2026 a run was started while the server was still booting and wrote 146 blank
answers in under a minute, which the scorer would have reported as a result.
"""

import argparse
import http.server
import json
import threading

import pytest

from scripts.keyed_bench import ask

pytestmark = pytest.mark.unit


@pytest.fixture
def health():
    """A server whose health check answers what the test says."""

    class Handler(http.server.BaseHTTPRequestHandler):
        code = 200

        def do_GET(self):  # noqa: N802 - the name http.server calls
            self.send_response(self.code)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Handler, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_a_server_that_answers_is_ready_and_one_that_is_not_there_is_not(health):
    handler, url = health
    assert ask.server_ready(url, wait_s=0)
    handler.code = 503
    assert not ask.server_ready(url, wait_s=0)
    assert not ask.server_ready("http://127.0.0.1:9", wait_s=0)


def test_the_speed_of_the_machine_stands_beside_the_seconds(capsys):
    """Answers grew slower through a night in which the laptop ran at a fifth of its speed."""
    from scripts.keyed_bench import score

    assert ask.machine_ms() > 0
    row = {"klass": "K", "label": "W", "held": True, "seconds": 9.0}
    then = score.summarise([{**row, "machine_ms": n} for n in (30, 130, 140)])
    assert then["seconds"]["machine_ms"] == 130
    score.print_table(then, "now")
    score.print_table(score.summarise([row]), "a run of before")  # which has none
    said = capsys.readouterr().out
    assert said.count("the fixed loop took") == 1 and "took 130 ms" in said


def test_a_lost_server_stops_the_run_and_writes_no_blank_answer(tmp_path, monkeypatch):
    rows = [{"qid": f"D-{i}", "klass": "k", "turns": ["q"]} for i in range(3)]
    keys = [{"qid": r["qid"], "turns": [{"kind": "list"}]} for r in rows]
    for name, held in (("questions", rows), ("keys", keys)):
        (tmp_path / f"{name}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in held), encoding="utf-8"
        )
    replies = [{"status": "OK", "answer": "Four."}, {"status": "ERROR ConnectionError"}]
    monkeypatch.setattr(ask, "server_ready", lambda url: True)
    monkeypatch.setattr(ask, "pipeline_key", lambda: "k")
    monkeypatch.setattr(ask, "flush", lambda *a: None)
    monkeypatch.setattr(ask, "ask_pipeline", lambda *a: replies.pop(0))
    args = argparse.Namespace(
        base_url="http://x", only="", limit=0, resume=False, redis_container="r",
        email="", timeout=1, run=1, cool=0, stream=False,
    )  # fmt: skip
    out = tmp_path / "answers.jsonl"
    assert ask.run_pipeline(args, None, tmp_path, out) == 3
    kept = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert [r["qid"] for r in kept] == ["D-0"]


def test_a_streamed_answer_is_read_without_its_panel_and_sent_back_with_it(tmp_path, monkeypatch):
    """The chat window sends an earlier answer back as it came, panel and all (BUG-2059)."""
    panel = "<details><summary>Pipeline steps</summary>\n\n- Reading\n</details>\n\n"

    def _chunk(text, **more):
        choice = {"delta": {"content": text}, "finish_reason": None, **more.pop("choice", {})}
        return ("data: " + json.dumps({"choices": [choice], **more})).encode("utf-8")

    lines = [
        _chunk(panel),
        b"",
        _chunk("It is 21 "),
        _chunk("\u00b0C."),
        _chunk("", choice={"finish_reason": "stop"}, ontosage_intent="sensor_data"),
        b"data: [DONE]",
    ]
    raw, last = ask.read_stream(lines)
    assert raw == panel + "It is 21 \u00b0C." and last["ontosage_intent"] == "sensor_data"

    rows = [{"qid": "D-0", "klass": "k", "turns": ["How warm is it?", "And now?"]}]
    keys = [{"qid": "D-0", "turns": [{"kind": "list"}, {"kind": "list"}]}]
    for name, held in (("questions", rows), ("keys", keys)):
        (tmp_path / f"{name}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in held), encoding="utf-8"
        )
    sent = []

    def _asked(messages, *rest):
        sent.append([m["content"] for m in messages])
        return {"status": "OK", "answer": "It is 21 \u00b0C.", "sent_back": raw}

    monkeypatch.setattr(ask, "server_ready", lambda url: True)
    monkeypatch.setattr(ask, "pipeline_key", lambda: "k")
    monkeypatch.setattr(ask, "flush", lambda *a: None)
    monkeypatch.setattr(ask, "purge_chats", lambda *a: None)
    monkeypatch.setattr(ask, "ask_pipeline", _asked)
    args = argparse.Namespace(
        base_url="http://x", only="", limit=0, resume=False, redis_container="r",
        email="", timeout=1, run=1, cool=0, stream=True,
    )  # fmt: skip
    out = tmp_path / "answers.jsonl"
    assert ask.run_pipeline(args, None, tmp_path, out) == 0
    assert sent[1] == ["How warm is it?", raw, "And now?"]
    turn = json.loads(out.read_text(encoding="utf-8"))["turns"][0]
    assert turn["answer"] == "It is 21 \u00b0C." and turn["streamed"] and "sent_back" not in turn


def test_a_run_forgets_only_what_its_own_askers_left(monkeypatch):
    """An alert set in one run made the next one answer that it exists already (CAVEAT-2757)."""
    gone = []
    monkeypatch.setattr(ask, "flush", lambda box, patterns: gone.extend(patterns) or True)
    emails = ["occupant01@example.com", "a.person@university.edu", "*@example.com"]
    assert ask.forget_askers("redis", emails) == ["occupant01"]
    assert gone == ["user:alert:*:occupant01:*", "user:pref:occupant01:*"]
