"""Fair turn admission: product_service.TurnAdmission, on a fake clock.

v0.5.0 began every turn it was asked for. Behind a provider that serves one
model call at a time, fifty clients' turns queued until they hit the 120 s
deadline (docs/evidence/load-measurement-0.5.0.md). TurnAdmission refuses a
turn before it begins when one more would only queue, with a Retry-After that
says when trying again is likely to succeed, and shares the turns it admits
fairly: by tenant first, then by session within the tenant.

The edge cases here are the ones the bench prototype was checked against
(its check_admission.py), each restated for the product controller, plus the
two that a simulation of the prototype found it got wrong: a tenant served
alone for a while was then refused until every newcomer had caught up, and in
the qualification's shape the Retry-After it gave the waiting clients brought
a tenant's two clients near the 60 requests/minute rate limit.
"""

import heapq
import math
import random
from types import SimpleNamespace

import pytest
from hypothesis import given, settings, strategies as st

from product_service import ConfigError, TurnAdmission


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _admission(clock, **kwargs):
    kwargs.setdefault("rng", random.Random(7))
    return TurnAdmission(clock=clock, **kwargs)


def _admit(admission, tenant, session="s"):
    ticket, retry_after = admission.try_enter(tenant, session)
    assert ticket is not None and retry_after == 0, (tenant, session, retry_after)
    return ticket


def _refused(admission, tenant, session="s"):
    ticket, retry_after = admission.try_enter(tenant, session)
    assert ticket is None, (tenant, session)
    assert type(retry_after) is int and retry_after >= 1, retry_after
    return retry_after


# ── how many turns are in flight ────────────────────────────────────────


def test_at_most_provider_slots_plus_the_extra_turns_are_in_flight():
    clock = Clock()
    admission = _admission(clock, provider_slots=2, extra_in_flight=1)
    tickets = [_admit(admission, f"t{i}") for i in range(3)]
    _refused(admission, "t3")
    assert admission.snapshot()["in_flight"] == 3

    tickets[0].leave()
    assert admission.snapshot()["in_flight"] == 2
    _admit(admission, "t3")


def test_busy_session_neither_reserves_capacity_nor_jumps_the_line_on_retry():
    clock = Clock()
    admission = _admission(clock, initial_turn_s=10, deadline_s=5)
    first = _admit(admission, "A")
    for _ in range(5):
        assert _refused(admission, "A") <= 5
    assert admission.snapshot()["waiting"] == 0
    _admit(admission, "B")
    _admit(admission, "C")
    _refused(admission, "D")
    _refused(admission, "A")
    first.leave()
    _refused(admission, "A")  # D is still owed the free slot
    _admit(admission, "D")


def test_turns_are_admitted_up_to_the_cap_however_long_turns_have_taken():
    """No latency guard: a slow average refuses nothing below the cap. The
    prototype's refused a second turn once the average passed 7.5 s, and
    then held one turn in flight while every client waited
    (test_the_provider_is_kept_busy_as_turns_grow_costlier)."""
    clock = Clock()
    admission = _admission(clock, initial_turn_s=500.0)
    for key in ("a", "b", "c"):
        _admit(admission, key)
    _refused(admission, "d")


def test_the_average_is_learned_from_admitted_turns_and_bounded_by_the_deadline():
    clock = Clock()
    admission = _admission(clock, initial_turn_s=3.0, deadline_s=120)
    ticket = _admit(admission, "a")
    clock.advance(10.0)
    ticket.leave()
    assert admission.snapshot()["turn_seconds"] == pytest.approx(0.8 * 3.0 + 0.2 * 10.0)

    ticket = _admit(admission, "a")
    clock.advance(10_000.0)
    ticket.leave()
    assert admission.snapshot()["turn_seconds"] == pytest.approx(
        0.8 * (0.8 * 3.0 + 0.2 * 10.0) + 0.2 * 120.0)


# ── fairness ────────────────────────────────────────────────────────────


