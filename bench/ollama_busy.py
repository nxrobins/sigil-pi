"""Provider busy time and per-call service time of a load run, from Ollama's log.

argv: <ollama.log> <run dir> [<run dir> ...]. Each GIN line gives a request's
end (1 s resolution) and its latency, so its stay is [end - latency, end]. With
parallel=1 the server is work-conserving and serial, so:
  busy      = union of the stays (the server works whenever a call is present)
  service   = end_i - max(arrival_i, end_{i-1}) (time it had the server alone)
  wait      = time a call sat in Ollama's own queue before its service began
The run's span is [end of load-test.json - harness_elapsed_s, that end]; the
first window includes the 50 session setups. Windows start at the first arrival.
A call's service and wait belong to the window it ends in; busy is the union of
all stays clipped to each window, so a stay across a boundary counts in both.
The adapter forwards generations and token counts to the same /v1/messages,
so the line count is checked against both.
"""
import datetime
import json
import os
import re
import statistics
import sys

WINDOW_S = 600
GIN = re.compile(r'\[GIN\] (\d{4}/\d\d/\d\d - \d\d:\d\d:\d\d) \| (\d+) \|\s+([\d.hmnsµ]+) \|.*"/v1/messages"')
UNIT_S = {"h": 3600, "m": 60, "s": 1, "ms": 1e-3, "µs": 1e-6, "ns": 1e-9}


def seconds(text):
    """A Go duration as GIN prints it: 850µs, 12.5ms, 3.2s, 1m3.5s."""
    return sum(float(value) * UNIT_S[unit] for value, unit in re.findall(r"([\d.]+)(h|ms|m|s|µs|ns)", text))


calls = []
for line in open(sys.argv[1], errors="replace"):
    match = GIN.search(line)
    if not match:
        continue
    end = datetime.datetime.strptime(match.group(1), "%Y/%m/%d - %H:%M:%S").timestamp() + 0.5
    calls.append((end - seconds(match.group(3)), end, int(match.group(2))))
calls.sort(key=lambda c: c[1])

for run in sys.argv[2:]:
    adapter = json.load(open(f"{run}/adapter.json"))
    stop = os.path.getmtime(f"{run}/load-test.json")
    start = stop - adapter["harness_elapsed_s"]
    mine = [c for c in calls if start <= c[0] and c[1] <= stop + 1]
    generate = adapter["counts"].get("generate_requests", 0)
    count = adapter["counts"].get("count_requests", 0)
    print(f"{os.path.basename(run)}: {len(mine)} /v1/messages in the span, the adapter sent "
          f"{generate + count} ({generate} generate, {count} count); "
          f"non-200: {sum(c[2] != 200 for c in mine)}")
    if not mine:
        print("busy time unavailable (no matching calls in the log)\n")
        continue
    first = min(c[0] for c in mine)
    union = []  # the stays merged into disjoint busy intervals
    for arrival, end in sorted((c[0], c[1]) for c in mine):
        if union and arrival <= union[-1][1]:
            union[-1][1] = max(union[-1][1], end)
        else:
            union.append([arrival, end])
    rows, previous_end = {}, first
    for arrival, end, _ in mine:
        service = end - max(arrival, previous_end)
        wait = max(0.0, previous_end - arrival)
        row = rows.setdefault(int((end - first) // WINDOW_S), {"service": [], "wait": []})
        row["service"].append(service)
        row["wait"].append(wait)
        previous_end = max(previous_end, end)
    print("minutes  calls  busy   service p50/p90/max s   wait p50/p90 s")
    for index in sorted(rows)[:6]:
        row = rows[index]
        lo, hi = first + index * WINDOW_S, first + (index + 1) * WINDOW_S
        busy = sum(max(0.0, min(e, hi) - max(a, lo)) for a, e in union)
        service, wait = sorted(row["service"]), sorted(row["wait"])
        print(f"{index * 10:>2}-{index * 10 + 10:<3}   {len(service):5}  {busy / WINDOW_S:4.0%}   "
              f"{statistics.median(service):5.2f} / {service[int(0.9 * len(service))]:5.2f} / {service[-1]:5.1f}"
              f"       {statistics.median(wait):5.2f} / {wait[int(0.9 * len(wait))]:5.2f}")
    print()
