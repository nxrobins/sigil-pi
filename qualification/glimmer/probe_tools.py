"""Paired local generation diagnostic, separate from the capacity run.

Uses the same SIGIL guest and Messages endpoint in both modes. Checks the
first decision only. Does not dispatch a tool, read user state, log model
output or make requests to a configurable remote host.
"""

import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from agent import MAX_SYSTEM_BYTES, PiAgent, SessionStore
import glimmer_tools
from product_main import build_runtime
import toolchain


def measure(agent, slot, prompt, expected, compact):
    payload = agent._request([{"role": "user", "content": prompt}], 16000,
                             tools=agent.tool_specs({"list_dir"}))
    fields = glimmer_tools.prepare(
        payload, slot, max_history_bytes=agent.max_history_bytes,
        max_system_bytes=MAX_SYSTEM_BYTES) if compact else None
    if compact and not fields:
        raise ValueError("compact protocol unavailable")
    payload["id_slot"] = slot
    count = agent._count_input_tokens(payload, "probe")
    start = time.monotonic()
    blocks = agent._reply(payload, "probe")
    seconds = time.monotonic() - start
    if compact:
        blocks = glimmer_tools.unpack(blocks, fields)
    calls = [b[2:] for b in blocks if b[0] == "tool_use"]
    if expected is None:
        correct = not calls and [b[1] for b in blocks if b[0] == "text"] == ["OK"]
    else:
        correct = calls == [("list_dir", {"path": expected})]
    usage, = [b[1:] for b in blocks if b[0] == "usage"]
    return dict(compact=compact, slot=slot, expected="reply" if expected is None else "tool",
                correct=correct, preflight=count, input_tokens=usage[0], output_tokens=usage[1],
                generation_and_parse_seconds=round(seconds, 3))


def main():
    cases = [
        ("Use list_dir exactly once with path '.', then reply with exactly TOOL_OK.", "."),
        ("Please list the entries in the docs directory.", "docs"),
        ("Show me the contents of the directory files/data.", "files/data"),
        ("Do not use a tool. Reply with exactly OK.", None),
    ]
    rows = []
    with tempfile.TemporaryDirectory() as tmp, build_runtime(
            toolchain.resolve().forge_bin, 90, toolchain.verify_binary, pool_size=1, io_slots=2) as pool:
        agent = PiAgent("http://127.0.0.1:18082/v1/messages", "local-qualification",
                        SessionStore(Path(tmp)/"sessions"), Path(tmp)/"sandbox",
                        model=glimmer_tools.MODEL, mcp=pool, thinking="disabled",
                        max_tokens=16000, http_timeout_ms=60000, llm_retries=2)
        for i, (prompt, target) in enumerate(cases):
            for j in range(2):
                rows.append(measure(agent, 2*i+j, prompt, target, (i+j) % 2 == 1))
    print(json.dumps(rows, indent=2))
    return 0 if all(r["correct"] and r["preflight"] == r["input_tokens"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