def test_a_client_that_just_finished_cannot_jump_a_client_in_line():
    clock = Clock()
    admission = _admission(clock)
    first = _admit(admission, "A")
    _admit(admission, "B")
    _admit(admission, "C")
    waiting = _refused(admission, "D")          # in line for a slot
    first.leave()
    _refused(admission, "A")                    # a slot is free, but D is owed it
    clock.advance(waiting)
    _admit(admission, "D")                      # D, back when told, gets it


def test_a_key_ahead_of_the_line_is_told_the_turns_it_owes_and_is_not_in_line():
    clock = Clock()
    admission = _admission(clock)
    first = _admit(admission, "A")
    _admit(admission, "B")
    _admit(admission, "C")
    for waiter in ("D", "E", "F"):
        _refused(admission, waiter)
    clock.advance(3.0)
    first.leave()
    snapshot = admission.snapshot()
    owed = 3                                    # one turn to each of D, E and F
    expected = math.ceil(owed * snapshot["turn_seconds"] / snapshot["in_flight"])
    assert _refused(admission, "A") == expected
    assert admission.snapshot()["line"] == 3    # A did not join it


def test_an_ahead_keys_retry_after_never_exceeds_the_turn_deadline():
    clock = Clock()
    admission = _admission(clock, deadline_s=120)
    lead = _admit(admission, "lead")
    _admit(admission, "x")
    _admit(admission, "y")
    for i in range(500):
        _refused(admission, f"wait{i}")
    lead.leave()
    assert _refused(admission, "lead") == 120


def test_a_key_in_line_that_never_returns_stops_holding_others_back():
    clock = Clock()
    admission = _admission(clock)
    first = _admit(admission, "A")
    _admit(admission, "B")
    _admit(admission, "C")
    waiting = _refused(admission, "D")
    first.leave()
    _refused(admission, "A")                    # D is still due back
    clock.advance(waiting + TurnAdmission.RETURN_GRACE_S + 0.001)
    _admit(admission, "A")                      # D is presumed gone


def test_a_key_new_to_a_busy_service_starts_level_with_the_line():
    """Not owed every turn the line had before it came, and not making the
    line wait for turns it was never there for."""
    clock = Clock()
    admission = _admission(clock)
    for _ in range(5):
        for ticket in [_admit(admission, "A"), _admit(admission, "B")]:
            ticket.leave()
    full = [_admit(admission, key) for key in ("X", "Y", "Z")]
    _refused(admission, "A")                    # in line, 5 turns each
    _refused(admission, "B")
    full[0].leave()
    _admit(admission, "N").leave()              # a free slot and nobody owed
    full[1].leave()
    _refused(admission, "N")                    # level with A and B, then served once
    _admit(admission, "A")                      # so it gives way to the line


def test_a_key_that_left_ahead_of_the_line_is_not_forgiven_its_lead():
    """Being away only lifts a key to where the line stands. Lowered to it,
    a key that left while ahead of a key in line would come back level and
    take a second turn before that key had its first."""
    clock = Clock()
    admission = _admission(clock)
    _admit(admission, "H1")                     # two long turns hold two slots
    _admit(admission, "H2")
    ahead = _admit(admission, "A")
    behind = _refused(admission, "B")           # contention begins: A 1, B 0
    ahead.leave()
    owes = _refused(admission, "A")             # ahead of B, so not in line
    third = _admit(admission, "W")              # level with B: the slot is W's
    away = clock.now + owes + TurnAdmission.RETURN_GRACE_S
    while clock.now <= away:                    # B stays in line, still with none
        clock.advance(behind)
        behind = _refused(admission, "B")
    third.leave()
    _refused(admission, "A")                    # away, and still ahead of B
    clock.advance(behind)
    _admit(admission, "B")


