"""Exercise the fixed-limit comparison without a provider or a running service."""

from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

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
