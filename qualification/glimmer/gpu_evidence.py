"""Save metadata only and independently check sampled GPU isolation."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from isolate import (IDLE_SECONDS, INTERVAL, MODEL, PORT, PROMPT_LOOKUP, QUIET_SECONDS, SERVER,
                     SLIDING_PEAK_BYTES, SLIDING_START_BYTES, WEIGHTS)


def interval(context):
    start = datetime.fromisoformat(context["started"]).timestamp()
    return start, start + context["elapsed_seconds"]


def check_gpu(folder, context):
    instance = json.loads((folder / "instance.json").read_text())
    rows = [json.loads(line) for line in (folder / "gpu.jsonl").read_text().splitlines()]
    start, end = interval(context)
    args = instance["args"]
    fixture = sha256(Path(__file__).with_name("isolate.py").read_bytes()).hexdigest()
    original_smoke = (
        instance["fixture_sha256"] == "5c81fe05c48c3942e6b17e904b614bcb4f81ba16b87a8b7c9448732bfbafccae"
        and context["report_sha256"] == "1ecbccca4a7c39ac419b1e9b217f932b8d6ce0f2d70ef5b0f23c1f5d3eef15f1")
    previous = "b5d2c21ccdf92bc95d4dff6665f7053e8d4b130a58fa99bcf70e3b44cc0c8d94"
    # Prior monitors have identical isolation bounds but no prompt lookup.
    idle_copy_fixture = "b2d38f0037958202bbe290c0c1ab0c53b39adc76b5e5050b93cc44212d78e03d"
    original_split = "388700526ed5a3527aaab42a29975a817f8cce4947eab5a98fdd34ebde7d7ab5"
    split_fixtures = {fixture, original_split, idle_copy_fixture}
    sliding = "--swa-full" not in args
    if any(arg.startswith("--spec-") for arg in args):
        if (instance["fixture_sha256"] != fixture or not sliding or "--no-cache-idle-slots" in args
                or args[-len(PROMPT_LOOKUP):] != list(PROMPT_LOOKUP)
                or any(arg.startswith("--spec-") for arg in args[:-len(PROMPT_LOOKUP)])):
            raise ValueError("unexpected speculative decoding settings")
    if ((instance["fixture_sha256"] not in {previous, *split_fixtures} and not original_smoke)
            or ("--no-cache-idle-slots" in args and
                (not sliding or instance["fixture_sha256"] not in {fixture, idle_copy_fixture}))
            or (sliding and (instance["fixture_sha256"] not in split_fixtures
                             or "--no-kv-unified" not in args
                             or int(args[args.index("-c") + 1]) != 16384 * context["provider_before"]["slots"]))
            or instance["weights_sha256"] != WEIGHTS or instance["server_sha256"] != SERVER
            or context["provider_before"]["model"] != MODEL
            or context["provider_before"]["port"] != PORT
            or str(context["provider_before"]["slots"]) != args[args.index("-np") + 1]):
        raise ValueError("wrong GPU fixture, model, port or slot count")
    running = [r for r in rows if r["provider_pid"] is not None]
    idle = rows[:len(rows) - len(running)]
    failures = []
    ceiling = SLIDING_START_BYTES if sliding else 6 * 1024**3
    quiet = QUIET_SECONDS if sliding else IDLE_SECONDS
    if (not idle or idle[-1]["ts"] - idle[0]["ts"] < quiet or
            any(r["gpu_pct"] > 20 and idle[-1]["ts"] - r["ts"] <= IDLE_SECONDS
                or r["gpu_bytes"] > ceiling for r in idle)):
        failures.append("no verified idle window before startup")
    if (not running or running[0]["ts"] > start or running[-1]["ts"] < end or
            any(r["provider_pid"] != instance["pid"] or not r["provider_rss_kib"] for r in running)
            or any(not 0 < b["ts"] - a["ts"] <= INTERVAL * 3 for a, b in zip(rows, rows[1:]))):
        failures.append("incomplete GPU sampling or provider restart")
    collisions = sum(bool(r["competing"] or r["other_peak_kib"] >= 1024**2) for r in rows)
    if collisions:
        failures.append(f"competing GPU activity in {collisions} samples")
    active = [r for r in running if start <= r["ts"] <= end]
    summary = dict(samples=len(active), competing_samples=collisions,
                   peak_gpu_bytes=max((r["gpu_bytes"] for r in active), default=0),
                   peak_provider_kib=max((r["provider_rss_kib"] for r in active), default=0),
                   busy_samples=sum(r["gpu_pct"] >= 90 for r in active))
    if sliding:
        if any(r["gpu_bytes"] > SLIDING_PEAK_BYTES for r in running):
            failures.append("combined GPU capacity exceeded")
        if any(not set(r["system_metal_kib"]).issubset(r["peer_metal"]) for r in rows):
            failures.append("missing system GPU counters")
        summary.update(quiet_seconds=round(idle[-1]["ts"] - idle[0]["ts"], 2) if idle else 0,
                       initial_gpu_bytes=idle[-1]["gpu_bytes"] if idle else None)
    if not original_smoke:
        # Recompute independently, including the standby process. Its RSS
        # alone cannot distinguish a sleeping model from active inference.
        peers = rows[0]["peer_metal"]
        standby = instance["idle_peer"]
        if standby is not None and (
                str(standby) not in peers or not all(r["standby_kib"] > 0 for r in rows)):
            failures.append("no continuous Metal accounting for standby server")
        changes = sum(r["peer_metal"] != peers for r in rows)
        if changes:
            failures.append("another tracked client joined, left or used Metal")
        own = [r["provider_metal"] for r in active]
        if (len(own) < 2 or not all(own) or own[-1][1] <= own[0][1]
                or any(b[1] < a[1] for a, b in zip(own, own[1:]))):
            failures.append("no continuous Metal activity record for test provider")
        summary.update(monitored_peers=len(peers), peer_counter_changes=changes)
    return summary, failures


def capture(directory, folder):
    context = json.loads((folder / "run-context.json").read_text())
    _, end = interval(context)
    instance = json.loads((directory / "instance.json").read_text())
    sliding = "--swa-full" not in instance["args"]
    ceiling = SLIDING_START_BYTES if sliding else 6 * 1024**3
    selected = []
    with (directory / "gpu.jsonl").open() as stream:
        for line in stream:
            if not line.endswith("\n"):
                break
            row = json.loads(line)
            if row["provider_pid"] is None and (
                    row["competing"] or (not sliding and row["gpu_pct"] > 20)
                    or row["gpu_bytes"] > ceiling):
                selected.clear()
                continue
            selected.append(line)
            if row["ts"] >= end:
                break
        else:
            raise ValueError("wait for a GPU sample after the run ends")
    if not selected or json.loads(selected[-1])["ts"] < end:
        raise ValueError("missing final GPU sample")
    with (folder / "instance.json").open("xb") as meta:
        meta.write((directory / "instance.json").read_bytes())
    with (folder / "gpu.jsonl").open("x") as output:
        output.writelines(selected)
    print(check_gpu(folder, context))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("folder", type=Path)
    opts = parser.parse_args()
    capture(opts.directory, opts.folder)