def test_a_key_new_to_a_contended_service_gives_way_to_a_key_owed_turns():
    """Where the line stands is the highest its lowest count has been while
    contention lasts, not its lowest count now. A key still present whose turn
    ran while the line took theirs is behind the line and owed turns by every
    key level with it, a newcomer included. Started level with that key
    instead, the newcomer would take the turn it is owed."""
    clock = Clock()
    admission = _admission(clock)
    owed = _admit(admission, "P")               # P's turn runs while the line moves
    _admit(admission, "H")
    turn = _admit(admission, "X")
    _refused(admission, "A")                    # contention begins: P, H, X 1, A 0
    for leaving, arriving in (("X", "A"), ("A", "X"), ("X", "A")):
        turn.leave()
        turn = _admit(admission, arriving)
        _refused(admission, leaving)
    turn.leave()                                # A 2 in flight leaves, X 2 in line
    newcomer = _admit(admission, "Y")           # starts at the line's 2
    owed.leave()                                # P's turn ends at 1
    _admit(admission, "X")                      # the slot is taken first
    _refused(admission, "P")                    # P, behind the line, waits in it
    newcomer.leave()
    _refused(admission, "N")                    # a free slot, but P is owed it
    _admit(admission, "P")


def test_turns_a_key_took_while_nobody_waited_do_not_hold_it_back_later():
    """The prototype's line started where its lowest count was, so a tenant
    served alone for a while was ahead of every newcomer by every turn it had
    taken, and was refused until each had caught up: in a modelled hour where
    48 clients joined two after 15 minutes, the two early clients completed
    one turn in the last 45. Contention now starts everyone level."""
    clock = Clock()
    admission = _admission(clock)
    for _ in range(100):
        ticket = _admit(admission, "early")
        clock.advance(3.0)
        ticket.leave()
    newcomers = [_admit(admission, f"new{i}") for i in range(3)]
    _refused(admission, "late1")                # contention begins
    _refused(admission, "late2")
    newcomers[0].leave()
    _admit(admission, "early")                  # level with the line, not 100 ahead
    newcomers[1].leave()
    _refused(admission, "early")                # and now one ahead of it
    _admit(admission, "late1")


def test_a_tenant_alone_for_a_while_is_not_starved_when_others_arrive():
    """The same at the session level: while one tenant was alone, its
    tool-using session finished half the turns its other session did, as it
    asked for half as many. That was no debt, but kept, it was one when the
    others arrived: the faster session then waited for the slower to take
    every one of those turns (3 successes in the last 45 minutes, modelled)."""
    clock = Clock()
    admission = _admission(clock)
    early = [("early", "a"), ("early", "b")]
    late = [(f"tenant{t:02d}", session) for t in range(24) for session in ("a", "b")]
    successes = _drive(admission, clock, early + late, duration=3000,
                       joins=dict.fromkeys(late, 600.0), count_from=660.0,
                       calls={("early", "b"): 2}).successes
    others = sorted(successes[client] for client in late)
    assert others[0] >= 10, others
    for client in early:
        assert successes[client] >= others[0] - 2, (client, successes[client], others)


def test_a_session_ahead_of_its_own_tenants_session_in_line_gives_way():
    clock = Clock()
    admission = _admission(clock)
    own = _admit(admission, "T", "a")
    _admit(admission, "U", "x")
    _admit(admission, "V", "y")
    waiting = _refused(admission, "T", "b")
    own.leave()
    _refused(admission, "T", "a")               # T's other session is owed the turn
    clock.advance(waiting)
    _admit(admission, "T", "b")


class ModelProvider:
    """One model call at a time, first come first served: local Inkling as
    measured (provider_slots 1). A turn spends `overhead` seconds away from
    the provider, half before its first model call and half after its last,
    and a tool-using turn `between` seconds running its tool between calls,
    while other turns' calls may use the provider."""

    def __init__(self, rng, service=(1.5, 2.5), overhead=1.0, between=0.0):
        self.rng, self.service, self.overhead, self.between = rng, service, overhead, between


