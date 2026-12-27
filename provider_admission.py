"""Worker-local generation admission. The SIGIL pool owns transport capacity."""

from collections import deque
from dataclasses import dataclass
import threading
import time


@dataclass
class Attempt:
    epoch: int
    retry: bool
    dispatched: bool = False
    succeeded: bool = False
    overloaded: bool = False


class ProviderWindow:
    """Bound outstanding generations and retries across sessions of one agent.

    Begin with a small batch to stagger cold prompt processing.
    Grow one place per first success until saturated or congested. Treat an
    entire burst of overload replies as one signal, then reopen gradually.
    Never queue replays ahead of original work.
    """

    COLD_BATCH = 8
    RETRY_COST = 8

    def __init__(self, capacity):
        self.capacity = capacity
        self.limit = min(capacity, self.COLD_BATCH)
        self.active = self.epoch = self.successes = 0
        self.waiters = deque()
        self.changed = threading.Condition()
        # Two ordinary transient retries at low concurrency. Larger pools
        # absorb a burst proportional to their size, then need fresh success.
        burst = max(2, (capacity + self.RETRY_COST - 1) // self.RETRY_COST)
        self.max_credit = burst * self.RETRY_COST
        self.credit = self.max_credit

    def can_retry(self):
        with self.changed:
            return (self.credit >= self.RETRY_COST and not self.waiters
                    and self.active < self.limit)

    def acquire(self, deadline, *, retry=False):
        with self.changed:
            if retry and not self.can_retry():
                return None
            ticket = object()
            self.waiters.append(ticket)
            try:
                while True:
                    left = None if deadline is None else deadline - time.monotonic()
                    if left is not None and left <= 0:
                        raise TimeoutError("turn deadline waiting for provider capacity")
                    if self.active < self.limit and self.waiters[0] is ticket:
                        if retry:
                            self.credit -= self.RETRY_COST
                        self.active += 1
                        return Attempt(self.epoch, retry)
                    self.changed.wait(left)
            finally:
                self.waiters.remove(ticket)
                if self.active < self.limit and self.waiters:
                    self.changed.notify_all()

    def release(self, attempt):
        with self.changed:
            self.active -= 1
            if attempt.retry and not attempt.dispatched:
                self.credit = min(self.max_credit, self.credit + self.RETRY_COST)
            if attempt.succeeded and not attempt.retry:
                self.credit = min(self.max_credit, self.credit + 1)
            if attempt.epoch == self.epoch:
                if attempt.overloaded:
                    self.limit = max(1, self.limit * 3 // 4)
                    self.epoch += 1
                    self.successes = 0
                elif attempt.succeeded and self.limit < self.capacity:
                    self.successes += 1
                    if self.epoch == 0 or self.successes == self.limit:
                        self.limit += 1
                        self.successes = 0
            self.changed.notify_all()
