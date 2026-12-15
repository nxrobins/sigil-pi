"""Sample the GPU and memory state macOS exposes without sudo, one JSON line every N s.

argv: <output .jsonl> [<interval s, default 5>]. Runs until killed. Per sample:
  t                 epoch seconds
  gpu               ioreg AGXAccelerator PerformanceStatistics: device / renderer
                    utilization %, "Alloc system memory" and "In use system memory"
                    (bytes the GPU driver has allocated / is using)
  runner            Ollama's model runner process, if loaded: pid, RSS bytes
  vm                vm_stat page counts (free, active, wired, compressed, swapins, swapouts)
                    and the page size
  busy              processes over 20% CPU: [command, %CPU]. Catches background
                    work (mediaanalysisd, Spotlight) that may share the GPU
These answer the allocator question directly: if decode slows while GPU memory
or compression jumps, and powermetrics shows the GPU clock holding, it is memory.
"""
import json
import re
import subprocess
import sys
import time

OUT, INTERVAL = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 5.0
GPU_KEYS = {"Device Utilization %": "device_pct", "Renderer Utilization %": "renderer_pct",
            "Alloc system memory": "alloc_bytes", "In use system memory": "in_use_bytes"}
VM_KEYS = {"Pages free": "free", "Pages active": "active", "Pages wired down": "wired",
           "Pages occupied by compressor": "compressed", "Swapins": "swapins", "Swapouts": "swapouts"}


def run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout


def gpu():
    text = run("ioreg", "-r", "-c", "AGXAccelerator", "-d", "1")
    stats = re.search(r'"PerformanceStatistics" = \{([^}]*)\}', text)
    pairs = dict(re.findall(r'"([^"]+)"=(\d+)', stats.group(1))) if stats else {}
    return {short: int(pairs[key]) for key, short in GPU_KEYS.items() if key in pairs}


def runner():
    for line in run("ps", "-axo", "pid=,rss=,command=").splitlines():
        if "ollama runner" in line:
            pid, rss = line.split()[:2]
            return {"pid": int(pid), "rss_bytes": int(rss) * 1024}
    return None


def vm():
    text = run("vm_stat")
    page = int(re.search(r"page size of (\d+) bytes", text).group(1))
    counts = {short: int(m.group(1)) for key, short in VM_KEYS.items()
              if (m := re.search(re.escape(key) + r":\s+(\d+)", text))}
    return {"page_bytes": page, **counts}


def busy():
    rows = []
    for line in run("ps", "-axo", "pcpu=,comm=").splitlines():
        cpu, _, command = line.strip().partition(" ")
        if float(cpu) > 20:
            rows.append([command.strip().rsplit("/", 1)[-1], float(cpu)])
    return sorted(rows, key=lambda r: -r[1])


with open(OUT, "a", buffering=1) as out:
    while True:
        started = time.time()
        try:
            sample = {"t": round(started, 2), "gpu": gpu(), "runner": runner(), "vm": vm(), "busy": busy()}
        except Exception as error:  # a missed sample must not end the watch
            sample = {"t": round(started, 2), "error": repr(error)}
        out.write(json.dumps(sample) + "\n")
        time.sleep(max(0.0, INTERVAL - (time.time() - started)))
