"""A busy compiler pool must finish current turns and account for every waiter."""
from concurrent.futures import ThreadPoolExecutor
import threading
import time

import pytest

from agent import PiAgent, SessionStore, _TurnQueue
from runtime_client import RuntimePool


def agent_with_pool(tmp_path, size):
    return PiAgent("http://127.0.0.1:9/v1/messages", "unused",
                   SessionStore(tmp_path / "sessions"), tmp_path / "sandboxes",
                   mcp=RuntimePool(lambda: None, size=size))


def test_admit_in_arrival_order_and_release_after_failure(tmp_path):
    agent = agent_with_pool(tmp_path, 2)
    active = threading.Barrier(3)
    release = threading.Event()
    order = []

    def work(session, *args, **kwargs):
        if session.startswith("busy"):
            active.wait(5)
            assert release.wait(5)
        else:
            order.append(session)
            if session == "first":
                raise RuntimeError("model failed")
        return "ok", {}

    agent._turn_locked = work
    queue = agent._turn_queue
    with ThreadPoolExecutor(4) as threads:
        busy = [threads.submit(agent.turn, "busy" + str(i), "hi") for i in range(2)]
        active.wait(5)
        first = threads.submit(agent.turn, "first", "hi")
        wait_until_queued(queue, 1)
        second = threads.submit(agent.turn, "second", "hi")
        wait_until_queued(queue, 2)
        release.set()
        with pytest.raises(RuntimeError, match="model failed"):
            first.result(5)
        for task in [*busy, second]:
            assert task.result(5) == "ok"
    # Two slots can start work simultaneously. Both have returned even
    # though the first queued turn raised inside the admission context.
    assert sorted(order) == ["first", "second"]
    assert not queue.waiters and queue.available == 2
    assert not agent._locks


def wait_until_queued(queue, count):
    limit = time.monotonic() + 5
    while time.monotonic() < limit:
        with queue.changed:
            if len(queue.waiters) == count:
                return
        time.sleep(.001)
    pytest.fail("missing admission waiter")


def test_expired_waiter_is_removed_and_cannot_block_next_turn(tmp_path):
    agent = agent_with_pool(tmp_path, 1)
    queue = agent._turn_queue
    queue.acquire(None)
    order = []

    def work(session, *args, **kwargs):
        order.append(session)
        return "ok", {}

    def submit(session):
        result = agent.turn(session, "hi")
        return result, agent.turn_telemetry()["forge_queue_wait_ms"]

    agent._turn_locked = work
    with ThreadPoolExecutor(2) as threads:
        try:
            head = threads.submit(submit, "head")
            wait_until_queued(queue, 1)
            with pytest.raises(TimeoutError, match="compiler capacity"):
                agent.turn_with_usage("expires", "hi", deadline_monotonic=time.monotonic() + .03)
            assert agent.turn_telemetry()["forge_queue_wait_ms"] >= 25
            assert "expires" not in agent._locks
            assert agent.store.load("expires") == []
            tail = threads.submit(submit, "tail")
            wait_until_queued(queue, 2)
            assert not order
        finally:
            queue.release()
        assert head.result(5)[1] >= 25
        assert tail.result(5)[0] == "ok"
    assert order == ["head", "tail"]
    assert queue.available == 1 and not queue.waiters and not agent._locks


def test_deadline_checked_even_when_capacity_is_free():
    queue = _TurnQueue(1)
    with pytest.raises(TimeoutError, match="compiler capacity"):
        queue.acquire(time.monotonic() - 1)
    assert not queue.waiters and queue.available == 1
