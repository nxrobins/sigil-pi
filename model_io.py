"""Opt-in multiplexing for bounded SIGIL HTTP forges.

Only SIGIL talks to the provider. SupervisedRuntime serializes writes and
owns each child. One reader per compiler routes replies until EOF. Holding a
compiler lane ends at submission for HTTP, and at the reply for other work.
"""
from concurrent.futures import Future
import json
import threading
import time

from runtime_client import (
    ProductionSigilMCP, RuntimeClientError, RuntimeClientTimeout, RuntimePool,
    RuntimeProtocolError, _turn_deadline,
)


class _Pending:
    def __init__(self, deadline, caller_budget, clock):
        self.deadline = deadline
        self.caller_budget = caller_budget
        self._clock = clock
        self.reply = Future()

    def _check_deadline(self):
        if self._clock() >= self.deadline:
            raise RuntimeClientTimeout("SIGIL request expired", budget_expired=self.caller_budget)

    def result(self):
        try:
            message = self.reply.result(timeout=max(0, self.deadline - self._clock()))
        except TimeoutError as error:
            # The reader owns the id until the late response is consumed.
            # A caller timeout never tears down a sibling request.
            raise RuntimeClientTimeout("SIGIL request expired", budget_expired=self.caller_budget) from error
        # A completed Future can still return after a zero-length wait.
        self._check_deadline()
        if "error" in message or "result" not in message:
            raise RuntimeProtocolError("SIGIL refused the request")
        return message["result"]

    def envelope(self):
        try:
            result = json.loads(self.result())
        except (TypeError, ValueError) as error:
            raise RuntimeProtocolError("invalid SIGIL IO envelope") from error
        self._check_deadline()
        if not isinstance(result, dict) or result.get("status") not in ("ok", "error"):
            raise RuntimeProtocolError("invalid SIGIL IO result")
        return result


