"""Decode-speed probe: N short calls straight to Ollama, one at a time.

argv: <count> <label>. Each call asks for 80 integers (400-700 output tokens), so the
runner's decode rate dominates. The rate itself is read from Ollama's log afterwards
(ollama_calls.py); this prints wall time and output tokens as a live check.
"""
import http.client
import json
import sys
import time

COUNT, LABEL = int(sys.argv[1]), sys.argv[2]
for i in range(COUNT):
    body = json.dumps({"model": "inkling-2-mini", "max_tokens": 16000, "thinking": {"type": "adaptive"},
                       "messages": [{"role": "user", "content":
                                     f"Write the integers from {i} to {i + 79}, separated by single spaces, and nothing else."}]}).encode()
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=120)
    started = time.monotonic()
    conn.request("POST", "/v1/messages", body=body,
                 headers={"Content-Type": "application/json", "anthropic-version": "2023-06-01"})
    reply = json.loads(conn.getresponse().read())
    conn.close()
    seconds = time.monotonic() - started
    tokens = (reply.get("usage") or {}).get("output_tokens")
    print(f"{LABEL} call {i}: {seconds:5.2f} s, {tokens} output tokens", flush=True)
