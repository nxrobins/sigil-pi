"""Provider pressure and retry accounting across concurrent sessions."""

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from types import SimpleNamespace

import pytest

from agent import PiAgent, SessionStore, _TurnQueue
from model_io import ModelIoPool
from provider_admission import ProviderWindow


@pytest.fixture
def agent(tmp_path):
    pool = ModelIoPool(lambda: None, size=4, slots=13, handshake_timeout_s=1)
    pi = PiAgent("http://127.0.0.1:9/v1/messages", "unused",
                 SessionStore(tmp_path / "sessions"), tmp_path / "sandbox",
                 http_timeout_ms=60_000, mcp=pool)
    pi._llm_src = "scripted"
    pi._sleep = lambda _: None
    return pi


def test_large_pool_staggers_cold_calls_and_opens_to_original_limit():
    window = ProviderWindow(52)
    for expected in range(8, 52):
        assert window.limit == expected
        call = window.acquire(None)
        call.succeeded = True
        window.release(call)
    assert window.limit == window.capacity == 52


def test_single_reduction_for_burst_then_recovery():
    window = ProviderWindow(8)
    wave = [window.acquire(None) for _ in range(8)]
    for call in wave:
        call.overloaded = True
        window.release(call)
        assert window.limit == 6
    # Older successes cannot undo a more recent overload.
    late = window.acquire(None)
    failed = window.acquire(None)
    failed.overloaded = True
    window.release(failed)
    late.succeeded = True
    window.release(late)
    assert window.limit == 4 and window.successes == 0
    for limit in range(4, 9):
        for _ in range(limit):
            assert window.limit == limit
            success = window.acquire(None)
            success.succeeded = True
            window.release(success)
    assert window.limit == 8 and window.active == 0


def test_retry_cannot_displace_waiter():
    window = ProviderWindow(1)
    original = window.acquire(None)
    with ThreadPoolExecutor(1) as threads:
        queued = threads.submit(window.acquire, time.monotonic() + 5)
        try:
            until = time.monotonic() + 2
            while not window.waiters and time.monotonic() < until:
                time.sleep(.001)
            assert len(window.waiters) == 1
            with window.changed:
                window.release(original)
                original = None
                assert window.acquire(None, retry=True) is None
        finally:
            if original:
                window.release(original)
        window.release(queued.result(2))
    assert window.active == 0


def test_expired_wait_is_reported_and_never_charged(agent):
    agent._provider = ProviderWindow(1)
    busy = agent._provider.acquire(None)
    agent._turn_context.deadline = time.monotonic() + .05
    agent._turn_context.token_budget = SimpleNamespace(reserve=lambda _: pytest.fail("debit"))
    agent._turn_context.token_allowance = 100
    with pytest.raises(TimeoutError, match="provider capacity"):
        agent._llm({})
    assert agent._turn_context.forge_queue_wait_ms >= 40
    assert not agent._provider.waiters
    agent._provider.release(busy)


def test_fifty_clients_cannot_triple_a_fast_outage(agent):
    # Exercise a full wave after the cold ramp.
    for _ in range(44):
        call = agent._provider.acquire(None)
        call.succeeded = True
        agent._provider.release(call)
    everyone = threading.Barrier(50, timeout=10)
    calls = []
    def fail(*args, session, **kwargs):
        calls.append(session)
        if not getattr(agent._turn_context, "retries", 0):
            everyone.wait()
        return None, "tool returned error (502)"
    agent._forge = fail

    def run(index):
        agent._turn_context.retries = 0
        with pytest.raises(RuntimeError, match="502"):
            agent._llm({}, session=str(index))
        return agent._turn_context.retries

    with ThreadPoolExecutor(50) as threads:
        retries = list(threads.map(run, range(50)))
    assert len(set(calls)) == 50
    assert len(calls) == 50 + sum(retries) == 57
    assert max(retries) <= 2
    assert not agent._provider.can_retry()
    agent._forge = lambda *args, **kwargs: ("ok", None)
    for _ in range(8):
        assert agent._llm({}) == "ok"
    assert agent._provider.can_retry()


def test_insufficient_time_for_another_slow_attempt(agent, monkeypatch):
    clock = [0.]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agent, "_now", time.monotonic)
    agent._turn_context.deadline = 120
    agent._sleep = lambda _: pytest.fail("late retry")
    def fail(*args, **kwargs):
        assert args[2]["http_timeout_ms"] == 60000
        clock[0] += 60
        return None, "tool returned error (502)"
    agent._forge = fail
    with pytest.raises(RuntimeError, match="502"):
        agent._llm({})
    assert agent._provider.limit == 6
    assert agent._provider.active == 0
    assert not getattr(agent._turn_context, "retries", 0)


