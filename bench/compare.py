"""Side-by-side summary of load_ab.py runs. argv: <run dir> [<run dir> ...]"""
import json
import sys
from pathlib import Path

runs = []
for folder in map(Path, sys.argv[1:]):
    report = json.loads((folder / "load-test.json").read_text())
    adapter = json.loads((folder / "adapter.json").read_text())
    runs.append((folder.name, report, adapter))


def row(label, values):
    print(f"{label:<34}" + "".join(f"{str(v):>26}" for v in values))


def generation_rise(samples):
    # Even a run with failed metrics requests produces a useful failure report.
    if len(samples) < 2:
        return "-"
    first, last = (s.get("runtime_generation") for s in (samples[0], samples[-1]))
    return last - first if type(first) is int and type(last) is int else "-"


row("", [name for name, _, _ in runs])
row("measured interval (s)", [r["actual_wall_seconds"] for _, r, _ in runs])
row("session setups failed", [r["seed_failures"] for _, r, _ in runs])
for profile in ("single_step", "tool_using"):
    p = [r["profiles"][profile] for _, r, _ in runs]
    row(f"{profile}: ok / requests", [f"{x['successes']} / {x['requests']}" for x in p])
    row(f"{profile}: statuses", [json.dumps(x["statuses"], sort_keys=True) for x in p])
    # Older reports only have statuses. Newer ones separate pre-turn refusals.
    row(f"{profile}: 429 refusals", [json.dumps(x["refusals"], sort_keys=True)
                                     if "refusals" in x else "-" for x in p])
    row(f"{profile}: latency p50/p95 (s)",
        [f"{x['latency']['p50_ms'] / 1000:.1f} / {x['latency']['p95_ms'] / 1000:.1f}"
         if x["latency"]["p50_ms"] is not None else "-" for x in p])
    row(f"{profile}: queue p50/p95 (s)",
        [f"{x['queue_wait']['p50_ms'] / 1000:.1f} / {x['queue_wait']['p95_ms'] / 1000:.1f}"
         if x["queue_wait"]["p50_ms"] is not None else "-" for x in p])
    row(f"{profile}: recall fail / checks", [f"{x['continuity_failures']} / {x['continuity_checks']}" for x in p])
    if profile == "tool_using":
        row("tool_using: tool contract violations", [x["tool_contract_violations"] for x in p])
row("compiler kills (generation rise)", [generation_rise(r["resource_samples"]) for _, r, _ in runs])
row("successes per minute", [round(sum(x["successes"] for x in r["profiles"].values())
                                   / (r["actual_wall_seconds"] / 60), 1)
                             if r["actual_wall_seconds"] > 0 else "-" for _, r, _ in runs])
row("provider count / generate calls", [f"{a['counts'].get('count_requests', 0)} / "
                                        f"{a['counts'].get('generate_requests', 0)}" for _, _, a in runs])
row("provider calls in flight (peak)", [a["peak_in_flight"] for _, _, a in runs])
for kind in ("count", "generate"):
    row(f"provider {kind} p50/p95 (s)",
        [f"{a['latency'][kind]['p50']} / {a['latency'][kind]['p95']}" for _, _, a in runs])
row("provider answers discarded", [sum(v for k, v in a["counts"].items() if k.endswith("client_disconnected"))
                                   for _, _, a in runs])
print()
for name, r, _ in runs:
    print(f"{name} failed criteria:")
    for failure in r["evaluation"]["failures"]:
        print(f"  - {failure[:150]}")
