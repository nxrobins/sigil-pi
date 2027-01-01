"""Exercise the capacity scripts without a model, Docker or a process signal to Ollama."""

import json
import os
import subprocess
import sys
import time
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
    assert "failed criteria:" in bench_script("compare.py", out)
    for samples in ([], [{"runtime_generation": 1}], [{"runtime_generation": None}] * 2):
        report["resource_samples"] = samples
        (out / "load-test.json").write_text(json.dumps(report))
        comparison = bench_script("compare.py", out)
        assert "failed criteria:" in comparison
        assert next(line for line in comparison.splitlines() if "generation rise" in line).endswith("-")


def bench_script(script, *args):
    run = subprocess.run([sys.executable, ROOT / f"bench/{script}", *map(str, args)],
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    return run.stdout


def hour_run(tmp_path, per_tenant, tenants, principals):
    run = tmp_path / "run"
    run.mkdir()
    clients = [{"client": i, "profile": ("single_step", "tool_using")[i % 2], "successes": 1}
               for i in range(len(tenants) * per_tenant)]
    (run / "load-test.json").write_text(json.dumps({
        "clients": {"records": clients, "request_floor": 1},
        "topology": {"max_concurrent_per_tenant": per_tenant,
                     "tenant_credentials": len(tenants)},
        "profiles": {"single_step": {"successes": 1}, "tool_using": {"successes": 1}}}))
    (run / "client-auth.json").write_text(json.dumps({"ops_token": "x", "tenants": [
        {"tenant": tenant, "chat_token": "x"} for tenant in tenants]}))
    events = [{"event": "http_request", "route": "/v1/metrics", "status": 200}]
    events += [{"event": "http_request", "route": "/v1/chat", "status": 200,
                "principal": principal, "duration_ms": 1000} for principal in principals]
    (run / "service.log").write_text("".join(json.dumps(e) + "\n" for e in events))
    return run


def first_window(stdout):
    return next(line for line in stdout.splitlines() if line.lstrip().startswith("0-10"))


def test_hour_bins_does_not_give_a_shared_tenant_one_clients_profile(tmp_path):
    # The harness gives client i the tenant at i // max_concurrent_per_tenant and
    # alternates profiles, so load-01 serves clients 2 and 3, one of each profile.
    run = hour_run(tmp_path, 2, ["load-00", "load-01"], ["load-00"] * 3 + ["load-01"] * 57)
    row = first_window(bench_script("hour_bins.py", run))
    assert " 0/0/60 " in row
    # Mixed turns cost the run's mix of the two late service times (one success each).
    assert f"{60 * (2.85 + 3.76) / 2 / 600:17.0%}" in row


def test_hour_bins_attributes_a_tenant_whose_clients_share_a_profile(tmp_path):
    run = hour_run(tmp_path, 1, ["load-00", "load-01"], ["load-00"] * 2 + ["load-01"])
    assert " 2/1/0 " in first_window(bench_script("hour_bins.py", run))


def gin_line(end, duration, status=200):
    stamp = time.strftime("%Y/%m/%d - %H:%M:%S", time.localtime(end))
    return f'[GIN] {stamp} | {status} | {duration:>8} |       127.0.0.1 | POST     "/v1/messages"\n'


def busy_run(tmp_path, counts):
    # GIN prints the end second; the parser takes its middle, so these calls end at
    # T + 10.5 and T + 660.5, and their stays are [T + 0.5, T + 10.5] and [T + 540.5, T + 660.5].
    start = 1_800_000_000
    log = tmp_path / "ollama.log"
    log.write_text(gin_line(start + 10, "10s") + gin_line(start + 660, "2m0s"))
    run = tmp_path / "run"
    run.mkdir()
    (run / "adapter.json").write_text(json.dumps({"harness_elapsed_s": 700, "counts": counts}))
    (run / "load-test.json").write_text("{}")
    os.utime(run / "load-test.json", (start + 700, start + 700))
    return bench_script("ollama_busy.py", log, run)


def test_ollama_busy_counts_the_part_of_a_stay_before_a_window_boundary(tmp_path):
    out = busy_run(tmp_path, {"generate_requests": 2})
    # Window 0 holds 10 s of the first call and the 60 s of the second before minute 10.
    assert " 12% " in first_window(out)
    assert next(line for line in out.splitlines() if line.lstrip().startswith("10-20"))


def test_ollama_busy_counts_token_count_requests_sent_to_the_same_path(tmp_path):
    out = busy_run(tmp_path, {"generate_requests": 1, "count_requests": 1})
    assert "2 /v1/messages in the span, the adapter sent 2 (1 generate, 1 count)" in out


def test_ollama_busy_reports_missing_log_coverage_and_continues(tmp_path):
    busy_run(tmp_path, {"generate_requests": 2})
    missing = tmp_path / "missing"
    missing.mkdir()
    (missing / "adapter.json").write_text(json.dumps({"harness_elapsed_s": 1, "counts": {}}))
    (missing / "load-test.json").write_text("{}")
    os.utime(missing / "load-test.json", (1_700_000_000, 1_700_000_000))
    out = bench_script("ollama_busy.py", tmp_path / "ollama.log", missing, tmp_path / "run")
    assert "missing: 0 /v1/messages" in out and "busy time unavailable" in out
    assert " 12% " in first_window(out)


def test_turn_bench_gives_each_paired_turn_only_its_own_dispatch_and_model_calls():
    from bench import turn_bench

    def turn(profile, request_id, t0, dt):
        return {"phase": "pair", "profile": profile, "session": f"pair-{profile}",
                "request_id": request_id, "t0": t0, "dt": dt, "status": 200}

    # The tool client sends 0.5 ms after the plain one and is dispatched first.
    turns = [turn("plain", "tb-plain", 0.0, 4.0), turn("tool", "tb-tool", 0.0005, 9.0)]
    records = [
        {"tid": 2, "what": "dispatch", "detail": "POST /v1/chat", "request_id": "tb-tool",
         "t0": 0.001, "dt": 8.9},
        {"tid": 1, "what": "dispatch", "detail": "POST /v1/chat", "request_id": "tb-plain",
         "t0": 0.002, "dt": 3.9},
        {"tid": 1, "what": "agent.turn", "t0": 0.01, "dt": 3.8},
        {"tid": 2, "what": "agent.turn", "t0": 0.01, "dt": 8.8},
    ]
    upstream = [
        {"kind": "generate", "session": "pair-plain", "t0": 0.5, "dt": 1.0, "status": 200},
        {"kind": "generate", "session": "pair-tool", "t0": 1.0, "dt": 2.0, "status": 200},
        {"kind": "generate", "session": "pair-plain", "t0": 2.0, "dt": 1.0, "status": 200},
        {"kind": "generate", "session": "pair-tool", "t0": 3.5, "dt": 3.0, "status": 200},
    ]
    rows = turn_bench.attribute(turns, records, upstream)
    plain, = rows[("pair", "plain", "ok")]
    tool, = rows[("pair", "tool", "ok")]
    assert (plain["dispatch"], plain["agent.turn"]) == (3.9, 3.8)
    assert (plain["model calls"], plain["model http"]) == (2, 2.0)
    assert (tool["dispatch"], tool["agent.turn"]) == (8.9, 8.8)
    assert (tool["model calls"], tool["model http"]) == (2, 5.0)