def test_retry_rechecks_after_backoff_and_debits_only_on_dispatch(agent):
    window = agent._provider
    debits = []
    context = agent._turn_context
    context.token_budget = SimpleNamespace(reserve=debits.append)
    context.token_allowance = 1234
    def pause(delay):
        assert .5 <= delay <= .75 and window.active == 0
        window.credit = 0
    agent._sleep = pause
    agent._forge = lambda *args, **kwargs: (None, "tool returned error (429)")
    with pytest.raises(RuntimeError, match="429"):
        agent._llm({})
    assert debits == [1234] and not getattr(context, "retries", 0)


def test_rejected_token_debit_returns_retry_credit_and_slot(agent):
    context = agent._turn_context
    def debit(_):
        if hasattr(context, "token_attempt"):
            raise ValueError("quota")
        return 1
    context.token_budget = SimpleNamespace(reserve=debit)
    context.token_allowance = 1234
    agent._forge = lambda *args, **kwargs: (None, "tool returned error (502)")
    with pytest.raises(ValueError, match="quota"):
        agent._llm({})
    assert not getattr(context, "retries", 0)
    assert agent._provider.active == 0
    assert agent._provider.credit == agent._provider.max_credit


def test_forge_exception_releases_provider_capacity(agent):
    def broken(*args, **kwargs):
        raise OSError("compiler exited")
    agent._forge = broken
    with pytest.raises(OSError, match="compiler exited"):
        agent._llm({})
    assert agent._provider.active == 0


def test_slot_leases_use_free_then_least_recently_released_without_stealing():
    queue = _TurnQueue(4, 3)
    a = queue.acquire(None, "a")
    b = queue.acquire(None, "b")
    assert (a, b) == (0, 1)
    queue.release(a, "a")
    c = queue.acquire(None, "c")
    assert c == 2
    queue.release(b, "b")
    assert queue.acquire(None, "a") == a
    queue.release(a, "a")
    assert queue.acquire(None, "d") == b
    assert queue.acquire(None, "e") == a
    with pytest.raises(TimeoutError):
        queue.acquire(time.monotonic() + .01, "f")
    assert not queue.waiters and not queue.idle_slots
    queue.release(c, "c")
    assert queue.acquire(None, "c") == c


def test_failed_turn_releases_its_slot_and_clears_local_state(agent):
    agent._turn_queue = _TurnQueue(2, 1)
    agent._turn_context.forge_queue_wait_ms = 0
    with pytest.raises(RuntimeError, match="count failed"):
        with agent._turn_capacity(None, "a"):
            assert agent._turn_context.llama_slot == 0
            raise RuntimeError("count failed")
    assert agent._turn_context.llama_slot is None
    with agent._turn_capacity(None, "b"):
        assert agent._turn_context.llama_slot == 0


def test_short_grant_at_turn_end_does_not_reduce_shared_capacity(agent, monkeypatch):
    clock = [0.]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agent, "_now", time.monotonic)
    agent._turn_context.deadline = 3
    initial = agent._provider.limit

    def fail(*args, **kwargs):
        assert args[2]["http_timeout_ms"] == 3000
        clock[0] += 3
        return None, "tool returned error (502)"

    agent._forge = fail
    with pytest.raises(RuntimeError, match="502"):
        agent._llm({})
    assert agent._provider.limit == initial


def test_backoff_overrun_cannot_dispatch_a_late_retry(agent, monkeypatch):
    clock = [0.]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agent, "_now", time.monotonic)
    agent._turn_context.deadline = 10
    def oversleep(_):
        clock[0] = 8.

    agent._sleep = oversleep
    calls = []

    def fail(*args, **kwargs):
        calls.append(clock[0])
        clock[0] += 3
        return None, "tool returned error (502)"

    agent._forge = fail
    with pytest.raises(RuntimeError, match="502"):
        agent._llm({})
    assert calls == [0]
    assert not getattr(agent._turn_context, "retries", 0)


@pytest.mark.parametrize("code,expected", [(502, 8), (429, 6), (503, 6), (529, 6)])
def test_dedicated_slots_back_off_only_on_explicit_overload(agent, monkeypatch, code, expected):
    agent._turn_queue = _TurnQueue(52, 50)
    clock = [0.]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agent, "_now", time.monotonic)
    context = agent._turn_context
    context.forge_queue_wait_ms = 0
    context.deadline = 120
    agent._sleep = lambda _: pytest.fail("late retry")

    def fail(*args, **kwargs):
        clock[0] += 60
        return None, f"tool returned error ({code})"

    agent._forge = fail
    with agent._turn_capacity(context.deadline, "first"):
        assert context.llama_slot == 0
        with pytest.raises(RuntimeError, match=str(code)):
            agent._llm({})
    assert agent._provider.limit == expected
    assert not getattr(context, "retries", 0)
    assert agent._provider.active == 0
