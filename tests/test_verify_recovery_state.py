"""Independent persisted-state reader and fail-closed report augmentation."""
import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from conftest import PI_ROOT
from scripts.release_drill import FIXTURE_SESSION, FIXTURE_TENANT, _session_files
from scripts.verify_recovery_state import ROW_MARKER, SCHEDULE_FIELDS, snapshot, verify_state


@pytest.mark.parametrize("layout,schema", [(1, 1), (2, 2)])
def test_snapshot_reads_persisted_files_and_schedule_fields(tmp_path, layout, schema):
    digest = _session_files(FIXTURE_TENANT, FIXTURE_SESSION)[0].split("/")[1].removesuffix(".kv")
    sandbox = tmp_path / "sandboxes" / (digest[:16] if layout == 1 else digest)
    sandbox.mkdir(parents=True)
    body = "persisted λ\n".encode()
    (sandbox / "first.txt").write_bytes(body)
    entry = {field: None for field in SCHEDULE_FIELDS}
    entry.update(name="daily", message='preserve "message"', every_ms=86400000,
                 last_run=1700000000, last_status="ok")
    if schema == 1:
        (tmp_path / "product-schedules.json").write_text(json.dumps({"key": entry}))
    else:
        (tmp_path / "product-schedules.json").write_text(json.dumps(ROW_MARKER))
        with closing(sqlite3.connect(tmp_path / "product-quotas.sqlite3")) as db, db:
            columns = [field for field in SCHEDULE_FIELDS if field != "message"]
            db.execute("CREATE TABLE schedules (key PRIMARY KEY, " + ", ".join(columns) + ")")
            db.execute("CREATE TABLE schedule_messages (key PRIMARY KEY, message)")
            db.execute("INSERT INTO schedules VALUES (" + ",".join("?" for _ in range(len(columns)+1))
                       + ")", ["key", *[entry[field] for field in columns]])
            db.execute("INSERT INTO schedule_messages VALUES (?, ?)", ["key", entry["message"]])
    found = snapshot(tmp_path, FIXTURE_TENANT, FIXTURE_SESSION)
    assert (found["sandbox_layout"], found["schedule_schema"]) == (layout, schema)
    assert found["sandbox_files"] == {"first.txt": {"size": len(body),
                                                   "sha256": hashlib.sha256(body).hexdigest()}}
    assert found["schedules"] == {"key": entry}


def test_state_verifier_never_qualifies_a_failed_drill(tmp_path):
    with pytest.raises(ValueError, match="not qualified"):
        verify_state({"qualification_eligible": False}, {}, tmp_path)


def test_verifier_cli_records_failure_before_report_can_be_signed(tmp_path):
    report = tmp_path / "report.json"
    fixture = tmp_path / "fixture.json"
    report.write_text(json.dumps({"qualification_eligible": True, "qualification_failures": []}))
    fixture.write_text("{}")
    result = subprocess.run([sys.executable, str(PI_ROOT / "scripts/verify_recovery_state.py"),
                             "--report", str(report), "--fixture", str(fixture),
                             "--work-dir", str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 1
    saved = json.loads(report.read_text())
    assert saved["qualification_eligible"] is False
    assert saved["state_fixture_verification"]["passed"] is False
    assert saved["qualification_failures"] == ["fixture state: 'migration_state'"]


def test_corrupt_archive_invalidates_the_report_even_when_the_reader_raises(
        tmp_path, monkeypatch):
    from scripts import verify_recovery_state as verifier
    report = tmp_path / "report.json"
    fixture = tmp_path / "fixture.json"
    archive = tmp_path / "broken.tar.gz"
    report.write_text(json.dumps({"qualification_eligible": True, "qualification_failures": []}))
    fixture.write_text("{}")
    archive.write_bytes(b"not a backup")
    monkeypatch.setattr(sys, "argv", ["verify", "--report", str(report),
                                      "--fixture", str(fixture), "--work-dir", str(tmp_path)])

    def read_broken_archive(*args):
        return verifier.archive_snapshot(archive, FIXTURE_TENANT, FIXTURE_SESSION)

    monkeypatch.setattr(verifier, "verify_state", read_broken_archive)
    assert verifier.main() == 1
    saved = json.loads(report.read_text())
    assert saved["qualification_eligible"] is False
    assert saved["state_fixture_verification"]["passed"] is False
    assert "cannot read state backup" in saved["qualification_failures"][0]


@pytest.mark.parametrize("formats", [{}, {"to_layout": 1}, {"schedule_store.to_schema": 1}])
def test_migrate_capable_candidate_must_declare_both_formats(tmp_path, monkeypatch, formats):
    from scripts import verify_recovery_state as verifier
    state = {"sandbox_layout": 1, "schedule_schema": 1,
             "sandbox_files": {"one": {}, "two": {}}, "schedules": {"one": {}, "two": {}}}
    fixture = {"migration_state": state, "tenant": "tenant", "session": "session",
               "backup_sha256": "backup", "artifact_sha256": "old", "artifact_version": "0.4.0"}
    report = {"qualification_eligible": True, "qualification_failures": [],
              "backup": {"sha256": "backup"},
              "artifacts": {"old": {"sha256": "old", "version": "0.4.0"}},
              "evaluation": {"continuity": {"session": {"tenant": "tenant", "session": "session"}}},
              "state_migration": {"commands": {"new": {"migrate": True}}, "formats": {"new": formats}}}
    # A candidate could leave every persisted format unchanged and omit its
    # declaration. That is missing evidence, never proof of a no-work migration.
    monkeypatch.setattr(verifier, "snapshot", lambda *args: state)
    monkeypatch.setattr(verifier, "archive_snapshot", lambda *args: state)
    with pytest.raises(ValueError, match="candidate migration formats"):
        verify_state(report, fixture, tmp_path)


def test_reading_the_schedule_ledger_closes_its_connection(tmp_path, monkeypatch):
    """A sqlite3 connection's with block commits or rolls back; it does not
    close the connection. The reader left each one to the garbage collector,
    which frees a connection only in a full collection (its statement cache
    refers back to it), and the failure drill reads the ledger 26 times a
    run. Under coverage the suite reached 4,760 open files, and every later
    select() failed with "filedescriptor out of range"."""
    import scripts.verify_recovery_state as verifier

    (tmp_path / "product-schedules.json").write_text(json.dumps(ROW_MARKER))
    columns = [field for field in SCHEDULE_FIELDS if field != "message"]
    with closing(sqlite3.connect(tmp_path / "product-quotas.sqlite3")) as db, db:
        db.execute("CREATE TABLE schedules (key PRIMARY KEY, " + ", ".join(columns) + ")")
        db.execute("CREATE TABLE schedule_messages (key PRIMARY KEY, message)")
        db.execute("INSERT INTO schedules (key, name) VALUES ('key', 'daily')")
        db.execute("INSERT INTO schedule_messages VALUES ('key', 'hello')")
    opened = []
    connect = sqlite3.connect

    def recorded(*args, **kwargs):
        opened.append(connect(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(verifier.sqlite3, "connect", recorded)
    schema, schedules = verifier._schedules(tmp_path)
    assert (schema, list(schedules)) == (2, ["key"])
    assert opened, "the reader opened no connection"
    for connection in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
