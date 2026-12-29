"""Time whole v0.5.0 product turns in the run's image, and where each one goes.

Runs: an adapter like qualification/load-v0.5.0/inkling.py (count = same body
with max_tokens=1) but to the current Ollama on host port 11434, timing every
upstream call; the release service under serve_instrumented.py with its shipped
settings plus PI_MODEL; then the load harness's own messages, first one client
at a time, then a plain and a tool client together as in the preflight.
argv: <release root> <output dir> [turns per session]

In the pair phase two turns overlap in time, so a turn is tied to its parts by
identity, not by time alone: its X-Request-ID names its dispatch span, and its
session's seed marker, which every later model request in that session repeats,
names its upstream calls.
"""
import hashlib
import http.client
import json
import os
import secrets
import socket
import statistics
import subprocess
import sys
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UPSTREAM = ("host.docker.internal", 11434)
BENCH = Path(__file__).resolve().parent
PLAIN = "Do not use a tool. Reply with exactly SINGLE_OK."
TOOL = "Use list_dir exactly once with path '.', then reply with exactly TOOL_OK."
SEED = ("Remember this readiness marker for later: {}. "
        "Reply with READY and do not use a tool.")
COLUMNS = ["client", "dispatch", "agent.turn", "forge(all)", "compiler", "model http", "audit",
           "quota", "session io", "footprint", "forges", "model calls"]
upstream_log = []
markers = {}  # seed marker -> session


