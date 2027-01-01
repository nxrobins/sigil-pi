"""Does a longer session history, or switching sessions, slow one Inkling call?

argv: <port> <run dir>. Replays the final transcripts the fair-hour-50 run stored
(state/sessions/*.kv) one call at a time, so nothing queues at the provider:
  short     the setup exchange + one turn (the size of a session's first turn)
  same      one long transcript asked three times in a row (prefix cache can hit)
  switch    two long transcripts alternated (every call is a different prefix)
Request shape as agent.py:_request builds it with the run's settings.
"""
import glob
import http.client
import json
import sys
import time

PORT, RUN = int(sys.argv[1]), sys.argv[2]
LIST_DIR = {
    "name": "list_dir",
    "description": "List the entries of a directory in the sandbox (sorted, newline-joined).",
    "input_schema": {"type": "object", "properties": {"path": {
        "type": "string", "description": "directory path relative to the sandbox"}},
        "required": ["path"]},
}
PLAIN = "Do not use a tool. Reply with exactly SINGLE_OK."
TOOL = "Use list_dir exactly once with path '.', then reply with exactly TOOL_OK."

transcripts = [json.load(open(f)) for f in sorted(glob.glob(f"{RUN}/state/sessions/*.kv"))]


def has_tool(t):
    return any(isinstance(m["content"], list) and any(b.get("type") == "tool_use" for b in m["content"])
               for m in t)


single = max((t for t in transcripts if not has_tool(t)), key=lambda t: len(json.dumps(t)))
tool = max((t for t in transcripts if has_tool(t)), key=lambda t: len(json.dumps(t)))


def ask(history, prompt):
    body = {"model": "inkling-2-mini", "max_tokens": 16000, "thinking": {"type": "adaptive"},
            "messages": history + [{"role": "user", "content": prompt}], "tools": [LIST_DIR]}
    raw = json.dumps(body).encode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=300)
    started = time.monotonic()
    try:
        conn.request("POST", "/v1/messages", body=raw, headers={
            "Content-Type": "application/json", "anthropic-version": "2023-06-01"})
        response = conn.getresponse()
        reply = response.read()
    finally:
        conn.close()
    elapsed = time.monotonic() - started
    usage = (json.loads(reply).get("usage") or {}) if response.status == 200 else {}
    return elapsed, usage.get("input_tokens"), usage.get("output_tokens"), response.status, len(raw)


def show(label, result):
    s, tin, tout, status, size = result
    print(f"{label:<16} {s:6.2f}s  HTTP {status}  bytes={size:<6} in_tok={tin}  out_tok={tout}", flush=True)


show("warm-up", ask(single[:2], PLAIN))
for i in range(3):
    show(f"short #{i + 1}", ask(single[:2], PLAIN))
for i in range(3):
    show(f"same single #{i + 1}", ask(single, PLAIN))
for i in range(3):
    show(f"same tool #{i + 1}", ask(tool, TOOL))
for i in range(3):
    show(f"switch single #{i + 1}", ask(single, PLAIN))
    show(f"switch tool #{i + 1}", ask(tool, TOOL))
