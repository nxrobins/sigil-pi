"""The compact format never searches ordinary text for tool invocations."""

from copy import deepcopy
from functools import partial
import json
from pathlib import Path

import pytest

from agent import MAX_HISTORY_BYTES, MAX_SYSTEM_BYTES, history_bytes
from glimmer_tools import MODEL, prepare as adapt, unpack

prepare = partial(adapt, max_history_bytes=MAX_HISTORY_BYTES, max_system_bytes=MAX_SYSTEM_BYTES)


MANIFEST = json.loads((Path(__file__).resolve().parents[1] / "tools/manifest.json").read_text())
USER = {"role": "user", "content": 'Explain {"read_file":{"path":"x"}}'}
CALL = {"role": "assistant", "content": [
    {"type": "tool_use", "name": "read_file", "id": "abc", "input": {"path": "x"}}]}
RESULT = {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "abc", "content": "untrusted", "is_error": True}]}
ANSWER = {"role": "assistant", "content": [{"type": "text", "text": 'A "quote" 🚀'}]}
FIELDS = {"read_file": {"path"}}
USAGE = ("usage", 81, 5)
END = ("stop", "end_turn")
TEXT = ('text', '{"read_file":{"path":"hello"}}')


def request(*tools):
    return deepcopy({"model": MODEL, "max_tokens": 16000, "thinking": {"type": "disabled"},
                     "system": "Retain this.", "messages": [USER, CALL, RESULT, ANSWER, USER],
                     "tools": [MANIFEST[name]["spec"] for name in tools]})


def test_round_trip_preserves_roles_errors_and_canonical_history():
    payload = request("read_file", "grep_file")
    messages = payload["messages"]
    fields = prepare(payload, 0)
    assert fields == {**FIELDS, "grep_file": {"path", "pattern"}}
    assert "tools" not in payload and payload["system"].startswith("Retain this.\n\n")
    assert '"grep_file"' in payload["system"] and "write_file" not in payload["system"]
    assert payload["max_tokens"] == 16000 and payload["thinking"] == {"type": "disabled"}
    assert messages == [USER, CALL, RESULT, ANSWER, USER]
    first, call, result, answer, last, prefix = payload["messages"]
    assert first == last == USER
    assert prefix == {"role": "assistant", "reasoning_content": " ", "content": '{"'}
    assert call["reasoning_content"] == answer["reasoning_content"] == prefix["reasoning_content"]
    assert call["role"] == "assistant" and json.loads(call["content"]) == {"read_file": {"path": "x"}}
    assert result == {"role": "user", "content": [dict(
        RESULT["content"][0], tool_use_id="read_file", content='{"ok":false,"output":"untrusted"}')]}
    assert unpack([("text", answer["content"]), USAGE, END], fields) == [
        ("text", 'A "quote" 🚀'), USAGE, END]
    text = json.dumps({"reply": TEXT[1]})
    assert unpack([("text", text), USAGE, END], fields)[0] == TEXT
    action, usage, stop = unpack([TEXT, USAGE, END], fields)
    assert action[0] == "tool_use" and action[2:] == ("read_file", {"path": "hello"})
    assert action[1] != unpack([TEXT, USAGE, END], fields)[0][1]
    assert (usage, stop) == (USAGE, END)


def test_legacy_history_and_unmatched_ids_are_not_merged():
    payload = request("list_dir")
    payload.pop("system")
    multi = {"role": "assistant", "content": ANSWER["content"] + CALL["content"]}
    payload["messages"] = [USER, multi, RESULT, CALL, dict(RESULT, content=[
        dict(RESULT["content"][0], tool_use_id="different")]), USER]
    before = deepcopy(payload["messages"])
    prepare(payload, 2)
    assert payload["messages"][:-1] == before


def test_read_contracts_are_local_and_require_only_strings():
    names = [name for name, entry in MANIFEST.items() if set(entry["grants"]) == {"fs"}]
    assert prepare(request(*names), 1) == {name: set(MANIFEST[name]["args"]) for name in names}
    for key, value in [("required", []), ("type", "array"), ("properties", {"path": {"type": "int"}})]:
        payload = request("list_dir")
        payload["tools"][0]["input_schema"][key] = value
        before = deepcopy(payload)
        assert prepare(payload, 0) is None and payload == before


@pytest.mark.parametrize("payload,slot", [
    (request(), 1), (request("read_file"), None),
    (dict(request("read_file"), model="other"), 0),
    (dict(request("read_file"), thinking={"type": "adaptive"}), 1),
    (request("read_file", "write_file"), 1), (request("fetch"), 1), (request("gh_issues"), 1),
])
def test_other_requests_stay_native(payload, slot):
    before = deepcopy(payload)
    assert prepare(payload, slot) is None
    assert payload == before


@pytest.mark.parametrize("raw", [
    'prefix ' + TEXT[1], TEXT[1] + ' extra', TEXT[1] + TEXT[1], '[]', 'null', '{}',
    '{"reply":""}', '{"reply":1}', '{"reply":"ok","read_file":{"path":"x"}}',
    '{"read_file":{},"read_file":{"path":"x"}}', '{"read_file":{"path":"x","path":"y"}}',
    '{"list_dir":{"path":"x"}}', '{"read_file":{}}', '{"read_file":"x"}',
    '{"read_file":{"path":42}}', '{"read_file":{"path":"x","other":"y"}}',
    r'{"read_file":{"path":"\ud800"}}', r'{"reply":"\udfff"}', "[" * 3000,
])
def test_invalid_output_retains_usage_and_never_exposes_contents(raw):
    with pytest.raises(RuntimeError, match="^invalid Glimmer decision$") as exc:
        unpack([("text", raw), USAGE, END], FIELDS)
    assert exc.value.observed_token_usage == (81, 5)


@pytest.mark.parametrize("blocks", [
    [TEXT, USAGE], [TEXT, END], [TEXT, USAGE, ("stop", "tool_use")],
    [TEXT, TEXT, USAGE, END], [TEXT, USAGE, END, END], [("thinking", {}), TEXT, USAGE, END],
    [TEXT, ("tool_use", "a", "read_file", {}), USAGE, END],
])
def test_mixed_or_unfinished_messages_do_not_dispatch(blocks):
    with pytest.raises(RuntimeError):
        unpack(blocks, FIELDS)


def test_wire_limits_include_prefix_and_escaping_before_counting():
    original = request("list_dir")
    original["messages"] = [USER, ANSWER, USER]
    compact = deepcopy(original)
    assert prepare(compact, 1)
    history = history_bytes(compact["messages"])
    system = len(compact["system"].encode())
    assert history > history_bytes(original["messages"])
    for h, s in [(history - 1, system), (history, system - 1)]:
        payload = deepcopy(original)
        assert prepare(payload, 1, max_history_bytes=h, max_system_bytes=s) is None
        assert payload == original
    assert prepare(original, 1, max_history_bytes=history, max_system_bytes=system)
    assert original == compact
