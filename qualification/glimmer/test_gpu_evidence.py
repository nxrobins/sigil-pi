"""Check the isolation verdict against small synthetic Metal samples."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from gpu_evidence import check_gpu
import isolate


class IsolationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.context = dict(started=datetime.fromtimestamp(1204, timezone.utc).isoformat(),
                            elapsed_seconds=8,
                            provider_before=dict(model=isolate.MODEL, port=isolate.PORT, slots=50))
        self.instance = dict(pid=123, idle_peer=42, weights_sha256=isolate.WEIGHTS,
                             server_sha256=isolate.SERVER,
                             fixture_sha256=sha256(Path(isolate.__file__).read_bytes()).hexdigest(),
                             args=["-np", "50", "-c", "819200", "--no-kv-unified"])
        self.rows = []
        for ts in range(0, 1216, 2):
            run = ts > 1200
            self.rows.append(dict(ts=ts, gpu_pct=99 if run else 8,
                                  gpu_bytes=(65 if run else 29) * 1024**3,
                                  provider_pid=123 if run else None,
                                  provider_rss_kib=123456 if run else 0,
                                  provider_metal=[ts, ts * 2] if run else None,
                                  peer_metal={"42": [1, 2]}, standby_kib=30000000,
                                  other_peak_kib=0, competing=0, system_metal_kib={}))

    def verdict(self):
        (self.folder / "instance.json").write_text(json.dumps(self.instance))
        (self.folder / "gpu.jsonl").write_text("".join(json.dumps(r) + "\n" for r in self.rows))
        return check_gpu(self.folder, self.context)[1]

    def test_idle_peer_is_allowed_with_stationary_counters(self):
        self.assertEqual(self.verdict(), [])

    def test_changed_counter_detected_without_reported_contention(self):
        self.rows[-3]["peer_metal"]["42"][0] += 1
        self.assertIn("another tracked client joined, left or used Metal", self.verdict())

    def test_system_metal_activity_is_also_reported(self):
        self.rows[-3]["system_metal_kib"]["43"] = 1200000
        self.rows[-3]["peer_metal"]["43"] = [50, 13]
        self.assertTrue(self.verdict())

    def test_quiet_interval_cannot_be_shortened(self):
        self.rows.pop(0)
        self.assertTrue(self.verdict())

    def test_missing_samples_are_not_idle_time(self):
        del self.rows[300:304]
        self.assertTrue(self.verdict())

    def test_replacement_does_not_count_as_continuous_service(self):
        self.rows[-2]["provider_pid"] += 1
        self.assertTrue(self.verdict())

    def test_gpu_memory_ceiling_includes_other_allocations(self):
        self.rows[-2]["gpu_bytes"] = 72 * 1024**3 + 1
        self.assertTrue(self.verdict())

    def test_provider_must_actually_use_metal(self):
        for row in self.rows:
            if row["provider_pid"]:
                row["provider_metal"] = [1, 2]
        self.assertTrue(self.verdict())


if __name__ == "__main__":
    unittest.main()
