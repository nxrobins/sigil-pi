"""Exercise the fixed-limit comparison without a provider or a running service."""

from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from isolate import PROMPT_LOOKUP
from phase_timings import phases
from summarize_provider import summarize
from verify import compare_conditions

BASE = Path(__file__).resolve().parents[2] / "docs/evidence/load-runs/glimmer-concurrent-20261227/full"


class Comparison(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)
        for name in ("run-context.json", "instance.json", "load-test.json"):
            (self.folder / name).write_bytes((BASE / name).read_bytes())
        self.report = self.folder / "load-test.json"
        self.data = json.loads(self.report.read_bytes())
        self.limits = self.data["service_configuration"]["limits"]
        self.limits["llama_slots"] = 50
        self.report.write_text(json.dumps(self.data))

    def test_only_the_physical_slot_count_may_be_added(self):
        result = compare_conditions(self.folder, BASE)
        self.assertEqual(result["matched_limits"], 32)
        for key, value in (("llama_slots", 49), ("llm_retries", 3),
                           ("model_http_timeout_ms", 60001), ("max_tokens_per_turn", 1000001)):
            with self.subTest(key=key):
                old = self.limits[key]
                self.limits[key] = value
                self.report.write_text(json.dumps(self.data))
                with self.assertRaisesRegex(ValueError, "service limits"):
                    compare_conditions(self.folder, BASE)
                self.limits[key] = old

    def test_changed_provider_options(self):
        path = self.folder / "instance.json"
        instance = json.loads(path.read_bytes())
        instance["args"].append("--swa-full")
        path.write_text(json.dumps(instance))
        with self.assertRaisesRegex(ValueError, "provider args"):
            compare_conditions(self.folder, BASE)

    def test_idle_copy_option_has_to_be_explicit_and_keeps_cache_limit(self):
        path = self.folder / "instance.json"
        instance = json.loads(path.read_bytes())
        instance["args"].append("--no-cache-idle-slots")
        instance["fixture_sha256"] = sha256(
            Path(__file__).with_name("isolate.py").read_bytes()).hexdigest()
        path.write_text(json.dumps(instance))
        with self.assertRaisesRegex(ValueError, "provider args"):
            compare_conditions(self.folder, BASE)
        result = compare_conditions(self.folder, BASE, no_cache_idle_slots=True)
        self.assertEqual(result["added_provider_flag"], "--no-cache-idle-slots")
        instance["args"][instance["args"].index("--cache-ram") + 1] = "8192"
        path.write_text(json.dumps(instance))
        with self.assertRaisesRegex(ValueError, "provider args"):
            compare_conditions(self.folder, BASE, no_cache_idle_slots=True)

    def test_prompt_lookup_requires_exact_archive_limits_and_arguments(self):
        baseline = BASE.parents[1] / "glimmer-tools-20261227/full"
        for name in ("run-context.json", "instance.json", "load-test.json"):
            (self.folder / name).write_bytes((baseline / name).read_bytes())
        meta = self.folder / "instance.json"
        instance = json.loads(meta.read_bytes())
        instance["args"].extend(PROMPT_LOOKUP)
        instance["fixture_sha256"] = sha256(
            Path(__file__).with_name("isolate.py").read_bytes()).hexdigest()
        meta.write_text(json.dumps(instance))
        with self.assertRaisesRegex(ValueError, "provider args"):
            compare_conditions(self.folder, baseline)
        result = compare_conditions(self.folder, baseline, prompt_lookup=True)
        self.assertEqual(result["added_provider_args"], list(PROMPT_LOOKUP))
        self.assertEqual(result["matched_limits"], 33)
        with self.assertRaisesRegex(ValueError, "combined experiments"):
            compare_conditions(self.folder, baseline, prompt_lookup=True, no_cache_idle_slots=True)
        for option, value in (("--spec-ngram-simple-size-m", "12"), ("--cache-ram", "8192"),
                              ("-c", "983040"), ("--spec-type", "ngram-cache")):
            changed = instance["args"].copy()
            changed[changed.index(option) + 1] = value
            meta.write_text(json.dumps(dict(instance, args=changed)))
            with self.assertRaisesRegex(ValueError, "provider args"):
                compare_conditions(self.folder, baseline, prompt_lookup=True)
        meta.write_text(json.dumps(instance))
        changed = json.loads(self.report.read_bytes())
        changed["service_configuration"]["limits"]["model_http_timeout_ms"] += 1
        self.report.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, "service limits"):
            compare_conditions(self.folder, baseline, prompt_lookup=True)
        self.report.write_bytes((baseline / "load-test.json").read_bytes())
        path = self.folder / "run-context.json"
        ctx = json.loads(path.read_bytes())
        ctx["artifact"]["sha256"] = "0" * 64
        path.write_text(json.dumps(ctx))
        with self.assertRaisesRegex(ValueError, "same app archive"):
            compare_conditions(self.folder, baseline, prompt_lookup=True)

    def test_error_free_trace_counts_proposals_separately(self):
        # One plain or one tool turn per slot. Counter omits the absent
        # error bucket in an all-success audit.
        for client in self.data["clients"]["records"]:
            client["requests"] = 1
        for name, profile in self.data["profiles"].items():
            profile.update(requests=25, tool_calls_total=25 if name == "tool_using" else 0,
                           retries_total=0, tool_contract_violations=0,
                           incomplete_telemetry=0, continuity_checks=25)
        self.data["seed_failures"] = 0
        self.report.write_text(json.dumps(self.data))
        context = self.folder / "run-context.json"
        ctx = json.loads(context.read_bytes())
        ctx.update(report_sha256=sha256(self.report.read_bytes()).hexdigest(),
                   audit_counts={"llm_ok": 125, "tool:list_dir_ok": 25, "token_count_ok": 125})
        context.write_text(json.dumps(ctx))
        log = self.folder / "provider.log"
        lines = []
        for slot in range(50):
            for step in range(2 + slot % 2):
                key = f"slot id {slot} | task {slot*3 + step} | "
                lines.extend([f"0.01.000.000 slot select: id {slot} selected slot by id ({slot})",
                              f"0.01.001.000 {key}processing task,",
                              f"0.01.003.000 {key}prompt eval time = 2 ms / 38 tokens",
                              f"0.01.007.000 {key}eval time = 4 ms / 7 tokens"])
                if step == 2:
                    lines.append(f"0.01.007.001 {key}draft acceptance = 0.5 ( 4 accepted / 8 generated)")
                lines.append(f"0.01.008.000 {key}stop processing: n_tokens = 45")
        stats = self.folder / "provider-timings.json"
        log.write_text("\n".join(lines))
        stats.write_text(json.dumps(summarize(log)))
        result = phases(self.folder, log)["phases"]
        self.assertEqual(result["setup"]["tasks_with_drafts"], 0)
        self.assertEqual(result["plain_continuity"]["tokens_accepted"], 0)
        recall = result["tool_followup_continuity"]
        self.assertEqual((recall["tokens_proposed"], recall["tokens_accepted"]), (200, 100))
        self.assertEqual((recall["median_prefill_ms"], recall["median_decode_ms"]), (2, 4))
        log.write_text(log.read_text().replace("4 accepted", "9 accepted"))
        stats.write_text(json.dumps(summarize(log)))
        with self.assertRaisesRegex(ValueError, "cannot reconcile"):
            phases(self.folder, log)

    def test_timings_require_matching_prefill_and_decode(self):
        log = self.folder / "provider.log"
        log.write_text(
            "0.03.000.000 I slot print_timing: id 1 | task 1 | prompt eval time = 10 ms / 20 tokens\n"
            "0.04.000.000 I slot print_timing: id 2 | task 2 | prompt eval time = 40 ms / 70 tokens\n"
            "0.06.000.000 I slot print_timing: id 1 | task 1 |    eval time = 80.14 ms / 8 tokens\n"
            "0.08.000.000 I slot print_timing: id 3 | task 3 |    eval time = 70 ms / 80 tokens\n")
        self.assertEqual(summarize(log)["timed_by_output_tokens"], {
            "0-9": dict(samples=1, median_output_tokens=8, median_prefill_ms=10, median_decode_ms=80.14)})

    def test_slot_log_records_the_actual_assignment(self):
        log = self.folder / "provider.log"
        log.write_text(
            "0.10.031.564 I slot       select: id 43 | task -1 | selected slot by id (43)\n"
            "0.13.007.602 I slot       select: id  1 | task -1 | selected slot by id (43)\n")
        self.assertEqual(summarize(log)["totals"], {"explicit_slot_selections": 2,
                                                    "slot_mismatches": 1})


if __name__ == "__main__":
    unittest.main()
