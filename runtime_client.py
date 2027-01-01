"""Fail-closed SIGIL MCP client for the product runtime.

The SIGIL benchmark client deliberately injects ``SIGIL_ALLOW_UNVERIFIED_CERT=1`` so
benchmarks can execute against solver-disabled development builds. The product service must
never inherit that exception. This small client implements only the protocol surface sigil-pi
uses and removes the override even if it is present in the operator environment.
"""

from __future__ import annotations

import json
import math
import os
import select
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


class RuntimeClientError(RuntimeError):
    pass


class RuntimeProtocolError(RuntimeClientError):
    """A well-formed protocol response that says no.

    Distinguished from its parent because the response frame was CONSUMED and
    the stream is still in position: the connection is reusable. A desync —
    malformed JSON, a mismatched id, a closed stream — is not, because the next
    caller would read someone else's answer. SupervisedRuntime retires a
    compiler for the latter and keeps it for this.
    """


class RuntimeClientTimeout(RuntimeClientError):
    """The runtime did not answer in time and its process was killed.

    ``budget_expired`` says WHOSE deadline ran out: True when the caller's own
    remaining turn budget won the ``min()`` in ``_request`` — the hard turn
    deadline doing exactly what it promises — and False when the client's base
    watchdog fired, which is a compiler that stopped answering. The product
    host counts only the latter against runtime health; without the
    distinction, readiness either never fails or fails on ordinary traffic.
    """

    def __init__(self, message, *, budget_expired=False):
        super().__init__(message)
        self.budget_expired = budget_expired


# THE HOST DECLARES WHAT IT IS. Since the CSIR v9 verifier (SIGIL, 2026-09-02) a
# host operation's occurrence is Public unless the host declares a profile, and
# a tool that makes a host call inside a branch on an @Internal value — the
# previous call's error code, i.e. every tool here — is then refused as leaking
# Internal control to the host (I013, occurrence detail 40). Not a policy the
# tools violate: the absence of a declaration. sigil-mcp runs every forge under
# its built-in ephemeral executor, whose profile declares each linked operation
# Internal-occurrence (a solver build declares itself a distinct host, since it
# links z3_check). Naming it on every forge is the ONE place this host says
# which host it is. There is deliberately no knob to omit it: omitting it is not
# a looser verdict the tools could pass, it is a verdict they cannot.
HOST_PROFILE = "ephemeral"

# THE LONGEST RESPONSE FRAME THE HOST WILL HOLD. A frame is one line, and a
# line read with no bound is as long as the compiler makes it (F-11). The
# pinned compiler caps a tool's output at 5 MiB (MAX_TOOL_OUTPUT_BYTES in
# sigil-runtime's ephemeral.rs), and a forge response carries that output
# escaped twice, because the envelope is a JSON string inside the JSON-RPC
# frame: at worst seven bytes per output byte (a control character becomes
# \u00XX, then \\u00XX). So the longest frame the pinned compiler can
# legitimately send is about 35 MiB. This cap refuses none of them and still
# bounds what a broken compiler can make the host hold. Revisit it with the
# pin if that output cap moves.
MAX_RESPONSE_BYTES = 64 * 1024 * 1024

# Bytes per os.read of a response: what a pipe holds, so a larger read would
# only ever return less.
_READ_CHUNK = 64 * 1024

# The compiler's stderr is diagnostics, kept as its last 200 lines. Each line
# is read in pieces of at most this many characters and only the first piece
# is kept, so one endless line costs the host this much and not the line.
STDERR_LINE_CHARS = 4096


def _turn_deadline(started, timeout_s, deadline_monotonic):
    """Convert a relative budget once. An inherited deadline can only shorten it."""
    if timeout_s is None:
        return deadline_monotonic
    relative = started + timeout_s
    return relative if deadline_monotonic is None else min(relative, deadline_monotonic)


