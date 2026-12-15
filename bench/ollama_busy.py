"""Provider busy time and per-call service time of a load run, from Ollama's log.

argv: <ollama.log> <run dir> [<run dir> ...]. Each GIN line gives a request's
end (1 s resolution) and its latency, so its stay is [end - latency, end]. With
parallel=1 the server is work-conserving and serial, so:
  busy      = union of the stays (the server works whenever a call is present)
  service   = end_i - max(arrival_i, end_{i-1}) (time it had the server alone)
  wait      = time a call sat in Ollama's own queue before its service began
The run's span is [end of load-test.json - harness_elapsed_s, that end]; the
first window includes the 50 session setups.
"""
import datetime
import json
import os
import re
import statistics
import sys

WINDOW_S = 600
GIN = re.compile(r'\[GIN\] (\d{4}/\d\d/\d\d - \d\d:\d\d:\d\d) \| (\d+) \|\s+([\d.]+)(ms|s|µs|m[\d.]*s?) \|.*"/v1/messages"')


def seconds(value, unit):
    return float(value) / {"s": 1, "ms": 1000, "µs": 1e6}[unit]


calls = []
for line in open(sys.argv[1], errors="replace"):
    match = GIN.search(line)
    if not match or match.group(4) not in ("s", "ms", "µs"):
        continue
    end = datetime.datetime.strptime(match.group(1), "%Y/%m/%d - %H:%M:%S").timestamp() + 0.5
    calls.append((end - seconds(match.group(3), match.group(4)), end, int(match.group(2))))
calls.sort(key=lambda c: c[1])

for run in sys.argv[2:]:
    adapter = json.load(open(f"{run}/adapter.json"))
    stop = os.path.getmtime(f"{run}/load-test.json")
    start = stop - adapter["harness_elapsed_s"]
    mine = [c for c in calls if start <= c[0] and c[1] <= stop + 1]
    print(f"{os.path.basename(run)}: {len(mine)} /v1/messages in the span, adapter saw "
          f"{adapter['counts']['generate_requests']}; non-200: {sum(c[2] != 200 for c in mine)}")
    first = mine[0][0]
    rows, previous_end = {}, first
    for arrival, end, _ in mine:
        service = end - max(arrival, previous_end)
        wait = max(0.0, previous_end - arrival)
        row = rows.setdefault(int((end - first) // WINDOW_S), {"service": [], "wait": [], "stays": []})
        row["service"].append(service)
        row["wait"].append(wait)
        row["stays"].append((arrival, end))
        previous_end = max(previous_end, end)
    print("minutes  calls  busy   service p50/p90/max s   wait p50/p90 s")
    for index in sorted(rows)[:6]:
        row = rows[index]
        lo, hi = first + index * WINDOW_S, first + (index + 1) * WINDOW_S
        busy, cursor = 0.0, lo
        for arrival, end in sorted(row["stays"]):
            a, e = max(arrival, cursor, lo), min(end, hi)
            if e > a:
                busy += e - a
                cursor = e
        service, wait = sorted(row["service"]), sorted(row["wait"])
        print(f"{index * 10:>2}-{index * 10 + 10:<3}   {len(service):5}  {busy / WINDOW_S:4.0%}   "
              f"{statistics.median(service):5.2f} / {service[int(0.9 * len(service))]:5.2f} / {service[-1]:5.1f}"
              f"       {statistics.median(wait):5.2f} / {wait[int(0.9 * len(wait))]:5.2f}")
    print()
