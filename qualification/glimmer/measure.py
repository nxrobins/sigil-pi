"""Run the unchanged capacity harness against a verified Linux package and local Glimmer."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import http.client
import json
from pathlib import Path
import platform
import secrets
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "qualification/load-v0.5.0")]
from run import credentials, sample_processes
from scripts.build_release import _pin, load_candidate_record, verify_release
from scripts.failure_drill import _Service
from scripts.release_drill import _create_private, _install_artifact

MODEL = "Muse-Glimmer-1.5-30B-Q8_0.gguf"
HOST = "host.docker.internal"
HARNESS = "bfbc5adc11c2744350079c0115e5be21bad2aa396613d77e01b6d0037d54f0a9"


def metadata(port, path):
    # Metadata only. The service calls both inference and count_tokens in SIGIL.
    conn = http.client.HTTPConnection(HOST, port, timeout=15)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{path} returned {response.status}")
        return json.loads(response.read())
    finally:
        conn.close()


def identity(port, slots):
    model, = metadata(port, "/v1/models")["data"]
    props = metadata(port, "/props")
    if model["id"] != MODEL or props["total_slots"] != slots:
        raise RuntimeError("unexpected model or slot count")
    return {"model": model["id"], "meta": model["meta"], "slots": props["total_slots"],
            "server": props["build_info"], "port": port}


def progress(log_path):
    counts = Counter()
    with log_path.open() as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("route") == "/v1/chat":
                counts[row["status"]] += 1
    print(datetime.now(timezone.utc).isoformat(), "chat responses including setup", dict(counts),
          flush=True)


def measure(args):
    before = identity(args.port, args.slots)
    harness = ROOT / "scripts/load_test.py"
    files = [Path(__file__).resolve(), harness, ROOT / "qualification/load-v0.5.0/run.py",
             ROOT / "scripts/build_release.py", ROOT / "scripts/release_drill.py",
             ROOT / "scripts/failure_drill.py"]
    sources = {str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest() for p in files}
    if sources["scripts/load_test.py"] != HARNESS or platform.machine() != "x86_64":
        raise RuntimeError("expected original load harness on Linux x86_64")
    # An engineering build has its own externally supplied digest. Never change
    # the published record or claim that release's identity for a new build.
    record = load_candidate_record()
    published = args.sha256 == record["sha256"]
    if not published:
        pin = _pin(ROOT / "SIGIL_REV")
        record = dict(record, sigil_ref=pin["ref"], crates_tree=pin["crates"],
                      stdlib_tree=pin["stdlib"])
    artifact = verify_release(args.archive, record=dict(record, sha256=args.sha256))
    args.output.mkdir(mode=0o700, parents=True)
    path = args.output / "load-test.json"
    samples, stop = [], threading.Event()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        install = _install_artifact(args.archive, work / "release", "candidate")
        if any(install[k] != artifact[k] for k in ("sha256", "version")):
            raise RuntimeError("installation identity changed")
        ops, auth, clients = credentials(work)
        state = work / "state"
        state.mkdir()
        settings = {"PI_MODEL": MODEL, "PI_THINKING": "disabled",
                    "PI_MODEL_IO_PER_COMPILER": str(args.io_slots)}
        if args.affinity:
            settings["PI_LLAMA_SLOTS"] = str(before["slots"])
        service = _Service(
            install["root"], state, auth_file=auth, token=ops, audit_key=secrets.token_hex(32),
            label="load", settings=settings,
            endpoint=f"http://{HOST}:{args.port}/v1/messages")
        sampler = threading.Thread(target=sample_processes, args=(service, stop, samples))
        try:
            service.start()
            sampler.start()
            cmd = [sys.executable, str(harness), "--target", f"http://127.0.0.1:{service.port}",
                   "--credentials", str(clients), "--artifact-digest", args.sha256,
                   "--version", artifact["version"], "--output", str(path)]
            if args.smoke:
                cmd += ["--smoke-test", "--concurrency", str(args.smoke),
                        "--duration", str(args.seconds)]
            else:
                cmd += ["--forecast-approved-by", args.approver, "--concurrency", "50",
                        "--duration", "3600"]
            started = datetime.now(timezone.utc).isoformat()
            start = time.monotonic()
            print(started, artifact, before, flush=True)
            with subprocess.Popen(cmd) as run:
                while True:
                    try:
                        result = run.wait(timeout=60)
                        break
                    except subprocess.TimeoutExpired:
                        progress(service.log_path)
            elapsed = time.monotonic() - start
            progress(service.log_path)
        finally:
            stop.set()
            if sampler.ident is not None:
                sampler.join()
            service.drain()
        forges = Counter()
        for log in state.rglob("*.jsonl"):
            with log.open() as stream:
                for line in stream:
                    entry = json.loads(line)
                    if "kind" in entry and "input_sha256" in entry:
                        status = "error" if entry["error"] else "ok"
                        forges[entry["kind"] + "_" + status] += 1
    # A crashed provider still leaves a raw report, process measurements
    # and audit counts. Save those before rejecting the missing identity.
    try:
        after = identity(args.port, args.slots)
    except (OSError, http.client.HTTPException, ValueError, RuntimeError, KeyError, TypeError) as error:
        after = {"unavailable": type(error).__name__}
    context = dict(started=started, elapsed_seconds=elapsed, published_archive=published,
                   io_per_compiler=args.io_slots, artifact=artifact,
                   provider_before=before, provider_after=after,
                   source_sha256=sources, process_samples=samples, audit_counts=forges,
                   report_sha256=sha256(path.read_bytes()).hexdigest(), exit_code=result,
                   service_drained=True)
    _create_private(args.output / "run-context.json", json.dumps(context, indent=2) + "\n")
    print("audited forges", dict(forges), flush=True)
    if after != before:
        print("provider missing or changed, measurement invalid", file=sys.stderr)
        return 1
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("output", type=Path)
    parser.add_argument("--port", type=int, default=18082)
    parser.add_argument("--slots", type=int, choices=[2, 4, 16, 32, 50], default=2)
    parser.add_argument("--affinity", action="store_true", help="use the dedicated llama.cpp slots")
    parser.add_argument("--io-slots", type=int, choices=range(1, 17), default=1)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--smoke", choices=[2, 50], type=int)
    mode.add_argument("--approver")
    parser.add_argument("--seconds", type=int, default=75, help="smoke only")
    sys.exit(measure(parser.parse_args()))
