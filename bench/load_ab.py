"""One load run of the v0.5.0 release with the load harness, set up like
qualification/load-v0.5.0/run.py:
25 tenants x 2 clients, list_dir allowed, shipped limits plus PI_MODEL, and a
loopback adapter (count = same body, max_tokens=1) to today's Ollama on the
Docker host's port 11434. The adapter also records upstream latency and the
most calls it had in flight at once.
argv: <release root> <repo root> <output dir> <variant> <duration s> <concurrency>
Environment:
  SERVER_SCRIPT  serve_variant.py (default; variant baseline or hostcall) or
                 serve_supremum.py (variant a comma list of levers)
  RELOAD_AT      optional seconds after harness startup to unload Inkling
  INKLING_DIGEST exact model digest from the host, required for reload
  UPSTREAM_PORT  Ollama's port on the Docker host (default 11434)
"""
import hashlib
import http.client
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import ollama_reload

ROOT, REPO, OUT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
VARIANT, DURATION, CONCURRENCY = sys.argv[4], int(sys.argv[5]), int(sys.argv[6])
DIGEST = "136dc95ac105f76ffb46a67b27a83ef8029a965140e303c6dd8a5d97f8dbb5eb"
UPSTREAM = ("host.docker.internal", int(os.environ.get("UPSTREAM_PORT", "11434")))
RELOAD_AT = int(os.environ.get("RELOAD_AT", "0"))
INKLING_DIGEST = os.environ.get("INKLING_DIGEST")
HARNESS = REPO / "scripts/load_test.py"
if not HARNESS.is_file():
    raise SystemExit(f"missing repository load harness: {HARNESS}")
if not 0 <= RELOAD_AT < DURATION:
    raise SystemExit("RELOAD_AT must be zero or inside the load interval")
if RELOAD_AT:
    ollama_reload.check_idle(UPSTREAM, INKLING_DIGEST)
os.umask(0o077)
OUT.mkdir(parents=True)
counts, latencies = Counter(), {"count": [], "generate": []}
state = {"now": 0, "peak": 0, "paused": False}
lock = threading.Condition()


@contextmanager
def drain():
    """Hold new forwards while existing calls finish and the unload is confirmed."""
    with lock:
        state["paused"] = True
        try:
            if not lock.wait_for(lambda: state["now"] == 0, timeout=15):
                raise RuntimeError("provider requests did not drain")
            if not counts["generate_upstream_200"]:
                raise RuntimeError("no successful benchmark generation before reload")
            yield
        finally:
            state["paused"] = False
            lock.notify_all()


