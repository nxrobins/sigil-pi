"""Back-to-back provider service time for the fair-hour-50 run's late turns.

argv: <port> <run dir> <sessions per profile>. Each final transcript the run
stored is asked its profile's next turn, alternating sessions as the run did, one
call at a time with no gap (so the sum of call times is provider busy time):
  single   transcript + "SINGLE_OK" prompt                  (1 call)
  tool     transcript + list_dir prompt, then the same with
           the tool_use answered by the run's last tool result (2 calls)
"""
import glob
import http.client
import json
import statistics
import sys
import time

PORT, RUN, PER = int(sys.argv[1]), sys.argv[2], int(sys.argv[3])
LIST_DIR = {"name": "list_dir",
            "description": "List the entries of a directory in the sandbox (sorted, newline-joined).",
            "input_schema": {"type": "object", "properties": {"path": {
                "type": "string", "description": "directory path relative to the sandbox"}},
                "required": ["path"]}}
PLAIN = "Do not use a tool. Reply with exactly SINGLE_OK."
TOOL = "Use list_dir exactly once with path '.', then reply with exactly TOOL_OK."


def call(messages):
    body = json.dumps({"model": "inkling-2-mini", "max_tokens": 16000, "thinking": {"type": "adaptive"},
                       "messages": messages, "tools": [LIST_DIR]}).encode()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=300)
    t = time.monotonic()
    try:
        conn.request("POST", "/v1/messages", body=body, headers={
            "Content-Type": "application/json", "anthropic-version": "2023-06-01"})
        resp = conn.getresponse()
        reply = json.loads(resp.read()) if resp.status == 200 else {}
    finally:
        conn.close()
    return time.monotonic() - t, reply


def is_tool(t):
    return any(isinstance(m["content"], list) and any(b.get("type") == "tool_use" for b in m["content"]) for m in t)


ts = [json.load(open(f)) for f in sorted(glob.glob(f"{RUN}/state/sessions/*.kv"))]
singles = [t for t in ts if not is_tool(t)][:PER]
tools = [t for t in ts if is_tool(t)][:PER]
last_result = next(b["content"] for t in tools for m in reversed(t) if isinstance(m["content"], list)
                   for b in m["content"] if b.get("type") == "tool_result")
times = {"single": [], "tool #1": [], "tool #2": []}
outs = {k: [] for k in times}
call(singles[0][:2] + [{"role": "user", "content": PLAIN}])  # warm
for s, t in zip(singles, tools):
    dt, r = call(s + [{"role": "user", "content": PLAIN}])
    times["single"].append(dt); outs["single"].append((r.get("usage") or {}).get("output_tokens"))
    first = t + [{"role": "user", "content": TOOL}]
    dt, r = call(first)
    times["tool #1"].append(dt); outs["tool #1"].append((r.get("usage") or {}).get("output_tokens"))
    use = next((b for b in r.get("content") or [] if b.get("type") == "tool_use"), None)
    if use:
        dt, r = call(first + [{"role": "assistant", "content": r["content"]}, {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": use["id"], "content": last_result}]}])
        times["tool #2"].append(dt); outs["tool #2"].append((r.get("usage") or {}).get("output_tokens"))
    print(f"single {times['single'][-1]:6.2f}s  tool#1 {times['tool #1'][-1]:6.2f}s  "
          f"tool#2 {times['tool #2'][-1] if use else float('nan'):6.2f}s", flush=True)
for k, v in times.items():
    print(f"{k:<8} n={len(v):2}  mean {statistics.mean(v):5.2f}s  median {statistics.median(v):5.2f}s  "
          f"max {max(v):6.2f}s  output tokens median {statistics.median([o for o in outs[k] if o is not None])}")
