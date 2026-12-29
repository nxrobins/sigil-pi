"""Per-window throughput, latency and concurrency of one or more load runs.

argv: <run dir> [<run dir> ...]. The service log has no timestamps, so the
harness's /v1/metrics poll (every 5 s, one line each) is the clock. A chat
response is placed in the window of the last poll before it. "In flight" is the
sum of the window's successful turn durations over the window (Little's law).
Provider busy uses the late-run back-to-back service times measured by
late_service_probe.py (2.85 s single-step, 3.76 s tool turn), so it is an
estimate that fits the second half of an hour best.

The log names a turn's tenant, not its client. The harness gives client i the
tenant at i // max_concurrent_per_tenant, and clients alternate profiles, so a
tenant with two clients serves both. Its turns are counted as mixed and costed
at the run's own mix of successful single-step and tool turns.
"""
import collections
import json
import statistics
import sys
from pathlib import Path

WINDOW_S, POLL_S = 600, 5
LATE_SERVICE_S = {"single_step": 2.85, "tool_using": 3.76}

for run in map(Path, sys.argv[1:]):
    report = json.loads((run / "load-test.json").read_text())
    tenants = [t["tenant"] for t in json.loads((run / "client-auth.json").read_text())["tenants"]]
    per_tenant = report["topology"]["max_concurrent_per_tenant"]
    served = collections.defaultdict(set)
    for c in report["clients"]["records"]:
        served[tenants[(c["client"] // per_tenant) % len(tenants)]].add(c["profile"])
    profile = {tenant: next(iter(kinds)) if len(kinds) == 1 else "mixed"
               for tenant, kinds in served.items()}
    mix = {p: report["profiles"][p]["successes"] for p in LATE_SERVICE_S}
    cost = dict(LATE_SERVICE_S, mixed=sum(LATE_SERVICE_S[p] * n for p, n in mix.items())
                / sum(mix.values()) if sum(mix.values()) else statistics.mean(LATE_SERVICE_S.values()))
    ticks, windows = 0, collections.defaultdict(lambda: {"ok": [], "kinds": collections.Counter(), "429": 0})
    for line in open(run / "service.log"):
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        if event.get("event") != "http_request":
            continue
        if event["route"] == "/v1/metrics":
            ticks += 1
            continue
        if event["route"] != "/v1/chat":
            continue
        window = windows[ticks * POLL_S // WINDOW_S]
        if event["status"] == 200:
            window["ok"].append(event["duration_ms"] / 1000)
            window["kinds"][profile.get(event["principal"], "?")] += 1
        elif event["status"] == 429:
            window["429"] += 1
    print(f"{run.name}  (first window includes the 50 setup turns)")
    print("minutes   turns/min  median s  p90 s  in flight  single/tool/mixed  est. provider busy  429s")
    for index in sorted(windows)[:6]:
        w = windows[index]
        ok = sorted(w["ok"])
        busy = sum(cost.get(k, 0) * n for k, n in w["kinds"].items()) / WINDOW_S
        # A window can hold only refusals or failures: no latency to report then.
        median = f"{statistics.median(ok):8.1f}" if ok else f"{'-':>8}"
        p90 = f"{ok[int(0.9 * len(ok))]:5.1f}" if ok else f"{'-':>5}"
        print(f"{index * 10:>2}-{index * 10 + 10:<3}     {len(ok) / 10:6.1f}  {median}"
              f"  {p90}  {sum(ok) / WINDOW_S:9.2f}  "
              f"{w['kinds']['single_step']:4}/{w['kinds']['tool_using']}/{w['kinds']['mixed']:<6}"
              f"  {busy:17.0%}  {w['429']:5}")
    floor = report["clients"]["request_floor"]
    per_client = sorted(c["successes"] for c in report["clients"]["records"])
    print(f"successes per client: min {per_client[0]}, median {statistics.median(per_client)}, "
          f"max {per_client[-1]}; floor {floor}\n")
