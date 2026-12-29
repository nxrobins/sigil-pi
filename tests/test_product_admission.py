"""Turn admission where the product begins turns: POST /v1/chat and the
scheduler (product_service.TurnAdmission; its policy is tests/test_fair_turn_admission.py).

A turn the service has no capacity for is refused before it begins: before
the quota store reserves anything for it and before the agent is asked. A
chat turn answers 429 capacity_exhausted with a Retry-After; a scheduled turn
is held back, its entry still due, and is not looked at again until that
Retry-After has passed. An admitted turn that never begins (the quota store
refused it, the service began to drain, it waited out its deadline for its
own session) gives its admission back without charging anyone or teaching
the average; one that began leaves it, however it ended.
"""

import hashlib
import json
import random
import sqlite3
import threading
from contextlib import closing

import pytest

from product_service import (
    AuthRegistry,
    DurableQuotaStore,
    ProductService,
    SessionOperationLocks,
    TurnAdmission,
    _internal_session,
)

CHAT_TOKEN = "admission-chat-token-with-enough-entropy-for-a-test-fixture"


class Clock:
    def __init__(self):
        self.now = 500.0

    def __call__(self):
        return self.now


def _auth():
    return AuthRegistry([{
        "sha256": hashlib.sha256(CHAT_TOKEN.encode()).hexdigest(),
        "principal": "alice", "tenant": "tenant-a", "scopes": ["chat"],
        "tools": ["read_file"],
    }])


def _headers():
    return {"Authorization": f"Bearer {CHAT_TOKEN}", "X-Request-ID": "admission-0001"}


BODY = json.dumps({"session": "project", "message": "hello"}).encode()
INTERNAL = _internal_session("tenant-a", "project")


class Agent:
    manifest = {"read_file": {}}
    memory = None
    _mcp = object()

    def __init__(self, *, clock=None, takes=0.0, raises=None):
        self.calls, self.clock, self.takes, self.raises = [], clock, takes, raises

    def turn_with_usage(self, session, message, *, allowed_tools=None,
                        deadline_monotonic=None):
        self.calls.append(session)
        if self.clock is not None:
            self.clock.now += self.takes
        if self.raises is not None:
            raise self.raises
        return "answer", {"input_tokens": 2, "output_tokens": 1}

    def turn_telemetry(self):
        return {"forge_queue_wait_ms": 0.0, "tool_calls": 0, "retries": 0}


def _full(admission):
    """Every slot taken by other tenants' turns."""
    return [admission.try_enter(f"other{i}", "s")[0] for i in range(3)]


def _service(agent, admission, **kwargs):
    kwargs.setdefault("log_sink", lambda record: None)
    return ProductService(agent, _auth(), admission=admission, **kwargs)