class Adapter(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        kind = "count" if self.path == "/v1/messages/count_tokens" else "generate"
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if kind == "count":
            request["max_tokens"] = 1
        with lock:
            lock.wait_for(lambda: not state["paused"])
            counts[f"{kind}_requests"] += 1
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        started = time.monotonic()
        status = 502
        try:
            with closing(http.client.HTTPConnection(*UPSTREAM, timeout=125)) as conn:
                conn.request("POST", "/v1/messages", body=json.dumps(request).encode(),
                             headers={"Content-Type": "application/json",
                                      "anthropic-version": "2023-06-01"})
                response = conn.getresponse()
                status, body = response.status, response.read()
        except (OSError, http.client.HTTPException) as error:
            body = b'{"error":{"type":"api_error","message":"adapter failed"}}'
            with lock:
                counts[f"{kind}_error_{type(error).__name__}"] += 1
        finally:
            with lock:
                state["now"] -= 1
                counts[f"{kind}_upstream_{status}"] += 1
                latencies[kind].append(round(time.monotonic() - started, 3))
                if state["paused"] and not state["now"]:
                    lock.notify_all()
        if kind == "count" and status == 200:
            body = json.dumps({"input_tokens": json.loads(body)["usage"]["input_tokens"]}).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            with lock:
                counts[f"{kind}_client_disconnected"] += 1


def private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


class Server(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True


adapter = Server(("127.0.0.1", 0), Adapter)
threading.Thread(target=adapter.serve_forever, daemon=True).start()
now = int(time.time())
policies, tenants, ops_token = [], [], None
for index in range(26):
    ops = index == 25
    name = "benchmark-ops" if ops else f"load-{index:02d}"
    token = secrets.token_urlsafe(32)
    policies.append({"sha256": hashlib.sha256(token.encode()).hexdigest(), "tenant": name,
                     "principal": name, "scopes": ["ops:read"] if ops else ["chat"],
                     "tools": [] if ops else ["list_dir"],
                     "not_before_unix": now - 60, "expires_unix": now + 4 * 3600})
    if ops:
        ops_token = token
    else:
        tenants.append({"tenant": name, "chat_token": token})
private(OUT / "service-auth.json", json.dumps({"tokens": policies}))
private(OUT / "client-auth.json", json.dumps({"ops_token": ops_token, "tenants": tenants}))
(OUT / "state").mkdir()
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
env = {k: v for k, v in os.environ.items() if k in {"PATH", "LANG", "LC_ALL", "TMPDIR"}}
env.update({"ANTHROPIC_API_KEY": "bench-placeholder",
            "PI_ENDPOINT": f"http://127.0.0.1:{adapter.server_port}/v1/messages",
            "PI_AUDIT_KEY": secrets.token_hex(32), "PI_AUTH_FILE": str(OUT / "service-auth.json"),
            "PI_STATE": str(OUT / "state"), "PI_HOST": "127.0.0.1", "PI_PORT": str(port),
            "PI_MODEL": "inkling-2-mini", "SIGIL_ROOT": str(ROOT / "runtime")})
SERVER = os.environ.get("SERVER_SCRIPT", "serve_variant.py")
service = subprocess.Popen(
    [sys.executable, str(Path(__file__).with_name(SERVER)), str(ROOT), VARIANT],
    cwd=ROOT, env=env, stdout=open(OUT / "service.log", "w"), stderr=subprocess.STDOUT,
    start_new_session=True)
for _ in range(240):
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/v1/health", headers={"Authorization": f"Bearer {ops_token}"})
        if conn.getresponse().status == 200:
            break
    except OSError:
        pass
    time.sleep(0.5)
else:
    raise SystemExit("service did not become healthy; see service.log")
started = time.monotonic()
reload_result = None
harness = subprocess.Popen(
    [sys.executable, str(HARNESS),
     "--target", f"http://127.0.0.1:{port}",
     "--credentials", str(OUT / "client-auth.json"), "--artifact-digest", DIGEST,
     "--version", "0.5.0", "--concurrency", str(CONCURRENCY), "--duration", str(DURATION),
     "--output", str(OUT / "load-test.json"), "--smoke-test"],
    cwd=REPO, stdout=open(OUT / "harness.log", "w"), stderr=subprocess.STDOUT)
if RELOAD_AT:
    reload_result = ollama_reload.reload_during_run(
        harness, RELOAD_AT, UPSTREAM, INKLING_DIGEST, drain)
    print(f"Inkling reload: {reload_result}", flush=True)
harness.wait()
elapsed = time.monotonic() - started
service.send_signal(signal.SIGTERM)
try:
    service.wait(timeout=180)
except subprocess.TimeoutExpired:
    service.kill()
    service.wait()
adapter.shutdown()
adapter.server_close()


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, max(0, round(q * len(values)) - 1))] if values else None


(OUT / "adapter.json").write_text(json.dumps({
    "variant": VARIANT, "duration": DURATION, "concurrency": CONCURRENCY,
    "harness_exit": harness.returncode, "harness_elapsed_s": round(elapsed, 1),
    "reload": reload_result,
    "counts": dict(counts), "peak_in_flight": state["peak"],
    "latency": {k: {"n": len(v), "p50": pct(v, 0.5), "p95": pct(v, 0.95), "max": max(v, default=None)}
                for k, v in latencies.items()}}, indent=1))
print(f"{VARIANT}: harness exit {harness.returncode}, {elapsed:.0f}s")
# --smoke-test deliberately exits 1 even with a complete, passing measurement.
if harness.returncode != 1 or not (OUT / "load-test.json").is_file():
    raise SystemExit("benchmark harness did not produce a smoke report (see harness.log)")
report = json.loads((OUT / "load-test.json").read_text())
if report.get("qualification_eligible") is not False or not report.get("evaluation"):
    raise SystemExit("expected a completed smoke report")
if reload_result and not reload_result["verified"]:
    raise SystemExit(f"Inkling reload failed: {reload_result['error']}")