class Adapter(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        count = self.path == "/v1/messages/count_tokens"
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        text = raw.decode("utf-8", "replace")
        session = next((s for marker, s in list(markers.items()) if marker in text), None)
        request = json.loads(raw)
        if count:
            request["max_tokens"] = 1
        started = time.monotonic()
        conn = http.client.HTTPConnection(*UPSTREAM, timeout=125)
        conn.request("POST", "/v1/messages", body=json.dumps(request).encode(),
                     headers={"Content-Type": "application/json",
                              "anthropic-version": "2023-06-01"})
        response = conn.getresponse()
        body = response.read()
        conn.close()
        upstream_log.append({"kind": "count" if count else "generate", "session": session,
                             "t0": started, "dt": time.monotonic() - started,
                             "status": response.status})
        if count and response.status == 200:
            body = json.dumps({"input_tokens": json.loads(body)["usage"]["input_tokens"]}).encode()
        self.send_response(response.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def attribute(turns, records, upstream):
    """Each turn's time split into parts, keyed by (phase, profile, outcome)."""
    dispatches = {r["request_id"]: r for r in records
                  if r["what"] == "dispatch" and r.get("request_id")}
    rows = defaultdict(list)
    for turn in turns:
        if turn["status"] != 200:
            rows[(turn["phase"], turn["profile"], "FAILED")].append({"client": turn["dt"]})
            continue
        d = dispatches[turn["request_id"]]
        inside = [r for r in records if r["tid"] == d["tid"] and d["t0"] <= r["t0"] <= d["t0"] + d["dt"]]
        ups = [u for u in upstream if u["session"] == turn["session"]
               and d["t0"] <= u["t0"] <= d["t0"] + d["dt"]]
        part = defaultdict(float)
        for r in inside:
            part[r["what"]] += r["dt"]
        rows[(turn["phase"], turn["profile"], "ok")].append({
            "client": turn["dt"], "dispatch": d["dt"], "agent.turn": part["agent.turn"],
            "forge(all)": part["forge"], "compiler": part["compiler.forge"],
            "model http": sum(u["dt"] for u in ups), "audit": part["audit.append"],
            "quota": sum(v for k, v in part.items() if k.startswith("quota.")),
            "session io": part["session.load"] + part["session.save"], "footprint": part["footprint"],
            "forges": sum(1 for r in inside if r["what"] == "forge"), "model calls": len(ups)})
    return rows


def summarize(rows, untagged):
    lines = ["phase profile  n  " + "  ".join(f"{c:>11}" for c in COLUMNS)]
    for (phase, profile, outcome), group in sorted(rows.items()):
        if outcome != "ok":
            lines.append(f"{phase:<5} {profile:<6} {len(group)} FAILED")
            continue
        med = {c: statistics.median(g[c] for g in group) for c in COLUMNS}
        lines.append(f"{phase:<5} {profile:<6} {len(group):>2}  " + "  ".join(
            f"{med[c]:>11.3f}" if c not in ("forges", "model calls") else f"{med[c]:>11.0f}"
            for c in COLUMNS))
    if untagged:
        lines.append(f"{untagged} upstream calls carried no session marker and are not counted")
    return "\n".join(lines)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def main():
    root, out = Path(sys.argv[1]), Path(sys.argv[2])
    turns_per_session = int(sys.argv[3]) if len(sys.argv) > 3 else 5
    os.umask(0o077)
    out.mkdir(parents=True)
    adapter = ThreadingHTTPServer(("127.0.0.1", 0), Adapter)
    threading.Thread(target=adapter.serve_forever, daemon=True).start()
    now = int(time.time())
    tokens = {name: secrets.token_urlsafe(32) for name in ("ops", "t0", "t1")}
    policies = [{"sha256": hashlib.sha256(tok.encode()).hexdigest(), "tenant": name,
                 "principal": name, "scopes": ["ops:read"] if name == "ops" else ["chat"],
                 "tools": [] if name == "ops" else ["list_dir"],
                 "not_before_unix": now - 60, "expires_unix": now + 3600}
                for name, tok in tokens.items()]
    private(out / "auth.json", json.dumps({"tokens": policies}))
    (out / "state").mkdir()
    port = free_port()
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "LANG", "LC_ALL", "TMPDIR"}}
    env.update({"ANTHROPIC_API_KEY": "bench-placeholder",
                "PI_ENDPOINT": f"http://127.0.0.1:{adapter.server_port}/v1/messages",
                "PI_AUDIT_KEY": secrets.token_hex(32), "PI_AUTH_FILE": str(out / "auth.json"),
                "PI_STATE": str(out / "state"), "PI_HOST": "127.0.0.1", "PI_PORT": str(port),
                "PI_MODEL": "inkling-2-mini", "SIGIL_ROOT": str(root / "runtime")})
    spans = out / "spans.jsonl"
    service = subprocess.Popen([sys.executable, str(BENCH / "serve_instrumented.py"), str(root),
                                str(spans)], cwd=root, env=env,
                               stdout=open(out / "service.log", "w"),
                               stderr=subprocess.STDOUT, start_new_session=True)

    def call(method, path, token, payload=None):
        request_id = "tb-" + secrets.token_hex(16)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=150)
        started = time.monotonic()
        conn.request(method, path,
                     body=None if payload is None else json.dumps(payload).encode(),
                     headers={"Authorization": f"Bearer {token}",
                              "Content-Type": "application/json", "X-Request-ID": request_id})
        response = conn.getresponse()
        response.read()
        conn.close()
        return (response.status, request_id, started, time.monotonic() - started,
                dict(response.getheaders()))

    for _ in range(120):
        try:
            if call("GET", "/v1/health", tokens["ops"])[0] == 200:
                break
        except OSError:
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("service did not become healthy; see service.log")

    turns = []

    def client(tenant, session, message, count, phase):
        marker = secrets.token_hex(16)
        markers[marker] = session
        status, request_id, t0, dt, _ = call("POST", "/v1/chat", tokens[tenant],
                                             {"session": session, "message": SEED.format(marker)})
        turns.append({"phase": phase, "profile": "seed", "session": session,
                      "request_id": request_id, "t0": t0, "dt": dt, "status": status})
        for _ in range(count):
            status, request_id, t0, dt, headers = call("POST", "/v1/chat", tokens[tenant],
                                                       {"session": session, "message": message})
            turns.append({"phase": phase, "profile": "tool" if message == TOOL else "plain",
                          "session": session, "request_id": request_id, "t0": t0, "dt": dt,
                          "status": status, "tools": headers.get("X-Sigil-Tool-Calls"),
                          "queue": headers.get("Server-Timing")})

    client("t0", "solo-plain", PLAIN, turns_per_session, "solo")
    client("t1", "solo-tool", TOOL, turns_per_session, "solo")
    pair = [threading.Thread(target=client, args=("t0", "pair-plain", PLAIN, turns_per_session, "pair")),
            threading.Thread(target=client, args=("t1", "pair-tool", TOOL, turns_per_session, "pair"))]
    for t in pair:
        t.start()
    for t in pair:
        t.join()
    service.terminate()
    service.wait(timeout=60)

    records = [json.loads(line) for line in spans.read_text().splitlines()]
    rows = attribute(turns, records, upstream_log)
    report = summarize(rows, sum(u["session"] is None for u in upstream_log))
    print(report)
    (out / "summary.txt").write_text(report + "\n")
    (out / "turns.json").write_text(json.dumps({"turns": turns, "upstream": upstream_log}, indent=1))


if __name__ == "__main__":
    main()