def _leases(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT COUNT(*) FROM turn_leases").fetchone()[0]


def _requests_counted(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT COALESCE(SUM(count),0) FROM request_windows").fetchone()[0]


# ── POST /v1/chat ───────────────────────────────────────────────────────


def test_a_chat_turn_without_capacity_is_refused_before_it_begins(tmp_path):
    admission = TurnAdmission(clock=Clock(), rng=random.Random(3))
    held = _full(admission)
    quota = DurableQuotaStore(tmp_path / "quota.sqlite3")
    agent, records = Agent(), []
    service = _service(agent, admission, quota_store=quota, log_sink=records.append)

    status, headers, body = service.dispatch("POST", "/v1/chat", _headers(), BODY)

    assert status == 429, body
    assert body == {"error": {"code": "capacity_exhausted",
                              "message": "service at capacity; retry after the Retry-After delay"},
                    "request_id": "admission-0001"}
    assert 1 <= int(headers["Retry-After"]) <= 120
    assert agent.calls == []
    assert _leases(quota.path) == 0             # nothing reserved for it
    assert _requests_counted(quota.path) == 1   # but the request was counted
    assert [(r["route"], r["status"], r["failure_classification"]) for r in records
            if r.get("event") == "http_request"] == [
                ("/v1/chat", 429, "capacity_exhausted")]
    assert admission.snapshot()["in_flight"] == len(held)


def test_an_admitted_chat_turn_leaves_its_admission_with_how_long_it_ran(tmp_path):
    clock = Clock()
    admission = TurnAdmission(clock=clock, initial_turn_s=3.0)
    agent = Agent(clock=clock, takes=4.0)
    service = _service(agent, admission)

    status, _, body = service.dispatch("POST", "/v1/chat", _headers(), BODY)

    assert status == 200, body
    assert agent.calls == [INTERNAL]
    snapshot = admission.snapshot()
    assert snapshot["in_flight"] == 0
    assert snapshot["turn_seconds"] == pytest.approx(0.8 * 3.0 + 0.2 * 4.0)


def test_a_chat_turn_that_fails_still_leaves_its_admission():
    clock = Clock()
    admission = TurnAdmission(clock=clock, initial_turn_s=3.0)
    service = _service(Agent(clock=clock, takes=6.0, raises=RuntimeError("model")), admission)

    status, _, body = service.dispatch("POST", "/v1/chat", _headers(), BODY)

    assert status == 502 and body["error"]["code"] == "agent_failure"
    assert admission.snapshot()["in_flight"] == 0
    assert admission.snapshot()["turn_seconds"] == pytest.approx(0.8 * 3.0 + 0.2 * 6.0)


def test_a_chat_turn_the_quota_store_refuses_gives_its_admission_back(tmp_path):
    admission = TurnAdmission(clock=Clock(), initial_turn_s=3.0)
    quota = DurableQuotaStore(tmp_path / "quota.sqlite3", max_concurrent_turns=1)
    quota.acquire_turn("tenant-a")              # the tenant's one turn is taken
    agent = Agent()
    service = _service(agent, admission, quota_store=quota)

    status, _, body = service.dispatch("POST", "/v1/chat", _headers(), BODY)

    assert status == 429 and body["error"]["code"] == "tenant_busy"
    assert agent.calls == []
    _assert_given_back(admission)


def test_a_chat_turn_the_tenant_limit_refuses_gives_its_admission_back():
    """The same without a quota store: the in-process tenant limit."""
    entered, release = threading.Event(), threading.Event()

    class Blocking(Agent):
        def turn_with_usage(self, session, message, **kwargs):
            entered.set()
            assert release.wait(5)
            return "done", {}

    admission = TurnAdmission(clock=Clock(), initial_turn_s=3.0)
    service = _service(Blocking(), admission, max_concurrent_turns=1)
    first = threading.Thread(
        target=service.dispatch, args=("POST", "/v1/chat", _headers(), BODY))
    first.start()
    assert entered.wait(5)
    try:
        other = json.dumps({"session": "other", "message": "hello"}).encode()
        status, _, body = service.dispatch("POST", "/v1/chat", _headers(), other)
        assert status == 429 and body["error"]["code"] == "tenant_busy"
        assert admission.snapshot()["in_flight"] == 1   # only the first
    finally:
        release.set()
        first.join(5)
    assert admission.snapshot()["in_flight"] == 0


def test_busy_session_cannot_starve_another_tenant_or_reserve_quota(tmp_path):
    entered, release = threading.Event(), threading.Event()

    class Blocking(Agent):
        def turn_with_usage(self, session, message, **kwargs):
            if session == INTERNAL and not entered.is_set():
                entered.set()
                assert release.wait(5)
            return super().turn_with_usage(session, message, **kwargs)

    admission = TurnAdmission(provider_slots=1, extra_in_flight=1)
    quota = DurableQuotaStore(tmp_path / "quota.sqlite3", max_concurrent_turns=2)
    agent = Blocking()
    token_b = CHAT_TOKEN + "-b"
    auth = AuthRegistry([{
        "sha256": hashlib.sha256(token.encode()).hexdigest(),
        "principal": principal, "tenant": tenant, "scopes": ["chat"], "tools": [],
    } for token, principal, tenant in [(CHAT_TOKEN, "alice", "tenant-a"),
                                       (token_b, "bob", "tenant-b")]])
    service = ProductService(agent, auth, admission=admission, quota_store=quota,
                             log_sink=lambda record: None)

    def chat(headers):
        return service.dispatch("POST", "/v1/chat", headers, BODY)

    first = threading.Thread(target=chat, args=(_headers(),))
    first.start()
    try:
        assert entered.wait(5)
        status, headers, body = chat(_headers())
        assert status == 429 and body["error"]["code"] == "capacity_exhausted"
        assert 1 <= int(headers["Retry-After"]) <= 120
        assert {"Server-Timing", "X-Sigil-Tool-Calls", "X-Sigil-Retries"}.isdisjoint(headers)
        assert _leases(quota.path) == admission.snapshot()["in_flight"] == 1
        assert _requests_counted(quota.path) == 2
        assert chat({"Authorization": f"Bearer {token_b}"})[0] == 200
        assert agent.calls == [_internal_session("tenant-b", "project")]
    finally:
        release.set()
        first.join(5)
    assert chat(_headers())[0] == 200
    assert agent.calls[1:] == [INTERNAL, INTERNAL]
    assert _leases(quota.path) == admission.snapshot()["in_flight"] == 0


def test_a_chat_turn_refused_while_draining_gives_its_admission_back():
    admission = TurnAdmission(clock=Clock(), initial_turn_s=3.0)
    agent = Agent()
    service = _service(agent, admission)
    service.start_draining()

    status, _, body = service.dispatch("POST", "/v1/chat", _headers(), BODY)

    assert status == 503 and body["error"]["code"] == "service_draining"
    assert agent.calls == []
    _assert_given_back(admission)


def test_a_chat_turn_that_never_gets_its_session_is_not_learned_from():
    """Its wait for another turn of the same session is not provider time: a
    client sending two turns to one session at once would otherwise teach
    the average a deadline's worth, and have every tenant refused for it."""
    clock = Clock()
    admission = TurnAdmission(clock=clock, initial_turn_s=3.0)
    locks = SessionOperationLocks()
    agent = Agent()
    service = _service(agent, admission, session_locks=locks, turn_deadline_s=1)
    holding, done = threading.Event(), threading.Event()

    def hold():
        with locks.hold(INTERNAL):
            holding.set()
            done.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(5)
    try:
        status, _, body = service.dispatch("POST", "/v1/chat", _headers(), BODY)
    finally:
        done.set()
        holder.join(5)

    assert status == 504 and body["error"]["code"] == "turn_deadline_exceeded"
    assert agent.calls == []
    _assert_given_back(admission)


def _assert_given_back(admission, key=("tenant-a", INTERNAL)):
    snapshot = admission.snapshot()
    assert snapshot["in_flight"] == 0
    assert snapshot["turn_seconds"] == 3.0      # no turn that never began is learned
    assert admission._sessions[key].served == 0     # and the key is not charged one


def test_a_service_without_admission_begins_every_turn():
    """An embedding or test host that gives none: every turn is admitted."""
    agent = Agent()
    service = ProductService(agent, _auth(), log_sink=lambda record: None)
    for _ in range(5):
        status, _, _ = service.dispatch("POST", "/v1/chat", _headers(), BODY)
        assert status == 200
    assert len(agent.calls) == 5


# ── scheduled turns ─────────────────────────────────────────────────────


def test_a_scheduled_turn_without_capacity_is_held_back_until_its_retry_after(
        product_scheduler):
    admission = TurnAdmission(clock=Clock(), rng=random.Random(5))
    held = _full(admission)
    scheduler = product_scheduler(admission=admission)
    scheduler.add("daily", session="work")
    claims = []
    claim = scheduler.store.claim_due

    def claim_due(key, *args):
        claims.append(key)
        return claim(key, *args)

    scheduler.store.claim_due = claim_due
    scheduler.scheduler.tick()

    assert scheduler.agent.turns == []
    stored = scheduler.stored("daily")
    assert (stored["last_run"], stored["last_status"], "lease_owner" in stored) == (
        None, None, False)                      # held back: still due, claim given back
    assert len(claims) == 1

    scheduler.scheduler.tick()                  # its Retry-After has not passed
    assert len(claims) == 1, "a held-back entry was claimed again before its Retry-After"

    for ticket in held:
        ticket.leave()
    scheduler.clock.advance(121)
    scheduler.scheduler.tick()
    assert len(scheduler.agent.turns) == 1
    assert scheduler.stored("daily")["last_status"] == "ok"
    assert admission.snapshot()["in_flight"] == 0


def test_a_held_back_scheduled_turn_does_not_hold_up_its_tick(product_scheduler):
    """Not waited for by the tick that saw it due: it is not that tick's to
    run once admission has refused it. The tick returns at once."""
    admission = TurnAdmission(clock=Clock())
    _full(admission)
    scheduler = product_scheduler(admission=admission, interval_s=30)
    scheduler.add("daily", session="work")
    finished = threading.Event()

    def tick():
        scheduler.scheduler.tick()
        finished.set()

    thread = threading.Thread(target=tick, daemon=True)
    thread.start()
    assert finished.wait(5), "the tick waited for a turn admission had refused"
    thread.join(5)


def test_an_admitted_scheduled_turn_leaves_its_admission(product_scheduler):
    clock = Clock()
    admission = TurnAdmission(clock=clock, initial_turn_s=3.0)
    scheduler = product_scheduler(admission=admission)
    scheduler.add("daily", session="work")

    scheduler.scheduler.tick()

    assert len(scheduler.agent.turns) == 1
    assert admission.snapshot()["in_flight"] == 0
    assert admission.snapshot()["turn_seconds"] == pytest.approx(0.8 * 3.0)


def test_a_scheduled_turn_the_quota_store_refuses_gives_its_admission_back(
        product_scheduler, tmp_path):
    admission = TurnAdmission(clock=Clock(), initial_turn_s=3.0)
    quota = DurableQuotaStore(tmp_path / "quota.sqlite3", max_concurrent_turns=1)
    scheduler = product_scheduler(admission=admission, quota_store=quota)
    tenant = scheduler.principal.tenant_id
    quota.acquire_turn(tenant)                  # the tenant's one turn is taken
    scheduler.add("daily", session="work")

    scheduler.scheduler.tick()

    assert scheduler.agent.turns == []
    assert scheduler.stored("daily")["last_status"] == "failed"
    internal = _internal_session(tenant, "work")
    _assert_given_back(admission, key=(tenant, internal))


def test_a_scheduled_turn_held_back_by_a_stop_gives_its_admission_back(product_scheduler):
    admission = TurnAdmission(clock=Clock(), initial_turn_s=3.0)
    scheduler = product_scheduler(admission=admission)
    scheduler.add("daily", session="work")
    claim = scheduler.store.claim_due

    def claim_due(key, *args):
        entry = claim(key, *args)
        scheduler.scheduler.stop(timeout_s=0)   # requested as the turn is claimed
        return entry

    scheduler.store.claim_due = claim_due
    scheduler.scheduler.tick()

    assert scheduler.agent.turns == []
    tenant = scheduler.principal.tenant_id
    _assert_given_back(admission, key=(tenant, _internal_session(tenant, "work")))