class ProductionSigilMCP:
    def __init__(self, proc, stderr_log, reader_thread, timeout_s=90.0, *,
                 max_response_bytes=MAX_RESPONSE_BYTES, clock=None):
        self._proc = proc
        self._stderr_log = stderr_log
        self._reader = reader_thread
        self._timeout_s = timeout_s
        self._max_response_bytes = max_response_bytes
        self._clock = clock or time.monotonic
        # Bytes read past the end of the last frame: the start of the next,
        # exactly as readline() kept them.
        self._unread = bytearray()
        self._next_id = 1
        self._closed = False

    @classmethod
    def spawn(cls, binary_path, timeout_s=90.0, generation=0,
              max_response_bytes=MAX_RESPONSE_BYTES):
        binary_path = Path(binary_path)
        if not binary_path.is_file():
            raise FileNotFoundError(f"sigil-mcp binary not found: {binary_path}")
        if timeout_s <= 0:
            raise ValueError("MCP timeout must be positive")
        if max_response_bytes <= 0:
            raise ValueError("MCP response cap must be positive")
        # The compiler gets none of sigil-pi's settings and none of its
        # credentials: the provider key reaches a forge as a grant, per call.
        # Inherited, ANTHROPIC_API_KEY, PI_AUDIT_KEY and every PI_SECRET_*
        # would sit in every compiler's environment. Anything else it might
        # need from the environment (a library path, its own SIGIL_* knobs)
        # is passed through.
        child_env = {name: value for name, value in os.environ.items()
                     if not name.startswith(("PI_", "ANTHROPIC_", "TYPESAFE_"))}
        # The product never permits benchmark/development execution to bypass
        # the forge certificate gate, even if its parent environment does.
        child_env.pop("SIGIL_ALLOW_UNVERIFIED_CERT", None)
        # Parallelism comes from independent compiler processes. Avoid
        # starting a host-sized Rayon pool per child on many-core machines.
        child_env.setdefault("RAYON_NUM_THREADS", "1")
        # glibc can otherwise retain the compiler's temporary allocations
        # in many arenas across requests. Other allocators ignore these.
        child_env.setdefault("MALLOC_ARENA_MAX", "2")
        child_env.setdefault("MALLOC_TRIM_THRESHOLD_", "131072")
        # Text mode serves stderr alone. Requests and responses move through
        # the descriptors (_send, _receive), because that is what bounds them.
        proc = subprocess.Popen(
            [str(binary_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace", bufsize=1, env=child_env)
        stderr_log = deque(maxlen=200)

        def drain_stderr():
            # Generation-tagged, because once compilers are replaced a bare
            # stderr tail cannot say which process produced which line — and
            # that is exactly the log an operator reads after a replacement.
            # Read in bounded pieces, not whole lines: a whole-line read grows
            # with the line, so one endless line grew the host with it. The
            # first piece of an over-long line is kept and marked; the rest of
            # that line is dropped.
            dropping = False
            for piece in iter(lambda: proc.stderr.readline(STDERR_LINE_CHARS), ""):
                if not dropping:
                    line = piece.rstrip()
                    if len(piece) == STDERR_LINE_CHARS and not piece.endswith("\n"):
                        line += " [truncated]"
                    stderr_log.append(f"[gen{generation}] {line}" if generation else line)
                dropping = not piece.endswith("\n")

        reader = threading.Thread(target=drain_stderr, daemon=True)
        reader.start()
        return cls(proc, stderr_log, reader, timeout_s=timeout_s,
                   max_response_bytes=max_response_bytes)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def stderr_log(self):
        return list(self._stderr_log)

    @property
    def is_healthy(self):
        return not self._closed and self._proc.poll() is None

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc.stdin and not self._proc.stdin.closed:
                self._proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=2)

    def _request(self, method, params=None, timeout_s=None, *, deadline_monotonic=None,
                 watchdog_deadline_monotonic=None):
        if self._closed:
            raise RuntimeClientError("MCP client is closed")
        started = self._clock()
        caller = _turn_deadline(started, timeout_s, deadline_monotonic)
        watchdog = started + self._timeout_s
        if watchdog_deadline_monotonic is not None:
            watchdog = min(watchdog, watchdog_deadline_monotonic)
        budget_expired = caller is not None and caller <= watchdog
        deadline = caller if budget_expired else watchdog
        timeout = deadline - started
        request_id = self._next_id
        self._next_id += 1
        request = {"jsonrpc": "2.0", "id": request_id, "method": method,
                   "params": params if params is not None else {}}
        frame = (json.dumps(request, separators=(",", ":")) + "\n").encode("utf-8")

        if timeout <= 0:
            self._abandon()
            raise RuntimeClientTimeout(f"sigil-mcp deadline elapsed before {method}",
                                       budget_expired=budget_expired)
        # ONE deadline for the whole exchange: every byte of the request out
        # and every byte of its response in. A deadline on the first byte of
        # the response alone is what F-11 found: a compiler that wrote half a
        # frame and stalled held the caller for as long as it liked, and was
        # never killed.
        response_line = None
        if self._send(frame, deadline):
            response_line = self._receive(deadline)
        if response_line is None:
            self._abandon()
            raise RuntimeClientTimeout(
                f"sigil-mcp did not answer {method} within {timeout}s and was killed",
                budget_expired=budget_expired)
        # Below, the split that decides whether this connection is REUSABLE.
        # A desync (no line, unparseable, wrong id) means the stream is not
        # where the next caller expects it; a well-formed refusal consumed its
        # frame and left the connection perfectly usable.
        if not response_line:
            raise RuntimeClientError("sigil-mcp closed its response stream")
        try:
            response = json.loads(response_line)
        except json.JSONDecodeError as e:
            raise RuntimeClientError("sigil-mcp returned malformed JSON") from e
        if self._clock() >= deadline:
            self._abandon()
            raise RuntimeClientTimeout(f"sigil-mcp deadline elapsed decoding {method}",
                                       budget_expired=budget_expired)
        if (not isinstance(response, dict) or response.get("jsonrpc") != "2.0"
                or type(response.get("id")) is not int or response["id"] != request_id):
            raise RuntimeClientError("sigil-mcp returned a mismatched response")
        if "error" in response:
            raise RuntimeProtocolError("sigil-mcp returned a protocol error")
        if "result" not in response:
            raise RuntimeProtocolError("sigil-mcp response has no result")
        return response["result"]

    def _send(self, frame, deadline):
        """Write one request frame before ``deadline``; False if it passed first.

        Non-blocking, so a compiler that stops draining its stdin costs the
        caller its deadline instead of holding it in ``write()``: a request
        routinely outgrows what a pipe holds (the history alone may be
        256 KiB)."""
        fd = self._proc.stdin.fileno()
        os.set_blocking(fd, False)
        unsent = memoryview(frame)
        while unsent:
            if not self._wait(fd, deadline, write=True):
                return False
            try:
                unsent = unsent[os.write(fd, unsent):]
            except BlockingIOError:
                continue
            except OSError as e:
                raise RuntimeClientError("failed to write to sigil-mcp") from e
        return True

    def _receive(self, deadline):
        """Read one response frame before ``deadline``.

        Returns the line without its newline; at the end of the stream, what
        is left (``""`` if nothing), as ``readline()`` did; ``None`` if the
        deadline passed first. A frame longer than the cap is refused as soon
        as the cap is passed, so no more than the cap plus one byte of it is
        ever held, and the compiler is killed, since its stream is then in no
        known position."""
        fd = self._proc.stdout.fileno()
        buffered = self._unread
        scanned = 0
        while (end := buffered.find(b"\n", scanned)) < 0:
            scanned = len(buffered)
            if scanned > self._max_response_bytes:
                self._abandon()
                raise RuntimeClientError(
                    f"sigil-mcp response exceeds {self._max_response_bytes} bytes")
            if not self._wait(fd, deadline):
                return None
            try:
                chunk = os.read(fd, min(_READ_CHUNK, self._max_response_bytes + 1 - scanned))
            except BlockingIOError:
                continue
            if not chunk:
                end = scanned
                break
            buffered += chunk
        line = bytes(buffered[:end])
        del buffered[:end + 1]
        return line.decode("utf-8", errors="replace")

    def _wait(self, fd, deadline, *, write=False):
        """Whether ``fd`` became ready before ``deadline``. The deadline is
        the exchange's, so time already spent on it counts."""
        remaining = deadline - self._clock()
        if remaining <= 0:
            return False
        # poll, not select: select refuses any descriptor numbered at or
        # above FD_SETSIZE (1024), and a host with a pool of compilers and its
        # client sockets gets there. Rounded up, so a wait never ends early.
        waiter = select.poll()
        waiter.register(fd, select.POLLOUT if write else select.POLLIN)
        return bool(waiter.poll(math.ceil(remaining * 1000))) and self._clock() < deadline

    def _abandon(self):
        """Kill the compiler mid-exchange, reap it, and retire this connection.

        Its stream is in no known position afterwards, so the connection is
        finished by design; replacing it is SupervisedRuntime's job. Reaped,
        because a zombie per expired turn is a slow leak on a host whose whole
        point is bounded resources; reaped with a bound, because a child that
        outlives SIGKILL must not turn an expiry into a hang."""
        self._proc.kill()
        try:
            self._proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        self._closed = True

    def _tool(self, name, arguments, *, deadline_monotonic=None):
        result = self._request(
            "tools/call", {"name": name, "arguments": arguments},
            deadline_monotonic=deadline_monotonic)
        try:
            text = result["content"][0]["text"]
            return json.loads(text)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
            raise RuntimeProtocolError(
                f"sigil-mcp returned an invalid {name} result") from e

    def initialize(self, timeout_s=None, *, deadline_monotonic=None,
                   watchdog_deadline_monotonic=None):
        # Bounded like any other request: a compiler that accepts a connection
        # and then never completes the handshake must not hold a caller past
        # its turn budget.
        return self._request("initialize", {}, timeout_s=timeout_s,
                             deadline_monotonic=deadline_monotonic,
                             watchdog_deadline_monotonic=watchdog_deadline_monotonic)

    def forge(self, source, *, input="", fuel=100_000, grants=None, timeout_s=None,
              deadline_monotonic=None):
        deadline = _turn_deadline(self._clock(), timeout_s, deadline_monotonic)
        arguments = {"source": source, "input": input, "fuel": fuel,
                     "host_profile": HOST_PROFILE}
        if grants is not None:
            if "http_timeout_ms" in grants:
                ms = grants["http_timeout_ms"]
                if type(ms) is not int or not 1 <= ms <= 60_000:
                    raise ValueError("http_timeout_ms must be an integer in 1..60000")
                if not getattr(self, "_http_budget_supported", False):
                    result = self._request("tools/list", deadline_monotonic=deadline)
                    matches = [t for t in result.get("tools", []) if t.get("name") == "sigil_forge"]
                    forge = matches[0] if len(matches) == 1 else {}
                    schema = forge.get("inputSchema", {}).get("properties", {}).get("grants", {})
                    budget = schema.get("properties", {}).get("http_timeout_ms", {})
                    expected = {"type": "integer", "minimum": 1, "maximum": 60_000,
                                "x-sigil-http-budget": "single-request-v1"}
                    if any(type(budget.get(k)) is not type(v) or budget.get(k) != v
                           for k, v in expected.items()):
                        raise RuntimeClientError("SIGIL lacks bounded HTTP timing; rebuild the pinned runtime")
                    self._http_budget_supported = True
            arguments["grants"] = grants
        return self._tool("sigil_forge", arguments, deadline_monotonic=deadline)


class RuntimePool:
    """A bounded collection of exclusively leased, independently supervised MCPs.

    Queueing spends the caller's deadline. A failure retires only its compiler;
    no forge is replayed, and expired waiters never touch an occupied compiler.
    """

    def __init__(self, spawn, *, size=4, handshake_timeout_s=5.0):
        if type(size) is not int or not 1 <= size <= 32:
            raise ValueError("compiler pool size must be an integer in 1..32")
        self.capacity = size
        self._lanes = [SupervisedRuntime(spawn, handshake_timeout_s=handshake_timeout_s)
                       for _ in range(size)]
        self._idle = deque()
        self._changed = threading.Condition()
        self._closed = False

    def __enter__(self):
        try:
            # Warm the bounded pool together. Sequential cold handshakes
            # multiply startup latency by pool size before readiness exists.
            with ThreadPoolExecutor(max_workers=self.capacity) as starters:
                pending = [starters.submit(lane.__enter__) for lane in self._lanes]
                for started in pending:
                    started.result()
            self._idle.extend(self._lanes)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def generation(self):
        return sum(lane.generation for lane in self._lanes)

    @property
    def unhealthy_replacements(self):
        return sum(lane.unhealthy_replacements for lane in self._lanes)

    @property
    def is_healthy(self):
        return not self._closed and all(lane.is_healthy for lane in self._lanes)

    def _choose(self, kwargs, *, parsing=False):
        return next((lane for lane in self._idle if lane.is_healthy), None)

    def forge(self, source, *, timeout_s=None, deadline_monotonic=None,
              on_checkout=None, parsing=False, **kwargs):
        deadline = _turn_deadline(time.monotonic(), timeout_s, deadline_monotonic)
        with self._changed:
            while True:
                if self._closed:
                    raise RuntimeClientError("compiler pool is closed")
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    if on_checkout is not None:
                        on_checkout()
                    raise RuntimeClientTimeout("turn deadline while waiting for compiler", budget_expired=True)
                available = self._choose(kwargs, parsing=parsing)
                if available is not None:
                    self._idle.remove(available)
                    break
                if not any(lane.is_healthy for lane in self._lanes):
                    raise RuntimeClientError("no healthy compiler remains")
                self._changed.wait(left)
        try:
            if on_checkout is not None:
                on_checkout()
            return available.forge(source, deadline_monotonic=deadline, **kwargs)
        finally:
            with self._changed:
                self._idle.append(available)
                # A host fault can kill every child at once. Retire exited
                # idle peers now so the next request can replace them instead
                # of paying one failed request per stale connection. Occupied
                # compilers are never touched and no forge is replayed.
                for lane in self._idle:
                    lane.retire_if_exited()
                self._changed.notify_all()

    def close(self):
        with self._changed:
            if self._closed:
                return
            self._closed = True
            self._changed.notify_all()
        # Close lanes concurrently: the single-runtime shutdown budget must
        # not be multiplied by the configured pool size.
        threads = [threading.Thread(target=lane.close, daemon=True) for lane in self._lanes]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()


class SupervisedRuntime:
    """One forging endpoint over a succession of disposable compilers.

    WHY THIS EXISTS. The hard whole-turn deadline promises to bound forge
    EXECUTION, and the pinned sigil-mcp protocol has no cancel method, so the
    only way to interrupt a running forge is to kill the child. That is
    deliberate and documented. What was not deliberate: ``ProductionSigilMCP``
    latches ``_closed`` when it kills, there is exactly ONE client per product
    process, and nothing respawned — so one tenant's expired turn ended forging
    for EVERY tenant until someone restarted the process (reproduced 2026-08-23;
    tenant B got 502 ``agent_failure`` forever while ``/v1/ready`` said
    not-ready and nothing exited).

    The fix is ownership, not mechanism. A connection is disposable; the
    ENDPOINT is durable. A kill becomes a generation bump.

    LAZY, and charged to the caller that finds the gap — never to the dying
    turn, so no turn gets less wall clock than before. Respawn measured at
    ~16ms against a 2000ms queue-wait budget (docs/capacity.md), which is why a
    replacing a lane does not require replacing the surrounding RuntimePool (issue #17).

    NOT a retry: a caller whose forge failed still sees its exception. The next
    caller gets a working compiler. Retrying inside this object would silently
    double a turn's side effects.
    """

    def __init__(self, spawn, *, handshake_timeout_s=5.0, min_forge_budget_s=0.5,
                 unhealthy_budget=3, unhealthy_window_s=120.0,
                 close_timeout_s=1.0, clock=time.monotonic):
        self._spawn = spawn
        self._handshake_timeout_s = handshake_timeout_s
        self._min_forge_budget_s = min_forge_budget_s
        self._unhealthy_budget = unhealthy_budget
        self._unhealthy_window_s = unhealthy_window_s
        self._close_timeout_s = close_timeout_s
        self._clock = clock
        self._client = None
        self._generation = 0
        self._unhealthy = deque()
        self._replacements = 0
        self._unrecoverable = False
        self._closed = False
        self._lock = threading.Lock()

    # ── lifecycle ───────────────────────────────────────────────────────

    def __enter__(self):
        # Eager, so a host that cannot obtain a compiler at all fails at
        # startup rather than on a customer's first turn.
        with self._lock:
            self._start_generation(None)
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        """Stop serving. Bounded: never blocks behind an in-flight forge.

        ``_closed`` is set WITHOUT the lock on purpose — a forge that is
        mid-``select`` holds the lock for as long as its own deadline, and a
        drain that waited for it would exceed the shutdown budget. If the lock
        cannot be taken in time the in-flight compiler is killed out of band,
        which is what unwinds that ``select``.
        """
        self._closed = True
        acquired = self._lock.acquire(timeout=self._close_timeout_s)
        try:
            client = self._client
            if acquired:
                self._client = None
            if client is None:
                return
            if acquired:
                client.close()
            else:
                self._dispose(client)
        finally:
            if acquired:
                self._lock.release()

    def retire_if_exited(self):
        """Discard a known exited idle process without blocking a live owner."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            proc = getattr(self._client, "_proc", None)
            if proc is not None and proc.poll() is not None:
                self._retire(RuntimeClientError("sigil-mcp exited while idle"))
        finally:
            self._lock.release()

    # ── health, read without the lock ───────────────────────────────────

    @property
    def generation(self):
        """How many compilers this endpoint has started. Diagnostics only."""
        return self._generation

    @property
    def unhealthy_replacements(self):
        """Replacements NOT explained by a caller's own expired budget."""
        return self._replacements

    @property
    def is_healthy(self):
        """Whether this endpoint can still be expected to forge.

        Deliberately lock-free: readiness is polled by a supervisor and must
        never queue behind a turn. Both reads are plain bools, so the worst a
        race can do is answer with the value from a moment earlier.

        A retired compiler is NOT unhealthy — replacement is the design. Only
        an exhausted replacement budget is.
        """
        return not self._closed and not self._unrecoverable

    # ── forging ─────────────────────────────────────────────────────────

    def forge(self, source, *, input="", fuel=100_000, grants=None, timeout_s=None,
              deadline_monotonic=None):
        deadline = _turn_deadline(self._clock(), timeout_s, deadline_monotonic)
        remaining = self._residue(deadline)
        acquired = self._lock.acquire() if deadline is None else (
            remaining > 0 and self._lock.acquire(timeout=remaining))
        if not acquired:
            raise RuntimeClientTimeout("turn deadline exceeded waiting for runtime", budget_expired=True)
        try:
            if self._closed:
                raise RuntimeClientError("MCP client is closed")
            if self._client is None:
                self._start_generation(deadline)
            residue = self._residue(deadline)
            if residue <= 0:
                raise RuntimeClientTimeout("turn deadline exceeded before forge", budget_expired=True)
            limits = {} if deadline is None else {"deadline_monotonic": deadline}
            try:
                result = self._client.forge(source, input=input, fuel=fuel,
                                            grants=grants, **limits)
            except RuntimeProtocolError:
                # The frame was consumed and the stream is in position: the
                # compiler answered, it just said no. Keep it.
                raise
            except Exception as error:
                self._retire(error)
                raise
            return result
        finally:
            self._lock.release()

    # ── internals (all called under the lock) ───────────────────────────

    def _residue(self, deadline):
        return float("inf") if deadline is None else deadline - self._clock()

    def _start_generation(self, deadline):
        if self._unrecoverable:
            raise RuntimeClientError(
                "sigil-mcp could not be replaced; the runtime is unavailable")
        if self._residue(deadline) < self._min_forge_budget_s:
            # Spawning for a caller who cannot even wait for the handshake is a
            # spawn-kill treadmill: it burns the host and serves nobody.
            raise RuntimeClientTimeout(
                "turn budget too small to start a replacement compiler",
                budget_expired=True)
        watchdog_deadline = self._clock() + self._handshake_timeout_s
        client = self._spawn()
        try:
            client.initialize(deadline_monotonic=deadline,
                              watchdog_deadline_monotonic=watchdog_deadline)
        except Exception as error:
            self._dispose(client)
            if not (deadline is not None and self._residue(deadline) <= 0
                    and isinstance(error, RuntimeClientTimeout) and error.budget_expired):
                self._mark_unhealthy()
            raise
        # Installed BEFORE the residue check below: a compiler this caller paid
        # for outlives it. Killing it because its sponsor ran out of budget
        # would mean a busy host never manages to keep one.
        self._client = client
        self._generation += 1
        if self._closed:
            # close() flipped while we were spawning. Reap rather than orphan.
            self._client = None
            self._dispose(client)
            raise RuntimeClientError("MCP client is closed")
        if self._residue(deadline) < self._min_forge_budget_s:
            raise RuntimeClientTimeout(
                "replacement compiler started but the turn budget is spent",
                budget_expired=True)

    def _retire(self, error):
        dead, self._client = self._client, None
        # A turn killing its own compiler is the deadline working, not a fault.
        # The test is WHOSE clock ran out and nothing else — deliberately not
        # "and this generation had served something first". That extra
        # condition looks prudent and is a self-inflicted outage: on a busy
        # host a fresh generation's first forge is routinely the one that gets
        # budget-killed, so four expired turns inside the window would latch
        # `_unrecoverable` and fail readiness forever with no compiler at fault
        # — the same shape as the bug this class exists to fix.
        benign = isinstance(error, RuntimeClientTimeout) and error.budget_expired
        if not benign:
            self._mark_unhealthy()
        self._dispose(dead)

    def _mark_unhealthy(self):
        now = self._clock()
        self._unhealthy.append(now)
        while self._unhealthy and now - self._unhealthy[0] > self._unhealthy_window_s:
            self._unhealthy.popleft()
        self._replacements += 1
        if len(self._unhealthy) > self._unhealthy_budget:
            # LATCHED. An alternating good/bad compiler would otherwise keep
            # trimming the window and hide a broken host indefinitely.
            self._unrecoverable = True

    @staticmethod
    def _dispose(client):
        """Best effort, and never graceful: a retired compiler is being thrown
        away, and waiting politely for one that already stopped answering is
        how a drain turns into a stall. Failing to reap must not wedge the
        endpoint a second time, so every error here is swallowed."""
        try:
            client._proc.kill()
        except Exception:
            pass
