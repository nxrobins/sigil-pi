"""Infer phase timings only for a fully reconciled single-read run.

No request identifiers are shared between the driver and provider. With a
dedicated slot per client, one setup generation, no retries, exactly one
read per tool turn and disjoint per-client counts, the lengths of the slot
traces identify the two profiles. Refuse ambiguous inputs. Provider release
times include time spent on cancelled tasks and are not HTTP latencies.
"""

from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
import sys


def require(ok):
    if not ok:
        raise ValueError("cannot reconcile a one-read-per-turn slot trace")


def phases(folder, log):
    def read(name):
        return json.loads((folder / name).read_bytes())

    report, context = read("load-test.json"), read("run-context.json")
    raw = log.read_bytes()
    timings = read("provider-timings.json")
    require(sha256(raw).hexdigest() == timings["source_sha256"])
    counts = context["audit_counts"]
    total = counts["token_count_ok"]
    totals = timings["totals"]
    require(context["report_sha256"] == sha256((folder / "load-test.json").read_bytes()).hexdigest())
    require(report["service_configuration"]["limits"]["llama_slots"] ==
            report["topology"]["offered_concurrency"] == 50)
    require(not report["seed_failures"] and not totals.get("slot_mismatches"))
    require(context["source_sha256"]["scripts/load_test.py"] ==
            "bfbc5adc11c2744350079c0115e5be21bad2aa396613d77e01b6d0037d54f0a9")
    require(total == counts["llm_ok"] + counts.get("llm_error", 0) ==
            totals["explicit_slot_selections"] == totals["launches"] == totals["releases"])
    profiles = report["profiles"]
    tools = profiles["tool_using"]
    require(tools["requests"] == tools["tool_calls_total"] == counts["tool:list_dir_ok"])
    require(not profiles["single_step"]["tool_calls_total"])
    require(not any(p[k] for p in profiles.values() for k in
                    ("retries_total", "tool_contract_violations", "incomplete_telemetry")))

    lengths = {k: Counter() for k in profiles}
    for client in report["clients"]["records"]:
        k = client["profile"]
        lengths[k][1 + client["requests"] * (2 if k == "tool_using" else 1)] += 1
    require(lengths["single_step"].keys().isdisjoint(lengths["tool_using"]))

    slots, tasks, cancelled = defaultdict(list), {}, set()
    for line in raw.decode("utf-8", "replace").splitlines():
        if event := re.search(r"cancel task, id_task = (\d+)", line):
            cancelled.add(event[1])
        match = re.match(r"(\d+)\.(\d+)\.(\d+)\.(\d+) .*?id +(\d+) \| task (\d+) \| (.*)", line)
        if not match:
            continue
        mins, secs, ms, us, slot, task, detail = match.groups()
        at = ((60 * int(mins) + int(secs)) * 1000 + int(ms)) * 1000 + int(us)
        if detail.startswith("processing task,"):
            require(task not in tasks)
            slots[slot].append(task)
            tasks[task] = {"start": at}
        elif detail.startswith("stop processing:"):
            tasks[task]["elapsed"] = (at - tasks[task]["start"]) / 1000
        elif timing := re.match(r"\s*(prompt )?eval time =\s*([\d.]+) ms /\s*(\d+) tokens", detail):
            if timing[1]:
                tasks[task]["prefill"] = float(timing[2])
            else:
                tasks[task].update(decode=float(timing[2]), tokens=int(timing[3]))
        elif draft := re.search(r"draft acceptance =.*?\(\s*(\d+) accepted /\s*(\d+) generated", detail):
            accepted, proposed = map(int, draft.groups())
            require(0 <= accepted <= proposed and "accepted" not in tasks[task])
            tasks[task].update(accepted=accepted, proposed=proposed)
    require(len(tasks) == total and len(cancelled) == totals.get("cancellations", 0))
    require(cancelled <= tasks.keys() and all("elapsed" in t for t in tasks.values()))
    require(len(slots) == 50 and Counter(map(len, slots.values())) ==
            lengths["single_step"] + lengths["tool_using"])
    grouped = defaultdict(list)
    for trace in slots.values():
        tool = len(trace) in lengths["tool_using"]
        grouped["setup"].append(trace[0])
        for step, task in enumerate(trace[1:]):
            if tool and step % 2 == 0:
                phase = "tool_decision"
            else:
                turn = step // 2 if tool else step
                # The pinned driver requests continuity on the first turn and every ten.
                phase = ("tool_followup" if tool else "plain") + ("_continuity" if turn % 10 == 0 else "")
            grouped[phase].append(task)
    for profile, phase in (("tool_using", "tool_followup"), ("single_step", "plain")):
        require(len(grouped[phase + "_continuity"]) == profiles[profile]["continuity_checks"])

    def median_metric(ids, key):
        values = [tasks[t][key] for t in ids if key in tasks[t]]
        return round(median(values), 3) if values else None

    result = {}
    for phase, ids in grouped.items():
        elapsed = sorted(tasks[t]["elapsed"] for t in ids)
        output = [tasks[t]["tokens"] for t in ids if "tokens" in tasks[t]]
        result[phase] = dict(launches=len(ids), cancellations=sum(t in cancelled for t in ids),
            releases_at_or_after_60s=sum(e >= 60000 for e in elapsed),
            median_ms=round(median(elapsed), 3), p95_ms=elapsed[(len(ids)*95 - 1)//100],
            max_ms=elapsed[-1], timed_outputs=len(output), median_tokens=median(output) if output else None,
            median_prefill_ms=median_metric(ids, "prefill"), median_decode_ms=median_metric(ids, "decode"),
            tasks_with_drafts=sum("proposed" in tasks[t] for t in ids),
            tokens_proposed=sum(tasks[t].get("proposed", 0) for t in ids),
            tokens_accepted=sum(tasks[t].get("accepted", 0) for t in ids))
    return dict(source_sha256=timings["source_sha256"], report_sha256=context["report_sha256"],
                phases=result)


if __name__ == "__main__":
    print(json.dumps(phases(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))
