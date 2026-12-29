"""Line up Inkling's decode speed with the GPU clock, power and memory, minute by minute.

argv: <knee_run.sh's NAME-host dir> [<ollama.log>]. Reads
  marks.jsonl          phase times written by knee_run.sh
  powermetrics.plist   `powermetrics -f plist` samples (NUL-separated plist
                       documents); absent for a `knee_run.sh nopm` run
  gpu.jsonl            gpu_watch.py samples (GPU utilization and driver memory,
                       runner RSS, vm_stat, busy processes)
and Ollama's log through ollama_calls.py's parser. Finds the knee (first minute whose
3-minute median decode speed is under 70% of the first 10 minutes'), then compares
the 5 minutes before it with the 5 minutes after it.
"""
import json
import plistlib
import runpy
import statistics
import sys
from pathlib import Path

HOST = Path(sys.argv[1])
LOG = sys.argv[2] if len(sys.argv) > 2 else "/opt/homebrew/var/log/ollama.log"
BIN_S = 60

# Key on the whole phase: "load done (exit 0)" must not overwrite "load".
marks = {m["phase"]: m["t"] for m in map(json.loads, open(HOST / "marks.jsonl"))}
start = marks["load"]
stop = next((t for p, t in marks.items() if p.startswith("load done")), start + 1500 + 120)

sys.argv = ["ollama_calls.py", LOG]
calls = runpy.run_path(str(Path(__file__).with_name("ollama_calls.py")))["calls"]


def decode_rate(c):
    tokens, seconds = c["iterations"] + c["accepted"], c["decode_end"] - c["prefill_end"]
    return tokens / seconds if tokens >= 40 and seconds > 0 else None


power = []
PM = HOST / "powermetrics.plist"  # absent for a `knee_run.sh nopm` run
for chunk in (PM.read_bytes() if PM.exists() else b"").split(b"\0"):
    if chunk.strip():
        sample = plistlib.loads(chunk.strip())
        gpu, processor = sample.get("gpu", {}), sample.get("processor", {})
        power.append({"t": sample["timestamp"].timestamp(), "gpu_mhz": gpu.get("freq_hz", 0) / 1e6,
                      "gpu_active": 1 - gpu.get("idle_ratio", 1),
                      "gpu_watts": processor.get("gpu_power", gpu.get("gpu_power", 0)) / 1000,
                      "pressure": sample.get("thermal_pressure", "?")})
watch = [w for w in map(json.loads, open(HOST / "gpu.jsonl")) if "gpu" in w]

bins = {}
for c in calls:
    if start <= c["start"] < stop and (rate := decode_rate(c)):
        bins.setdefault(int((c["start"] - start) // BIN_S), {}).setdefault("decode_tps", []).append(rate)
for p in power:
    if start <= p["t"] < stop:
        row = bins.setdefault(int((p["t"] - start) // BIN_S), {})
        for key in ("gpu_mhz", "gpu_active", "gpu_watts", "pressure"):
            row.setdefault(key, []).append(p[key])
previous = None
for w in watch:
    if start <= w["t"] < stop:
        row = bins.setdefault(int((w["t"] - start) // BIN_S), {})
        page = w["vm"]["page_bytes"]
        row.setdefault("gpu_busy_pct", []).append(w["gpu"].get("device_pct", 0))
        row.setdefault("in_use_gb", []).append(w["gpu"].get("in_use_bytes", 0) / 2**30)
        row.setdefault("alloc_gb", []).append(w["gpu"].get("alloc_bytes", 0) / 2**30)
        row.setdefault("runner_pid", []).append((w["runner"] or {}).get("pid", 0))
        # CPU% per process this sample; a process absent from a sample counts as 0
        row.setdefault("busy", []).append({name: pct for name, pct in w.get("busy") or []})
        row.setdefault("rss_gb", []).append((w["runner"] or {}).get("rss_bytes", 0) / 2**30)
        row.setdefault("compressed_gb", []).append(w["vm"]["compressed"] * page / 2**30)
        if previous:
            per_min = (w["vm"]["swapouts"] - previous["vm"]["swapouts"]) * 60 / (w["t"] - previous["t"])
            row.setdefault("swapout_pages_per_min", []).append(per_min)
        previous = w


def summary(rows, key):
    values = [v for row in rows for v in row.get(key, [])]
    if not values:
        return None
    if key in ("pressure", "runner_pid"):
        return max(set(values), key=values.count)
    return statistics.median(values)


POWER_KEYS = ("gpu_mhz", "gpu_active", "gpu_watts", "pressure") if power else ()
KEYS = ("decode_tps", *POWER_KEYS, "gpu_busy_pct", "in_use_gb", "alloc_gb", "rss_gb",
        "compressed_gb", "swapout_pages_per_min", "runner_pid")
print("min  " + "  ".join(f"{k:>12}" for k in KEYS))
for index in sorted(bins):
    cells = [summary([bins[index]], k) for k in KEYS]
    print(f"{index:>3}  " + "  ".join(f"{c:>12.2f}" if isinstance(c, float) else f"{str(c):>12}" for c in cells))

early = summary([bins[i] for i in range(10) if i in bins], "decode_tps")
if early is None:
    sys.exit("no knee: no decode sample in the first 10 minutes to compare against")
knee = next((i for i in sorted(bins) if i >= 3 and (m := summary(
    [bins[j] for j in (i - 1, i, i + 1) if j in bins], "decode_tps")) is not None and m < 0.7 * early), None)
if knee is None:
    sys.exit(f"no knee: decode never fell under 70% of the first 10 minutes' {early:.0f} tok/s")
before = {k: summary([bins[i] for i in range(knee - 5, knee) if i in bins], k) for k in KEYS}
after = {k: summary([bins[i] for i in range(knee + 1, knee + 6) if i in bins], k) for k in KEYS}
print(f"\nknee at minute {knee} of the load (decode {early:.0f} tok/s in the first 10 minutes)")
for k in KEYS:
    print(f"  {k:<22} before {before[k]!s:>10.10}   after {after[k]!s:>10.10}")


def cpu_by_process(minutes):
    samples = [s for i in minutes if i in bins for s in bins[i].get("busy", [])]
    names = {n for s in samples for n in s if "ollama" not in n}
    return {n: sum(s.get(n, 0) for s in samples) / len(samples) for n in names} if samples else {}


cpu_before = cpu_by_process(range(knee - 5, knee))
cpu_after = cpu_by_process(range(knee + 1, knee + 6))
print("\nother processes, mean %CPU per 5-s sample (over 20% when seen), before -> after:")
for name in sorted(set(cpu_before) | set(cpu_after), key=lambda n: -cpu_after.get(n, 0))[:8]:
    print(f"  {name[:40]:<40} {cpu_before.get(name, 0):6.1f} -> {cpu_after.get(name, 0):6.1f}")
