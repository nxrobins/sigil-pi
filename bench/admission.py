"""Turn admission for the capacity prototype. BENCHMARK ONLY.

The service calls try_enter() once per chat turn, after authentication and
before the turn begins (so a refusal is the API's retry-safe 429: "rejected
before the requested operation begins"). An admitted turn calls leave() exactly
once when it ends, however it ends, with how long it ran.

What the controller can see:
  key                   who is asking: (tenant, session), which is one load
                        client in the 50-client run; None asks without fairness
  self.in_flight        turns admitted and not yet finished
  self.turn_seconds     EWMA of finished admitted turns' durations (seconds)
  self.deadline_s       the hard per-turn deadline (120 s in v0.5.0)
  self.provider_slots   how many model calls the provider truly serves at once
                        (measured: 1 for local Inkling, whatever the setting)

What it decides: admit now, or refuse with a Retry-After (whole seconds, >= 1)
telling the client when trying again is likely to succeed.

Fairness. A key refused for want of a free slot is in line until it is due
back. No key is admitted while it is more than FAIR_SLACK turns ahead of a key
in line; it is told to come back about when the line will have caught up.
Without this, a client that has just finished asks again within milliseconds
while the refused sleep, and in a modelled 50-client hour up to 15 clients
missed the 26-success floor. Keyed by session, a tenant with more sessions
gets more turns: a product would share by tenant first.
"""
import math
import random
import threading
import time


class AdmissionController:
    # Turns beyond one per provider slot only queue at the provider; this many
    # more cover the time each turn spends away from it (compile, tools, I/O).
    # Modelled: +1 loses a sixth of throughput once that time reaches 2 s; +2
    # holds the ceiling for about 1 s more latency.
    EXTRA_IN_FLIGHT = 2
    # Refuse a turn whose expected latency exceeds this: well under the 120 s
    # deadline, so one slow turn's variance cannot reach it.
    LATENCY_BUDGET_S = 15.0
    # A key may be admitted while at most this many turns ahead of every key
    # in line. 0 is strict round-robin.
    FAIR_SLACK = 0
    # A key in line that has not come back this long after it was due is
    # presumed gone, and stops holding others back.
    RETURN_GRACE_S = 5.0

    def __init__(self, *, deadline_s=120.0, provider_slots=1, initial_turn_s=3.0,
                 clock=time.monotonic):
        self._lock = threading.Lock()
        self._jitter = random.Random()
        self._clock = clock
        self._served = {}  # key -> turns admitted
        self._line = {}    # key -> when that key, refused for want of a slot, is due back
        self._floor = 0    # fewest turns of any key in line: where a new key starts
        self.in_flight = 0
        self.turn_seconds = initial_turn_s
        self.deadline_s = deadline_s
        self.provider_slots = provider_slots
        self.admitted = 0
        self.refused = 0

    def try_enter(self, key=None):
        """Return (admitted, retry_after_seconds)."""
        with self._lock:
            now = self._clock()
            cap = self.provider_slots + self.EXTRA_IN_FLIGHT
            # turn_seconds already includes queueing at the provider, so by
            # Little's law one more turn expects turn_seconds * (L + 1) / L,
            # and a turn finishes about every turn_seconds / L.
            predicted = self.turn_seconds * (self.in_flight + 1) / max(1, self.in_flight)
            per_turn = self.turn_seconds / max(1, self.in_flight)
            # Never refuse an idle service for latency: turn_seconds only moves
            # in leave(), so that refusal would last forever.
            free = self.in_flight == 0 or (
                self.in_flight < cap and predicted <= self.LATENCY_BUDGET_S)
            owed = 0
            if key is not None:
                for other, due in list(self._line.items()):
                    if now > due + self.RETURN_GRACE_S:
                        del self._line[other]
                in_line = [self._served[other] for other in self._line if other != key]
                if in_line:
                    self._floor = max(self._floor, min(in_line))
                # A key new to the line (or back after being presumed gone)
                # starts level with it, not owed every turn it was absent for.
                served = self._served[key] = max(self._served.get(key, 0), self._floor)
                # Turns the line must be given before this key is within
                # FAIR_SLACK of every key in it.
                owed = sum(max(0, served - self.FAIR_SLACK - turns) for turns in in_line)
            if free and owed == 0:
                self.in_flight += 1
                if key is not None:
                    self._served[key] += 1
                    self._line.pop(key, None)
                return True, 0
            if owed:
                # Ahead of the line, so not in it: come back about when the
                # line has had its turns. Rounded up: the caller truncates.
                self._line.pop(key, None)
                return False, min(int(self.deadline_s), max(1, math.ceil(owed * per_turn)))
            # In line for the next free slot. Drawn from 1..2x the expected
            # wait (mean about 1x), so keys refused together do not all come
            # back together.
            retry = self._jitter.randint(1, 2 * max(1, math.ceil(per_turn)))
            if key is not None:
                self._line[key] = now + retry
            return False, retry

    def leave(self, duration_s):
        with self._lock:
            self.in_flight -= 1
            self.turn_seconds = 0.8 * self.turn_seconds + 0.2 * duration_s

    def cancel(self, key=None):
        """An admitted turn that never began (the quota store refused it): its
        slot comes back, the key is not charged the turn, and no duration is
        taught to turn_seconds."""
        with self._lock:
            self.in_flight -= 1
            if key is not None and self._served.get(key):
                self._served[key] -= 1

    def _count(self, admitted):
        if admitted:
            self.admitted += 1
        else:
            self.refused += 1