class ModelIoClient(ProductionSigilMCP):
    """All requests pass through the bounded framing of ProductionSigilMCP."""

    def initialize(self, timeout_s=None, *, deadline_monotonic=None,
                   watchdog_deadline_monotonic=None):
        started = self._clock()
        deadline = _turn_deadline(started, timeout_s, deadline_monotonic)
        watchdog = started + self._timeout_s
        if watchdog_deadline_monotonic is not None:
            watchdog = min(watchdog, watchdog_deadline_monotonic)
        result = super().initialize(deadline_monotonic=deadline,
                                    watchdog_deadline_monotonic=watchdog)
        caps = super()._request("sigil/enableIO", {"slots": self.slots},
                                deadline_monotonic=deadline,
                                watchdog_deadline_monotonic=watchdog)
        if caps != {"version": 1, "slots": self.slots}:
            raise RuntimeClientError("SIGIL did not confirm the requested model IO capacity")
        self._pending = {}
        self._guard = threading.Lock()
        self._broken = False
        threading.Thread(target=self._read_replies, daemon=True, name="sigil-io-reader").start()
        return result

    @property
    def load(self):
        with self._guard:
            return len(self._pending)

    def _read_replies(self):
        try:
            while not self._closed:
                line = self._receive(time.monotonic() + 0.5)
                with self._guard:
                    now = time.monotonic()
                    if any(now >= p.watchdog for p in self._pending.values()):
                        raise RuntimeClientError("unresponsive SIGIL IO worker")
                if line is None:
                    continue
                message = json.loads(line)
                if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                        or type(message.get("id")) is not int):
                    raise RuntimeClientError("invalid SIGIL response frame")
                with self._guard:
                    ticket = self._pending.pop(message["id"])
                ticket.reply.set_result(message)
                self.capacity_changed()
        except (OSError, ValueError, KeyError, RuntimeClientError):
            if not self._closed:
                self._proc.kill()
        finally:
            with self._guard:
                self._broken = True
                pending, self._pending = self._pending, {}
            for item in pending.values():
                item.reply.set_exception(RuntimeClientError("SIGIL response stream lost"))
            self.capacity_changed()

    def _submit(self, method, params, deadline):
        watchdog = self._clock() + self._timeout_s
        caller = deadline is not None and deadline <= watchdog
        ticket = _Pending(deadline if caller else watchdog, caller, self._clock)
        ticket.watchdog = watchdog
        request_id = self._next_id
        self._next_id += 1
        request = dict(jsonrpc="2.0", method=method, params=params, id=request_id)
        frame = (json.dumps(request, separators=(",", ":")) + "\n").encode()
        with self._guard:
            if self._broken or self._closed:
                raise RuntimeClientError("SIGIL client is closed")
            self._pending[request_id] = ticket
        if not self._send(frame, ticket.deadline):
            # A partial frame makes reuse unsafe. The supervisor retires it.
            raise RuntimeClientTimeout("SIGIL write expired", budget_expired=caller)
        return ticket

    def _request(self, method, params=None, timeout_s=None, *, deadline_monotonic=None,
                 watchdog_deadline_monotonic=None):
        if not hasattr(self, "_pending"):
            return super()._request(method, params, timeout_s, deadline_monotonic=deadline_monotonic,
                                    watchdog_deadline_monotonic=watchdog_deadline_monotonic)
        deadline = _turn_deadline(self._clock(), timeout_s, deadline_monotonic)
        return self._submit(method, params, deadline).result()

    def _tool(self, name, arguments, *, deadline_monotonic=None):
        grants = arguments.get("grants") or {}
        if name == "sigil_forge" and "http_timeout_ms" in grants:
            # super().forge already verified the server's single-request budget.
            limit = self._timeout_s
            if deadline_monotonic is not None:
                limit = min(limit, deadline_monotonic - self._clock())
            ms = min(grants["http_timeout_ms"], int(limit * 1000))
            if ms < 1:
                raise RuntimeProtocolError("no time remaining for model IO")
            payload = dict(arguments, grants=dict(grants, http_timeout_ms=ms))
            return self._submit("sigil/forgeIO", payload, deadline_monotonic)
        return super()._tool(name, arguments, deadline_monotonic=deadline_monotonic)


class ModelIoPool(RuntimePool):
    def __init__(self, spawn, *, size, slots, handshake_timeout_s):
        self.io_slots = slots
        self.turn_capacity = size * slots

        def configured_spawn():
            client = spawn()
            client.slots = slots
            client.capacity_changed = self._notify
            return client

        super().__init__(configured_spawn, size=size, handshake_timeout_s=handshake_timeout_s)

    def _notify(self):
        with self._changed:
            self._changed.notify_all()

    def _choose(self, kwargs, *, parsing=False):
        # The reader can discover EOF after a writer released its lane.
        # Retire that process before giving the next session a stale pipe.
        for lane in self._idle:
            lane.retire_if_exited()
        if "http_timeout_ms" not in (kwargs.get("grants") or {}):
            # Keep the parser and tool working sets on half the compilers.
            # The others remain available for model submissions during
            # CPU bursts. Replace failed lanes in the subset automatically.
            healthy = [lane for lane in self._lanes if lane.is_healthy]
            local = healthy[:max(2, (self.capacity + 1) // 2)]
            # Keep the two frequently used JSON parsers on the same
            # compiler. Waiting for it avoids another compiled working set
            # during a burst. A retired compiler drops out of healthy.
            if parsing:
                local = local[:1]
            return next((lane for lane in self._idle if lane in local), None)
        # Each idle lane has at most one writer. Its reader can only reduce
        # the load until we submit. Prefer the least occupied compiler.
        best = None
        minimum = self.io_slots
        for lane in self._idle:
            if lane.is_healthy:
                count = lane._client.load if lane._client is not None else 0
                if count < minimum:
                    best, minimum = lane, count
        return best

    def forge(self, *args, **kwargs):
        result = super().forge(*args, **kwargs)
        return result.envelope() if isinstance(result, _Pending) else result
