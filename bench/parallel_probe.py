"""Does an Ollama port serve Inkling requests concurrently? argv: <port> [n]
Sends n load-test-shaped generations one at a time, then n at once, and
reports wall time and per-call latency for each."""
import http.client
import json
import statistics
import sys
import threading
import time

PORT, N = int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 8
BODY = json.dumps({"model": "inkling-2-mini", "max_tokens": 16000, "thinking": {"type": "adaptive"},
                   "messages": [{"role": "user", "content": "Do not use a tool. Reply with exactly SINGLE_OK."}],
                   "tools": [{"name": "list_dir", "description": "List the entries of a directory.",
                              "input_schema": {"type": "object", "properties": {"path": {"type": "string"}},
                                               "required": ["path"]}}]}).encode()


def one(results):
    started = time.monotonic()
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=300)
    conn.request("POST", "/v1/messages", body=BODY,
                 headers={"Content-Type": "application/json", "anthropic-version": "2023-06-01"})
    response = conn.getresponse()
    usage = json.loads(response.read()).get("usage", {})
    conn.close()
    results.append((time.monotonic() - started, usage.get("output_tokens")))


one([])  # load the model
for mode in ("serial", "concurrent"):
    results, started = [], time.monotonic()
    if mode == "serial":
        for _ in range(N):
            one(results)
    else:
        threads = [threading.Thread(target=one, args=(results,)) for _ in range(N)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    wall = time.monotonic() - started
    lat = [r[0] for r in results]
    print(f"{mode:<10} {N} calls in {wall:6.2f}s  -> {N / wall:5.2f} calls/s;  per-call p50 "
          f"{statistics.median(lat):5.2f}s max {max(lat):5.2f}s;  output tokens p50 "
          f"{statistics.median(r[1] or 0 for r in results)}")
