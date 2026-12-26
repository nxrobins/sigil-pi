"""Launch one local Glimmer for qualification and log sampled GPU contention.

The lock coordinates copies of this fixture. Other applications on macOS
can still use Metal. Never signal an unrelated process or hide a collision.
"""
import argparse
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import tempfile
import time

MODEL = "Muse-Glimmer-1.5-30B-Q8_0.gguf"
WEIGHTS = "3ecb6a111c87cd1ebf51898b2f5472d2d4faeb639ca9dfa058d34fac19a3e77f"
SERVER = "b98ac18a32c1f421253cdf26b304884469a9f40f585d1bab8579544ca3a3108f"
PORT = 18082
INTERVAL = 2
IDLE_SECONDS = 45


def check(path, expected):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024**2), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"wrong digest for {path.name}")


ENGINES = ("llama-server", "llama-cli", "ollama", "mlx", "lm studio", "llm-engine", "vllm")


def metal_usage():
    # IORegistry exposes per-Metal-client counters even when a model is
    # resident but inactive. Retain no command lines or application names.
    clients = subprocess.check_output(
        ["ioreg", "-r", "-c", "AGXDeviceUserClient", "-d", "1", "-w0"], text=True, timeout=5)
    counters = {}
    for entry in clients.split("+-o AGXDeviceUserClient")[1:]:
        owner = re.search(r'"IOUserClientCreator" = "pid (\d+),', entry)
        last = re.findall(r'"lastSubmittedTime"=(\d+)', entry)
        gpu = re.findall(r'"accumulatedGPUTime"=(\d+)', entry)
        if owner and last and len(last) == len(gpu):
            counters.setdefault(int(owner[1]), []).extend(zip(map(int, last), map(int, gpu)))
    if not counters:
        raise RuntimeError("Metal counters unavailable")
    return {pid: (max(t for t, _ in pairs), sum(g for _, g in pairs))
            for pid, pairs in counters.items()}


def sample(own, standby=None):
    agx = subprocess.check_output(["ioreg", "-r", "-c", "AGXAccelerator", "-d", "1", "-w0"],
                                  text=True, timeout=5)
    fields = dict(re.findall(r'"(Device Utilization %|In use system memory)"=(\d+)', agx))
    rows = subprocess.check_output(["ps", "-A", "-o", "pid=,rss=,comm="], text=True, timeout=5)
    metal = metal_usage()
    peers = {}
    others = []
    standby_rss = 0
    ours = 0
    for row in rows.splitlines():
        pid, rss, path = row.strip().split(None, 2)
        if int(pid) == own:
            ours = int(rss)
        elif (any(name in path.lower() for name in ENGINES)
              or (int(pid) in metal and (int(rss) >= 1024**2
                  or Path(path).name.lower().startswith(("python", "mesh-llm"))))):
            if int(pid) in metal:
                peers[pid] = metal[int(pid)]
            if int(pid) == standby and Path(path).name == "llama-server":
                standby_rss = int(rss)
            else:
                others.append(int(rss))
    return dict(ts=time.time(), gpu_pct=int(fields["Device Utilization %"]),
                gpu_bytes=int(fields["In use system memory"]), provider_pid=own,
                provider_rss_kib=ours, provider_metal=metal.get(own), peer_metal=peers,
                standby_kib=standby_rss, other_peak_kib=max(others, default=0),
                competing=sum(rss >= 1024**2 for rss in others)
                + int(standby is not None and (not standby_rss or str(standby) not in peers)))


def ready():
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=1)
    try:
        conn.request("GET", "/health")
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def run(args, samples, log):
    previous = None

    def record(pid):
        nonlocal previous
        row = sample(pid, args.idle_peer)
        if previous is not None and row["peer_metal"] != previous:
            row["competing"] += 1
        previous = row["peer_metal"]
        print(json.dumps(row, separators=(",", ":")), file=samples, flush=True)
        return row

    check(args.server, SERVER)
    check(args.model, WEIGHTS)
    idle = None
    until = time.monotonic() + args.max_seconds
    while time.monotonic() < until and not (args.directory / "stop").exists():
        row = record(None)
        if row["competing"] or row["gpu_pct"] > 20 or row["gpu_bytes"] > 6 * 1024**3:
            idle = None
        elif idle is None:
            idle = time.monotonic()
        elif time.monotonic() - idle >= IDLE_SECONDS:
            break
        time.sleep(INTERVAL)
    else:
        raise RuntimeError("no idle window")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", PORT))
    kv = ["--kv-unified", "--kv-unified-per-slot", "16384"]
    if args.split:
        if args.context != args.slots * 16384:
            raise ValueError("split cache must provide 16384 tokens per slot")
        kv = ["--no-kv-unified"]
    options = [
        "--alias", MODEL, "-ngl", "99", "--jinja", "--reasoning", "off",
        "--seed", "261014", "--temp", "0", "--reasoning-effort", "low",
        "--host", "127.0.0.1", "--port", str(PORT), "-c", str(args.context),
        "-np", str(args.slots), *kv,
        "--cache-ram", "4096", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
        "--threads-http", "64", "--swa-full"]
    with subprocess.Popen([str(args.server), "-m", str(args.model), *options],
                          stdout=log, stderr=subprocess.STDOUT) as proc:
        try:
            meta = dict(pid=proc.pid, idle_peer=args.idle_peer, weights_sha256=WEIGHTS,
                        server_sha256=SERVER, args=options,
                        fixture_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
            (args.directory / "instance.json").write_text(json.dumps(meta, indent=2) + "\n")
            online = False
            while time.monotonic() < until and not (args.directory / "stop").exists():
                if proc.poll() is not None:
                    raise RuntimeError(f"provider exited with {proc.returncode}")
                current = record(proc.pid)
                if not online and not current["competing"] and ready():
                    online = True
                    (args.directory / "ready").touch()
                    print("Ready", proc.pid, flush=True)
                time.sleep(INTERVAL)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--slots", type=int, choices=[16, 32, 50], default=50)
    parser.add_argument("--idle-peer", type=int, help="resident llama-server PID, requires "
                        "unchanged Metal submission and GPU time counters through the entire test")
    parser.add_argument("--split", action="store_true")
    parser.add_argument("--context", type=int, default=131072)
    parser.add_argument("--max-seconds", type=int, default=7200)
    args = parser.parse_args()
    lock = Path(tempfile.gettempdir()) / f"sigil-pi-glimmer-{os.getuid()}.lock"
    with lock.open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        args.directory.mkdir(mode=0o700)
        signal.signal(signal.SIGTERM, lambda *_: (args.directory / "stop").touch())
        with (args.directory / "gpu.jsonl").open("x") as samples, \
                (args.directory / "provider.log").open("x") as log:
            run(args, samples, log)


if __name__ == "__main__":
    main()
