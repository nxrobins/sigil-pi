"""Split each Inkling call into prefix-cache result, prefill and decode, from Ollama's log.

argv: <ollama.log> <run dir> [<run dir> ...]. The MLX runner logs, per request:
  prefix_cache.go  "cache hit" / "cache miss" total= matched= cached= left=   (start)
  pipeline.go      "Prompt processing progress"                           (prefill)
  speculate_stats  "speculative decode stats" iterations=                 (decode end)
  server.go        ServeHTTP /v1/completions took=                        (request end)
Prefill = last progress line - cache line; decode = speculate line - end of prefill.
The run's span is [end of load-test.json - harness_elapsed_s, that end].
"""
import datetime
import json
import os
import re
import statistics
import sys

WINDOW_S = 600
TS = re.compile(r"^time=(\S+)")
KV = re.compile(r"(\w+)=(\S+)")


def stamp(line):
    return datetime.datetime.fromisoformat(TS.match(line).group(1)).timestamp()


calls, current = [], None
for line in open(sys.argv[1], errors="replace"):
    if not line.startswith("time="):
        continue
    if "prefix_cache.go" in line:
        fields = dict(KV.findall(line.split("msg=", 1)[1]))
        current = {"start": stamp(line), "hit": '"cache hit"' in line, "total": int(fields["total"]),
                   "left": int(fields["left"]), "prefill_end": stamp(line)}
    elif current and "Prompt processing progress" in line:
        current["prefill_end"] = stamp(line)
    elif current and "speculate_stats.go" in line:
        current["decode_end"] = stamp(line)
        current["iterations"] = int(re.search(r"iterations=(\d+)", line).group(1))
        current["accepted"] = int(re.search(r"accepted=(\d+)", line).group(1))
        calls.append(current)
        current = None


def p(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


for run in sys.argv[2:]:
    adapter = json.load(open(f"{run}/adapter.json"))
    stop = os.path.getmtime(f"{run}/load-test.json")
    start = stop - adapter["harness_elapsed_s"]
    mine = [c for c in calls if start <= c["start"] <= stop]
    print(f"{os.path.basename(run)}: {len(mine)} runner calls, "
          f"{sum(c['hit'] for c in mine)} prefix-cache hits")
    print("minutes  calls  hits  prompt tok p50  uncached tok p50  prefill s mean  decode s mean  "
          "tokens out (iter+acc) p50  call s mean")
    first = mine[0]["start"]
    windows = {}
    for c in mine:
        windows.setdefault(int((c["start"] - first) // WINDOW_S), []).append(c)
    for index in sorted(windows)[:6]:
        w = windows[index]
        prefill = [c["prefill_end"] - c["start"] for c in w]
        decode = [c["decode_end"] - c["prefill_end"] for c in w]
        out = [c["iterations"] + c["accepted"] for c in w]
        print(f"{index * 10:>2}-{index * 10 + 10:<3}   {len(w):5}  {sum(c['hit'] for c in w):4}  "
              f"{statistics.median(c['total'] for c in w):14.0f}  {statistics.median(c['left'] for c in w):16.0f}  "
              f"{statistics.mean(prefill):14.2f}  {statistics.mean(decode):13.2f}  {statistics.median(out):25.0f}  "
              f"{statistics.mean(a + b for a, b in zip(prefill, decode)):11.2f}")
    print()
