"""The historical Glimmer comparison accepts only the two new admission defaults."""
import json
from pathlib import Path
import shutil

import pytest

from qualification.glimmer.verify import compare_conditions


def test_admission_comparison_preserves_the_harness_slots_and_all_limits(tmp_path):
    baseline = (Path(__file__).resolve().parents[1]
                / "docs/evidence/load-runs/glimmer-recall-20261228/full")
    for name in ("instance.json", "run-context.json"):
        shutil.copyfile(baseline / name, tmp_path / name)
    path = tmp_path / "load-test.json"
    report = json.loads((baseline / path.name).read_text())
    limits = report["service_configuration"]["limits"]
    original = len(limits)
    limits.update(provider_slots=50, extra_in_flight_turns=2)
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="changed service limits"):
        compare_conditions(tmp_path, baseline)
    result = compare_conditions(tmp_path, baseline, admission=True)
    assert result["matched_limits"] == original == 33
    for key in list(limits):
        value = limits[key]
        limits[key] = None
        path.write_text(json.dumps(report))
        with pytest.raises(ValueError, match="changed service limits"):
            compare_conditions(tmp_path, baseline, admission=True)
        limits[key] = value
    path.write_text(json.dumps(report))
    context = tmp_path / "run-context.json"
    data = json.loads(context.read_text())
    data["source_sha256"]["qualification/glimmer/measure.py"] = "changed"
    context.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="changed admission fixture"):
        compare_conditions(tmp_path, baseline, admission=True)
