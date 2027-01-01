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


def compare_conditions(folder, baseline, *, no_cache_idle_slots=False, prompt_lookup=False,
                       admission=False):
    """Require the same hour, harness, limits, and provider with explicit slot routing."""
    def read(directory, name):
        return json.loads((directory / name).read_text())

    before, after = (read(d, "load-test.json") for d in (baseline, folder))
    require(before["planned_duration_seconds"] == 3600
            and before["topology"]["offered_concurrency"] == 50, "wrong baseline")
    for key in ("bounds", "topology", "forecast", "planned_duration_seconds",
                "percentile_method", "request_timeout_seconds", "schema_version"):
        require(before[key] == after[key], f"changed {key}")

    old, new = (read(d, "run-context.json") for d in (baseline, folder))
    require(sha256((baseline / "load-test.json").read_bytes()).hexdigest()
            == old["report_sha256"], "baseline report digest")
    for key in ("provider_before", "provider_after", "io_per_compiler"):
        require(old[key] == new[key], f"changed {key}")
    harness = "scripts/load_test.py"
    require(old["source_sha256"][harness] == new["source_sha256"][harness], "changed harness")
    require(old["artifact"]["sigil_ref"] == new["artifact"]["sigil_ref"], "changed runtime")
    left, right = (read(d, "instance.json") for d in (baseline, folder))
    if prompt_lookup:
        from isolate import PROMPT_LOOKUP
        require(not no_cache_idle_slots and not any(v.startswith("--spec-") for v in left["args"]),
                "unexpected baseline or combined experiments")
        require(old["artifact"] == new["artifact"], "prompt lookup requires the same app archive")
        require(before["service_configuration"] == after["service_configuration"], "changed service limits")
        left["args"].extend(PROMPT_LOOKUP)
    if no_cache_idle_slots:
        left["args"].append("--no-cache-idle-slots")
    if no_cache_idle_slots or prompt_lookup:
        left["fixture_sha256"] = sha256(Path(__file__).with_name("isolate.py").read_bytes()).hexdigest()
    for key in ("server_sha256", "weights_sha256", "args", "fixture_sha256"):
        require(left[key] == right[key], f"changed provider {key}")
    expected = before["service_configuration"]
    count = len(expected["limits"])
    if admission:
        # Only the two new, reported admission defaults may be added.
        # Keep every existing limit, the physical slots and the entire driver fixed.
        require(not (no_cache_idle_slots or prompt_lookup)
                and old["source_sha256"] == new["source_sha256"], "changed admission fixture")
        require(expected["limits"]["llama_slots"] == 50
                and old["provider_before"]["slots"] == 50
                and not {"provider_slots", "extra_in_flight_turns"}.intersection(expected["limits"]),
                "expected a pre-admission 50-slot baseline")
        expected["limits"].update(provider_slots=50, extra_in_flight_turns=2)
    expected["limits"].setdefault("llama_slots", new["provider_before"]["slots"])
    require(expected["limits"]["llama_slots"] == new["provider_before"]["slots"],
            "slot count differs from physical slots")
    require(expected == after["service_configuration"], "changed service limits or routing")
    result = dict(baseline_sha256=old["report_sha256"], matched_limits=count,
                  llama_slots=expected["limits"]["llama_slots"])
    if admission:
        result["admission_defaults"] = dict(provider_slots=50, extra_in_flight_turns=2)
    if no_cache_idle_slots:
        result["added_provider_flag"] = "--no-cache-idle-slots"
    if prompt_lookup:
        result["added_provider_args"] = list(PROMPT_LOOKUP)
        result["matched_artifact_sha256"] = old["artifact"]["sha256"]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("--baseline", type=Path, help="prior verified hour")
    experiment = parser.add_mutually_exclusive_group()
    experiment.add_argument("--no-cache-idle-slots", action="store_true")
    experiment.add_argument("--prompt-lookup", action="store_true")
    experiment.add_argument("--admission", action="store_true",
                            help="compare to the pre-admission 50-slot Glimmer hour")
    args = parser.parse_args()
    if (args.no_cache_idle_slots or args.prompt_lookup or args.admission) and not args.baseline:
        parser.error("this comparison requires --baseline")
    verdict = verify(args.folder, args.sha256)
    if args.baseline:
        verdict["conditions"] = compare_conditions(
            args.folder, args.baseline, no_cache_idle_slots=args.no_cache_idle_slots,
            prompt_lookup=args.prompt_lookup, admission=args.admission)
    print(json.dumps(verdict, indent=2))
    sys.exit(0 if verdict["passed"] else 1)