def _drive(admission, clock, clients, duration, seed=0, gap=(0.01, 0.05),
           joins=None, count_from=0.0, calls=None, provider=None, grow=0.0):
    """Clients that honour Retry-After and ask again at once after each turn,
    each from its `joins` offset (default 0). A client in `calls` makes that
    many model calls a turn (a tool-using turn), else one; each call costs
    1 + `grow` times as much at the end of the run as at its start, as
    session history made the measured hour's turns costlier.

    Returns, as attributes: each client's turns completed after `count_from`
    (`successes`); each tenant's busiest minute, counted the way the rate
    limit counts, every request refused or not (`busiest_minute`); and over
    the time from `count_from` to the end, the fraction the provider was
    busy (`provider_busy`) and the mean number of turns in flight (`in_flight`)."""
    rng = random.Random(seed)
    provider = provider or ModelProvider(rng)
    joins, calls = joins or {}, calls or {}
    events, sequence = [], 0
    successes = dict.fromkeys(clients, 0)
    requests = {}
    start = clock.now
    end, measured_from = start + duration, start + count_from
    flying, area, last = 0, 0.0, measured_from
    busy, serving, queue = 0.0, None, []        # the provider: busy time, its call, its queue

    def at(when, kind, client, turn=None):
        nonlocal sequence
        sequence += 1
        heapq.heappush(events, (when, sequence, kind, client, turn))

    def flight(when, change):
        nonlocal flying, area, last
        if when > measured_from:
            area += flying * (when - max(last, measured_from))
            last = when
        flying += change

    def call(when, client, turn):
        nonlocal serving
        serving = (when, when + turn["scale"] * provider.rng.uniform(*provider.service))
        at(serving[1], "called", client, turn)

    for client in clients:
        at(start + joins.get(client, 0.0) + rng.uniform(0, 0.5), "ask", client)
    while events:
        when, _, kind, client, turn = heapq.heappop(events)
        if when > end:
            break
        clock.now = when
        if kind == "ask":
            window = (client[0], int((when - start) // 60))
            requests[window] = requests.get(window, 0) + 1
            ticket, retry_after = admission.try_enter(*client)
            if ticket is None:
                at(when + retry_after, "ask", client)
                continue
            flight(when, +1)
            turn = {"ticket": ticket, "calls": calls.get(client, 1),
                    "scale": 1.0 + grow * (when - start) / duration}
            at(when + provider.overhead / 2, "ready", client, turn)
        elif kind == "ready":                   # the turn's next model call
            if serving is None:
                call(when, client, turn)
            else:
                queue.append((client, turn))
        elif kind == "called":
            begun, _ = serving
            busy += max(0.0, when - max(begun, measured_from))
            serving = None
            turn["calls"] -= 1
            if turn["calls"]:
                at(when + provider.between, "ready", client, turn)
            else:
                at(when + provider.overhead / 2, "done", client, turn)
            if queue:
                call(when, *queue.pop(0))
        else:
            turn["ticket"].leave()
            flight(when, -1)
            if when >= measured_from:
                successes[client] += 1
            at(when + rng.uniform(*gap), "ask", client)
    flight(end, 0)
    if serving is not None:
        busy += max(0.0, end - max(serving[0], measured_from))
    window = end - measured_from
    return SimpleNamespace(successes=successes, busiest_minute=max(requests.values()),
                           provider_busy=busy / window, in_flight=area / window)


def test_a_tenant_with_more_sessions_does_not_get_more_turns():
    clock = Clock()
    admission = _admission(clock)
    clients = [("big", f"s{i}") for i in range(6)] + [(f"small{i}", "s") for i in range(5)]
    successes = _drive(admission, clock, clients, duration=1800).successes
    tenants = {}
    for (tenant, _), count in successes.items():
        tenants[tenant] = tenants.get(tenant, 0) + count
    smalls = [tenants[f"small{i}"] for i in range(5)]
    assert min(smalls) > 50, tenants
    # Keyed by session, "big" would have taken 6 of every 11 turns.
    assert min(smalls) - 2 <= tenants["big"] <= max(smalls) + 2, tenants
    big = [successes[("big", f"s{i}")] for i in range(6)]
    assert max(big) - min(big) <= 2, big


@pytest.mark.parametrize("seed", range(3))
def test_honest_retry_after_keeps_a_tenant_well_under_its_rate_limit(seed):
    """The qualification's shape: 25 tenants, two clients each, behind one
    serial provider. Every request counts against the tenant's 60 per minute,
    refusals included. The prototype told every client in line to come back
    within about one slot's time, and a tenant's two clients reached 54 to 58
    requests in their busiest minute; the line is now spread over its length,
    so the line as a whole returns about LINE_RETURNS_PER_SLOT times per slot."""
    clock = Clock()
    admission = _admission(clock, rng=random.Random(seed))
    clients = [(f"tenant{t:02d}", session) for t in range(25) for session in ("a", "b")]
    run = _drive(admission, clock, clients, duration=1200, seed=seed)
    successes, busiest_minute = run.successes, run.busiest_minute
    assert busiest_minute <= 40, busiest_minute
    counts = list(successes.values())
    assert min(counts) >= 1 and max(counts) - min(counts) <= 2, counts


def test_the_provider_is_kept_busy_as_turns_grow_costlier():
    """THE BUG this replaces. The prototype also refused a turn once one more
    was expected, by Little's law on the average turn, to exceed 15 s: twice
    the average with one turn in flight. As session history grew, turns got
    slower with no queueing at all, the average passed 7.5 s, and once one
    turn was in flight there was never a second. In the measured hour the
    mean in flight fell from 3.0 to 1.4 and the provider idled about half the
    last half hour, while every client waited. Turns here grow 2.5 times as
    costly over half an hour and spend as long away from the provider as at
    it, as the measured ones did: the provider stays busy while clients
    wait, and the turns in flight stay at the cap."""
    clock = Clock()
    admission = _admission(clock)
    clients = [(f"tenant{t:02d}", session) for t in range(25) for session in ("a", "b")]
    provider = ModelProvider(random.Random(4), service=(1.0, 1.6), overhead=3.0, between=2.0)
    run = _drive(admission, clock, clients, duration=1800, count_from=900.0,
                 calls={client: 2 for client in clients if client[1] == "b"},
                 provider=provider, grow=1.5)
    assert run.provider_busy >= 0.95, run.provider_busy
    assert run.in_flight >= 2.7, run.in_flight
    counts = list(run.successes.values())
    assert min(counts) >= 1 and max(counts) - min(counts) <= 2, counts


def test_retry_after_in_line_is_spread_over_the_line():
    clock = Clock()
    admission = _admission(clock, initial_turn_s=3.0)
    for key in ("x", "y", "z"):
        _admit(admission, key)
    per_turn = 3.0 / 3
    retries = []
    for position in range(1, 81):
        retry_after = _refused(admission, f"wait{position}")
        bound = 2 * max(1, math.ceil(
            per_turn * max(1.0, position / TurnAdmission.LINE_RETURNS_PER_SLOT)))
        assert retry_after <= bound, (position, retry_after, bound)
        retries.append(retry_after)
    # One slot's time (the prototype's rule) would have kept every one at 1 or 2.
    assert sum(retries[40:]) / 40 > 4, retries


def test_retry_after_in_line_never_exceeds_the_turn_deadline():
    clock = Clock()
    admission = _admission(clock, initial_turn_s=60.0, deadline_s=90)
    for key in ("x", "y", "z"):
        _admit(admission, key)
    assert max(_refused(admission, f"wait{i}") for i in range(1000)) <= 90


# ── turns that never begin ──────────────────────────────────────────────


def test_a_cancelled_turn_returns_its_slot_and_charges_no_one():
    clock = Clock()
    admission = _admission(clock, initial_turn_s=3.0)
    ticket = _admit(admission, "A")
    clock.advance(5.0)
    _refused(admission, "A")
    ticket.cancel()
    assert admission.snapshot()["in_flight"] == 0
    assert admission.snapshot()["turn_seconds"] == 3.0      # no 0 s or 5 s turn learned
    ticket.leave()                                          # exactly once: no effect
    ticket.cancel()
    assert admission.snapshot()["in_flight"] == 0
    assert admission.snapshot()["turn_seconds"] == 3.0

    # Not charged: A is not ahead of a key that joins the line after it.
    full = [_admit(admission, key) for key in ("X", "Y", "Z")]
    _refused(admission, "B")
    full[0].leave()
    _admit(admission, "A")


def test_a_turn_that_ran_leaves_exactly_once():
    clock = Clock()
    admission = _admission(clock, initial_turn_s=3.0)
    ticket = _admit(admission, "A")
    clock.advance(8.0)
    ticket.leave()
    learned = admission.snapshot()["turn_seconds"]
    ticket.leave()
    ticket.cancel()
    assert admission.snapshot()["in_flight"] == 0
    assert admission.snapshot()["turn_seconds"] == learned


# ── what it keeps ───────────────────────────────────────────────────────


def test_what_it_keeps_per_key_stays_bounded_as_sessions_come_and_go():
    clock = Clock()
    admission = _admission(clock, deadline_s=120)
    for i in range(5000):
        _admit(admission, f"tenant{i % 50}", f"session{i}").leave()
        clock.advance(1.0)
    snapshot = admission.snapshot()
    # A key not heard from for longer than the longest wait it could have
    # been told, plus the grace, is forgotten: about 125 live keys here.
    horizon = 120 + TurnAdmission.RETURN_GRACE_S
    assert snapshot["sessions"] <= 2 * (horizon + 1) + 64, snapshot
    assert snapshot["tenants"] <= 50, snapshot


def test_a_key_that_is_forgotten_starts_level_when_it_returns():
    clock = Clock()
    admission = _admission(clock, deadline_s=120)
    for _ in range(10):
        _admit(admission, "gone").leave()
    clock.advance(10_000.0)
    for i in range(200):                        # enough churn to prune
        _admit(admission, f"t{i}").leave()
    assert admission.snapshot()["sessions"] == 200      # "gone" pruned, the present kept
    full = [_admit(admission, key) for key in ("X", "Y", "Z")]
    _refused(admission, "waiter")
    full[0].leave()
    _admit(admission, "gone")                   # level with the line: admitted


# ── configuration ───────────────────────────────────────────────────────


@pytest.mark.parametrize("setting, value", [
    ("provider_slots", 0), ("provider_slots", True), ("provider_slots", 1.5),
    ("extra_in_flight", 0), ("extra_in_flight", -1),
    ("deadline_s", 0), ("deadline_s", True),
])
def test_settings_that_cannot_admit_a_turn_are_refused(setting, value):
    with pytest.raises(ConfigError, match=setting):
        TurnAdmission(**{setting: value})


def test_the_defaults_are_the_measured_design():
    admission = TurnAdmission()
    assert (admission.provider_slots, admission.extra_in_flight,
            admission.deadline_s) == (1, 2, 120)


# ── properties ──────────────────────────────────────────────────────────


KEYS = [(tenant, session) for tenant in "ABC" for session in "xy"]

_operation = st.one_of(
    st.tuples(st.just("enter"), st.sampled_from(KEYS)),
    st.tuples(st.just("leave"), st.integers(0, 40)),
    st.tuples(st.just("cancel"), st.integers(0, 40)),
    st.tuples(st.just("wait"), st.floats(0.0, 200.0)),
)


@settings(max_examples=300, deadline=None)
@given(st.lists(_operation, max_size=80))
def test_in_flight_is_the_count_of_outstanding_turns_and_an_idle_service_admits(ops):
    clock = Clock()
    admission = _admission(clock)
    outstanding = []
    for op, arg in ops:
        if op == "enter":
            idle = not outstanding and admission.snapshot()["waiting"] == 0
            ticket, retry_after = admission.try_enter(*arg)
            if idle:
                assert ticket is not None, "an idle service with nobody in line refused"
            if ticket is None:
                assert 1 <= retry_after <= admission.deadline_s
            else:
                assert all(previous.key != arg for previous in outstanding)
                outstanding.append(ticket)
        elif op in ("leave", "cancel") and outstanding:
            ticket = outstanding.pop(arg % len(outstanding))
            getattr(ticket, op)()
        elif op == "wait":
            clock.advance(arg)
        assert admission.snapshot()["in_flight"] == len(outstanding)
