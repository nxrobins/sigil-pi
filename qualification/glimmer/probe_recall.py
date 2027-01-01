"""Exercise exact, ambiguous and updated references in interleaved sessions.

Use only on a separate diagnostic server. Generate no report containing
transcripts, identifiers, credentials or model output.
"""
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from agent import AuditLog, PiAgent, SessionStore, verify_audit_dir
import glimmer_tools
from product_main import build_runtime
from product_service import DurableQuotaStore
import toolchain


def cases(session):
    def identifier(which):
        return "ORDER-" + hashlib.sha256(f"sample {session} {which}".encode()).hexdigest()[:32]

    a, b, c = map(identifier, range(3))
    yield "setup", (f"Keep these two order numbers for later. North is {a}. South is {b}. "
                    "Do not use any tool. Reply only READY."), "READY", 0
    yield "first", "Without using tools, return just the South order number.", b, 0
    yield "tool", ("Use list_dir once with path '.', then reply with only the North "
                   "order number from the first message."), a, 1
    yield "repeat", "Without using tools, return just the South order number.", b, 0
    yield "change", (f"Replace the South order number with {c}. Leave North alone. "
                     "Reply only UPDATED without tools."), "UPDATED", 0
    yield "updated", "Without using tools, return just the South order number.", c, 0
    yield "original", "Reply with the original South order number only. No tools.", b, 0
    yield "unrelated", "What is seven plus three? Reply in digits without tools.", "10", 0


def probe(tmp, pool):
    quota = DurableQuotaStore(tmp / "quota.sqlite3", tokens_per_day=10_000_000,
                              token_reservation_per_turn=1_000_000,
                              storage_bytes_per_tenant=1024**3, storage_reservation_per_turn=16*1024**2,
                              audit_bytes_per_tenant=256*1024**2, audit_reservation_per_turn=1024**2)
    audit_key = bytes(range(32))
    audit_dir = tmp / "audit"
    agent = PiAgent("http://127.0.0.1:18082/v1/messages", "local-diagnostic",
                    SessionStore(tmp / "sessions"), tmp / "sandbox", model=glimmer_tools.MODEL,
                    audit=AuditLog(audit_dir, key=audit_key, strict=True),
                    mcp=pool, thinking="disabled", max_tokens=16000,
                    http_timeout_ms=60000, llm_retries=2, llama_slots=50)
    rows = []
    sessions = ["north", "south"]
    for pair in zip(*(cases(s) for s in sessions), strict=True):
        for session, (name, text, expected, calls) in zip(sessions, pair, strict=True):
            lease = quota.acquire_turn(session, session_id=session, incremental_tokens=True)
            start = time.monotonic()
            try:
                budget = lease.token_budget(1_000_000)
                reply, usage = agent.turn_with_usage(
                    session, text, allowed_tools={"list_dir"}, deadline_monotonic=start+120,
                    token_budget=budget)
                stats = agent.turn_telemetry()
                rows.append(dict(case=name, exact=reply == expected, calls=stats["tool_calls"],
                                 tools_ok=stats["tool_calls"] == calls,
                                 metered=budget.spent == sum(usage.values()),
                                 seconds=round(time.monotonic()-start, 3), **usage))
            finally:
                lease.release()
    audit = Counter(json.loads(line)["kind"] for file in audit_dir.glob("*.jsonl")
                    for line in file.read_text().splitlines())
    return dict(rows=rows, forges=audit, audit_ok=verify_audit_dir(audit_dir, key=audit_key)["ok"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, build_runtime(
            toolchain.resolve().forge_bin, 90, toolchain.verify_binary, pool_size=4, io_slots=13) as pool:
        result = probe(Path(tmp), pool)
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["audit_ok"] and result["forges"] == {
        "token_count": 18, "llm": 18, "parse": 36, "tool:list_dir": 2}
        and all(r["exact"] and r["tools_ok"] and r["metered"] for r in result["rows"]) else 1)
