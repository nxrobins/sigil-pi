"""Recompute the harness verdict and include pre-setup compiler resource growth."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.check_readiness_evidence import EvidenceError, _validate_load_report
from scripts.load_test import client_request_floor, evaluate_report

BOUNDS = {"memory_growth_bytes": 512 * 1024**2, "thread_growth": 64, "fd_growth": 256,
          "state_growth_bytes": 10 * 1024**3, "audit_growth_bytes": 512 * 1024**2,
          "minimum_disk_free_ratio": 0.2}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify(folder, digest):
    raw = (folder / "load-test.json").read_bytes()
    report = json.loads(raw)
    ctx = json.loads((folder / "run-context.json").read_text())
    artifact = ctx["artifact"]
    require(sha256(raw).hexdigest() == ctx["report_sha256"], "wrong report digest")
    require(artifact["sha256"] == digest and report["artifact"] == {
        "sha256": digest, "version": artifact["version"]}, "artifact mismatch")
    require(ctx["source_sha256"]["scripts/load_test.py"] ==
            sha256((ROOT / "scripts/load_test.py").read_bytes()).hexdigest(), "harness mismatch")
    service = report["service_configuration"]
    require(ctx["provider_before"] == ctx["provider_after"] and
            service["model"] == ctx["provider_before"]["model"], "provider changed")
    require(service["limits"]["compiler_pool_size"] == 4 and
            service["limits"]["turn_deadline_seconds"] == 120 and
            report["bounds"] == BOUNDS, "unexpected capacity settings")
    duration = report["planned_duration_seconds"]
    require(ctx["elapsed_seconds"] + 1 >= report["actual_wall_seconds"] >= duration, "timing")
    clients = report["clients"]["records"]
    floor = client_request_floor(duration)
    concurrency = report["topology"]["offered_concurrency"]
    require(sorted(c["client"] for c in clients) == list(range(concurrency)) and
            report["clients"]["request_floor"] == floor, "wrong client records")
    profiles = report["profiles"]
    require(set(profiles) == {"single_step", "tool_using"}, "profile mismatch")
    for name, profile in profiles.items():
        members = [c for c in clients if c["profile"] == name]
        require(len(members) == concurrency // 2 and
                sum(c["requests"] for c in members) == profile["requests"] ==
                sum(profile["statuses"].values()) and
                sum(c["successes"] for c in members) == profile["successes"], "client totals")
    samples = report["resource_samples"]
    result = evaluate_report(profiles, report["seed_failures"], samples, BOUNDS,
                             clients=clients, request_floor=floor)
    if report["metrics_sample_failures"]:
        result["failures"].append(
            f"{report['metrics_sample_failures']} authenticated metrics samples failed")
        result["passed"] = False
    require(result == report["evaluation"], "harness verdict mismatch")
    require(ctx["exit_code"] == int(not (report["qualification_eligible"] and result["passed"])),
            "harness exit mismatch")
    problems = list(result["failures"])
    gpu = None
    if ctx.get("io_per_compiler", 1) > 1 or service["limits"].get("model_io_per_compiler", 1) > 1:
        from gpu_evidence import check_gpu
        require(service["limits"]["model_io_per_compiler"] == ctx["io_per_compiler"] and
                service["limits"]["model_http_timeout_ms"] == 60000 and
                service["limits"]["max_tokens"] == 16000 and
                service["limits"]["max_tokens_per_turn"] == 1000000,
                "concurrent IO settings mismatch")
        gpu, contention = check_gpu(folder, ctx)
        problems.extend(contention)
    try:
        _validate_load_report(folder, artifact_sha256=digest, version=artifact["version"])
    except EvidenceError as error:
        problems.append(str(error))
    good = [s for s in ctx["process_samples"] if "error" not in s]
    if (len(good) < 2 or len(good) != len(ctx["process_samples"]) or
            good[-1]["time_unix"] - good[0]["time_unix"] + 6 < duration or
            any(not 0 < b["time_unix"] - a["time_unix"] <= 11 for a, b in zip(good, good[1:]))):
        problems.append("incomplete process sampling")
    if (len({s["host"]["pid"] for s in good}) != 1 or
            any(len(s["compilers"]) != 4 for s in good) or
            any(s["resources"].get("compiler_process_count") != 4 for s in samples)):
        problems.append("process topology changed")
    if not ctx["service_drained"]:
        problems.append("unclean shutdown")
    growth = {}
    for key, bound in [("rss_bytes", "memory_growth_bytes"), ("threads", "thread_growth"),
                       ("fds", "fd_growth")]:
        values = [s["host"][key] + sum(c[key] for c in s["compilers"]) for s in good]
        if values:
            growth[key] = max(values) - values[0]
            if growth[key] > BOUNDS[bound]:
                problems.append(f"host and compiler {key} growth exceeds bound")
    return dict(report_sha256=ctx["report_sha256"], artifact_sha256=digest,
                process_growth=growth, gpu=gpu, passed=not problems, failures=problems)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    verdict = verify(args.folder, args.sha256)
    print(json.dumps(verdict, indent=2))
    sys.exit(0 if verdict["passed"] else 1)
