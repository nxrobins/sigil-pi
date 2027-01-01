"""Exercise the actual SIGIL transport against a blocked local HTTP fixture."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

import pytest
from agent import PI_ROOT, PiAgent, SessionStore
from conftest import MCP_BIN, needs_toolchain
from product_main import build_runtime
from runtime_client import RuntimeClientTimeout, RuntimeProtocolError


@pytest.mark.parametrize("stage", ["handoff", "parse"])
@pytest.mark.parametrize("caller", [True, False])
def test_completed_io_still_obeys_the_original_deadline(monkeypatch, stage, caller):
    from model_io import ModelIoClient
    now = [10.0]
    client = ModelIoClient(None, None, None, timeout_s=5, clock=lambda: now[0])
    client._guard = threading.Lock()
    client._pending = {}
    client._broken = False
    client._send = lambda frame, deadline: True
    ticket = client._submit("sigil/forgeIO", {}, 12.0 if caller else 20.0)
    ticket.reply.set_result({"result": '{"status":"ok"}'})
    assert ticket.deadline == (12.0 if caller else 15.0)
    if stage == "handoff":
        now[0] = ticket.deadline
    else:
        loads = json.loads

        def parse(raw):
            now[0] = ticket.deadline
            return loads(raw)

        monkeypatch.setattr(json, "loads", parse)
    with pytest.raises(RuntimeClientTimeout) as expired:
        ticket.envelope()
    assert expired.value.budget_expired is caller


@pytest.fixture
def fixture(tmp_path):
    needs_toolchain()
    entered, release = threading.Event(), threading.Event()
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers["content-length"]))
            received.append((data, self.headers.get("x-key")))
            if data == b"slow":
                entered.set()
                release.wait(5)
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except BrokenPipeError:
                pass

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/v1/messages"
        try:
            with build_runtime(MCP_BIN, 10, lambda _: None, pool_size=1, io_slots=2) as pool:
                agent = PiAgent(url, "unused", SessionStore(tmp_path / "sessions"),
                                tmp_path / "sandboxes", mcp=pool, http_timeout_ms=5000)
                source = agent._compose((PI_ROOT / "tools/agent_turn.sigil").read_text(),
                                        ["http"])

                def call(which, timeout=4, on_checkout=None, **extra):
                    grants = {"http_timeout_ms": 4000, "net": ["127.0.0.1"],
                              "secret": ["key=test-" + which], **extra}
                    return pool.forge(source, input=url + "|x-key: {{secret:key}}|" + which,
                                      fuel=20000000, grants=grants, timeout_s=timeout,
                                      on_checkout=on_checkout)

                yield agent, pool, call, entered, release, received
        finally:
            release.set()
            server.shutdown()
            thread.join(5)


def test_one_compiler_completes_out_of_order_with_private_grants(fixture):
    agent, pool, call, entered, release, received = fixture
    with ThreadPoolExecutor(2) as threads:
        first = threads.submit(call, "slow")
        try:
            assert entered.wait(3)
            assert call("second")["data"]["output_text"] == "second"
            assert not first.done()
            assert agent._parse(json.dumps({"content": [{"type": "text", "text": "ok"}]})) == [
                ("text", "ok")]
            assert not first.done()
        finally:
            release.set()
        assert first.result(3)["data"]["output_text"] == "slow"
    assert received == [(b"slow", "test-slow"), (b"second", "test-second")]
    assert pool.generation == 1
    assert pool.unhealthy_replacements == 0


def test_timeout_does_not_cancel_another_request_or_replay(fixture):
    _, pool, call, entered, release, received = fixture
    assert call("warm")["status"] == "ok"
    with ThreadPoolExecutor(2) as threads:
        first = threads.submit(call, "slow")
        try:
            assert entered.wait(3)
            start = time.monotonic()
            try:
                expired = call("slow", timeout=.20)
                assert expired["status"] == "error"
            except RuntimeClientTimeout as error:
                assert error.budget_expired
            assert time.monotonic() - start < 1
            assert call("third")["data"]["output_text"] == "third"
            assert not first.done()
        finally:
            release.set()
        assert first.result(3)["data"]["output_text"] == "slow"
    assert len(received) == 4
    assert pool.generation == 1 and pool.is_healthy


def test_mixed_grants_rejected_and_connection_remains_usable(fixture):
    _, pool, call, _, _, received = fixture
    with pytest.raises(RuntimeProtocolError):
        call("bad", fs=["."])
    assert not received
    assert call("good")["data"]["output_text"] == "good"
    assert pool.generation == 1


def test_full_io_queue_expires_without_sending(fixture):
    _, pool, call, entered, release, received = fixture
    with ThreadPoolExecutor(2) as threads:
        blocked = [threads.submit(call, "slow") for _ in range(2)]
        try:
            assert entered.wait(3)
            until = time.monotonic() + 2
            while len(received) < 2 and time.monotonic() < until:
                time.sleep(.01)
            assert len(received) == 2
            waited = []
            with pytest.raises(RuntimeClientTimeout) as timeout:
                call("expired", timeout=.1, on_checkout=lambda: waited.append(True))
            assert timeout.value.budget_expired
            assert waited == [True]
        finally:
            release.set()
        assert all(f.result(3)["status"] == "ok" for f in blocked)
    assert received == [(b"slow", "test-slow")] * 2
    assert pool.generation == 1


def test_compiler_exit_fails_pending_requests_then_replaces_once(fixture):
    _, pool, call, entered, release, received = fixture
    from runtime_client import RuntimeClientError
    with ThreadPoolExecutor(2) as threads:
        blocked = [threads.submit(call, "slow") for _ in range(2)]
        try:
            assert entered.wait(3)
            until = time.monotonic() + 2
            while len(received) < 2 and time.monotonic() < until:
                time.sleep(.01)
            assert len(received) == 2
            pool._lanes[0]._client._proc.kill()
            for future in blocked:
                with pytest.raises(RuntimeClientError, match="stream lost"):
                    future.result(3)
        finally:
            release.set()
    assert call("next")["data"]["output_text"] == "next"
    assert len(received) == 3
    assert pool.generation == 2 and pool.unhealthy_replacements == 1


def test_local_work_stays_on_a_subset_and_recovers_after_failure():
    from model_io import ModelIoPool
    pool = ModelIoPool(lambda: None, size=4, slots=13, handshake_timeout_s=1)
    first, second, third, fourth = pool._lanes
    pool._idle.extend([fourth, third, second, first])
    assert pool._choose({}) is second
    pool._idle.remove(second)
    assert pool._choose({}) is first
    pool._idle.remove(first)
    # Busy local workers don't spill the warm working set onto every compiler.
    assert pool._choose({}) is None
    assert pool._choose({"grants": {"http_timeout_ms": 100}}) is fourth
    first._unrecoverable = True
    assert pool._choose({}) is third


def test_parser_waits_for_its_compiler_and_fails_over_without_blocking_tools():
    from model_io import ModelIoPool
    pool = ModelIoPool(lambda: None, size=4, slots=13, handshake_timeout_s=1)
    first, second, third, fourth = pool._lanes
    pool._idle.extend([fourth, third, second, first])
    assert pool._choose({}, parsing=True) is first
    pool._idle.remove(first)
    assert pool._choose({}, parsing=True) is None
    assert pool._choose({}) is second
    assert pool._choose({"grants": {"http_timeout_ms": 100}}) is fourth
    first._unrecoverable = True
    assert pool._choose({}, parsing=True) is second
    second._unrecoverable = True
    assert pool._choose({}, parsing=True) is third
