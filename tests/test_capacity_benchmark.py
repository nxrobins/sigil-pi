"""Exercise the capacity scripts without a model, Docker or a process signal to Ollama."""

import json
import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from bench import ollama_reload as reload


ROOT = Path(__file__).resolve().parents[1]
DIGEST = "a" * 64
INKLING = {"name": reload.MODEL, "digest": DIGEST}
OTHER = {"name": "inkling-2-mini-other:latest", "digest": DIGEST}
ACK = {"done": True, "done_reason": "unload", "model": reload.MODEL}
UPSTREAM = ("stand-in.invalid", 11434)


def scripted(monkeypatch, *responses):
    api = Mock(side_effect=responses)
    monkeypatch.setattr(reload, "request", api)
    harness = Mock()
    harness.wait.side_effect = subprocess.TimeoutExpired("load", 1)
    harness.poll.return_value = None
    return harness, api


def test_restart_requires_an_initially_idle_server_even_for_the_same_model(monkeypatch):
    _, api = scripted(monkeypatch, {"models": [INKLING]}, {"models": [INKLING]})
    with pytest.raises(RuntimeError, match="dedicated"):
        reload.check_idle(UPSTREAM, DIGEST)
    assert [c.args[1] for c in api.call_args_list] == ["/api/tags", "/api/ps"]


@pytest.mark.parametrize("running", [
    [], [OTHER], [INKLING, OTHER], [dict(INKLING, digest="b" * 64)], None,
])
def test_ambiguous_or_changed_model_never_gets_an_unload(monkeypatch, running):
    harness, api = scripted(monkeypatch, {"models": [INKLING]}, {"models": running})
    result = reload.reload_during_run(harness, 1, UPSTREAM, DIGEST, nullcontext)
    assert not result["verified"] and result["error"]
    assert all(len(call.args) == 2 for call in api.call_args_list)


def test_early_harness_exit_cancels_the_reload(monkeypatch):
    harness, api = scripted(monkeypatch)
    harness.wait.side_effect = None
    assert not reload.reload_during_run(harness, 1, UPSTREAM, DIGEST, nullcontext)["verified"]
    api.assert_not_called()


def test_reload_observes_absence_then_same_digest_and_sends_only_one_unload(monkeypatch):
    present = {"models": [INKLING]}
    harness, api = scripted(monkeypatch, present, present, ACK, {"models": []}, present)
    result = reload.reload_during_run(harness, 1, UPSTREAM, DIGEST, nullcontext)
    assert result["verified"]
    assert [c.args[1] for c in api.call_args_list] == [
        "/api/tags", "/api/ps", "/api/generate", "/api/ps", "/api/ps"]
    assert api.call_args_list[2].args[2] == {
        "model": "inkling-2-mini:latest", "keep_alive": 0, "stream": False}


@pytest.mark.parametrize("responses", [
    [OSError("unreachable")],
    [{"done": True, "model": reload.MODEL}],
    [ACK, {"models": [INKLING]}],
    [ACK, {"models": []}, {"models": [OTHER]}],
])
def test_incomplete_reload_is_a_failure_without_forcing_a_restart(monkeypatch, responses):
    present = {"models": [INKLING]}
    harness, api = scripted(monkeypatch, present, present, *responses)
    harness.poll.side_effect = [None, 1]  # bound the wait if Inkling never unloads
    result = reload.reload_during_run(harness, 1, UPSTREAM, DIGEST, nullcontext)
    assert not result["verified"] and result["error"]
    assert sum(c.args[1] == "/api/generate" for c in api.call_args_list) == 1


@pytest.mark.parametrize("clients", ["1", "0"])
def test_driver_distinguishes_smoke_report_from_harness_error(tmp_path, clients):
    # Only the release is a stand-in. The benchmark driver and load_test.py run
    # as separate processes with real HTTP, credentials, metrics and reports.
    app = tmp_path / "app"
    app.mkdir()
    (app / "agent.py").write_text("class PiAgent: _forge = None\n")
    (app / "product_main.py").write_text("""
import json, os, time
from http.server import BaseHTTPRequestHandler, HTTPServer

class Stub(BaseHTTPRequestHandler):
    turns = 0

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"metrics":{"runtime_generation":1,"resources":{}}}')

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        type(self).turns += 1
        code = {2: "capacity_exhausted", 3: "turn_token_budget_exhausted"}.get(self.turns)
        self.send_response(429 if code else 200)
        if code:
            self.send_header("Retry-After", "0")
        else:
            self.send_header("Server-Timing", "queue;dur=0")
            self.send_header("X-Sigil-Tool-Calls", "0")
            self.send_header("X-Sigil-Retries", "0")
        self.end_headers()
        time.sleep(0.01)
        body = {"error": {"code": code}} if code else {"reply": "READY"}
        self.wfile.write(json.dumps(body).encode())

HTTPServer(("127.0.0.1", int(os.environ["PI_PORT"])), Stub).serve_forever()
""")
    out = tmp_path / "out"
    env = dict(os.environ, RELOAD_AT="0", SERVER_SCRIPT="serve_variant.py",
               HARNESS="stale-copy.py", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    run = subprocess.run([sys.executable, ROOT / "bench/load_ab.py", tmp_path, ROOT, out,
                          "baseline", "1", clients], env=env, capture_output=True,
                         text=True, timeout=30)
    summary = json.loads((out / "adapter.json").read_text())
    assert summary["harness_exit"] == 1 and summary["reload"] is None
    if clients == "0":
        # An invalid invocation also exits 1, but writes no measurement.
        assert run.returncode != 0 and "did not produce a smoke report" in run.stderr
        assert not (out / "load-test.json").exists()
        return
    assert run.returncode == 0, run.stderr
    report = json.loads((out / "load-test.json").read_text())
    assert not report["qualification_eligible"]
    profile = report["profiles"]["single_step"]
    assert profile["refusals"] == {"capacity_exhausted": 1}
    assert profile["failure_classes"] == {"turn_token_budget_exhausted": 1}
    assert profile["statuses"]["429"] == 1
    subprocess.run([sys.executable, ROOT / "bench/compare.py", out], check=True)
