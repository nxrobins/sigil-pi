# Capacity experiments with v0.5.0 and local Inkling

This historical study covers Inkling on Ollama in November and December 2026.
Its estimates apply to that provider and workload. On 28 December a different
configuration with [local Glimmer](evidence/load-measurement-glimmer-recall.md)
passed the 50-client hour with 6,625 successful turns and 700 successful recall
checks. The prototype experiments below do not qualify a release.

Draft. It starts from what was measured on 2026-11-28/29 against the
published v0.5.0 archive, in the exact image the failed 60-minute run used
(`sigil-pi-h1-drill-amd64:20261112`, Docker Desktop with Rosetta), with the unmodified v0.5.0 harness
and local Inkling (`inkling-2-mini:latest` at `4645c417…`, Ollama 0.40.19). The raw data
was kept in a session scratchpad and was lost when the Mac restarted on 2026-12-06, so the
numbers in this document are the remaining record.
Reliability ranks first and performance second throughout.

## 1. What one turn costs

A turn was measured alone, in the run image, with the release's own service and timing
wrappers around its parts:

| One turn, alone | Plain (4 forges, 2 model calls) | Tool (9 forges, 4 model calls) |
|---|---:|---:|
| Whole turn | 1.79 s | 4.18 s |
| Model calls (count and generate) | 1.20 s | 2.93 s |
| Compiling and running the guests | 0.57 s | 1.21 s |
| Audit, quota and session writes | ≈ 0.02 s | ≈ 0.03 s |

- **A compiler slot is held for about 99% of a turn.** In v0.5.0 the model call runs inside a forge.
- **Emulation is not the problem.** Rosetta slows compilation by about 1.4×.
- **The provider is serial.** Ollama's MLX runner reports `attention=per-request` and completes about
  1.8 generations per second whether it is set to 1 or 8 parallel requests. Measured with
  16 calls, one at a time and then all at once, on both instances.

## 2. The bound

Goodput can never exceed the smallest of these:

| Resource | Work per turn (mean of plain and tool) | Ceiling |
|---|---:|---:|
| Provider, with a count call per step | 2.07 s | **29 turns/min** |
| Provider, without count calls | ≈ 1.5 s | **≈ 40 turns/min** |
| Provider, without count calls, after 20 minutes of sustained load and about 17 turns of history (§7.4) | ≈ 5.7 s | **≈ 10.5 turns/min** |
| The same, at the rested decode speed (estimate, §7.3) | ≈ 3.7 s | ≈ 16 turns/min |
| 4 compilers, model call inside the forge | 3.0 slot-s | 80 turns/min |
| 4 compilers, model call outside | 0.89 slot-s | 270 turns/min |
| 4 compilers, model call outside, verified-guest cache (§5.4) | ≈ 0.01–0.03 slot-s | ≫ 1,000 turns/min |

The provider is the binding constraint on this machine. In 10-minute 50-client runs:

| Variant | Turns/min | Share of the 29/min bound |
|---|---:|---:|
| v0.5.0 as shipped | 4.5 (4.9 with Ollama `parallel=8`) | 16–17% |
| Model call made by the host | 3.8 (2.5) | 9–13% |
| Admission + host call + local count bound, 3 min (§7.1) | 25.7 | 64% of ≈ 40/min |
| The same, 60 min (§7.1) | 13.6 | provider 81–86% busy in the last half hour (§7.4) |
| The same with the latency guard off, 60 min (§7.4) | 14.2 | provider 99–100% busy: at the bound |

**The bound decays during a run.** Ollama's own log splits each call into prefill and decode
(§7.4). Over the hour a call went from about 1.5 s to 3.1–3.9 s:
- **Decode speed halves after about 20 minutes of sustained load,** from about 95 to 45–55
  tokens/s, whatever the prompt length. After 5 idle minutes the same runner process was back
  to 85–90. No thermal warning was recorded. The slowdown coincided with allocated GPU
  memory reaching 96–97 GiB. It recurred 16.5 minutes after a mid-load restart (§7.5).
  The runs suggest memory pressure played a role. They do not isolate the cause.
- **Every call re-reads its whole history.** With 50 sessions sharing one serial slot, none of
  2,829 calls hit the prefix cache, so prefill grew from 0.3 s to 0.9 s as history grew.
- **Replies got only a little longer:** a mean of 112–117 output tokens became 116–167.

A one-hour run has to be judged against that decaying bound, not the session-start figure.

**What the 50-client gate needs.** If every turn were answered at its solo latency (about
3 s), fifty always-active clients would offer about 1,000 turns per minute. That is offered
load, not a pass criterion. The criteria ([capacity.md](capacity.md)) need:
- a failure rate strictly below 0.5%;
- at least 26 successes from every client, which is 1,300 turns in the hour, or 21.7 per
  minute sustained;
- every tool turn calling a tool, and every continuity check recalling its own marker.

**The tested Inkling configuration fell short of the 50-client gate.**
- **Throughput:** with the provider saturated all hour, every client got 17–18 successes
  (§7.4). Even at the rested decode speed, 26 turns for each of 50 sessions needs about
  4,300 s of provider time in a 3,600 s hour (§7.3).
- **Answers:** Inkling fails criteria 4 and 5 by itself: 8 tool turns called no tool, and 1
  continuity check failed (§7.1).
- **Scoring.** The original v0.5.0 harness counted every `429` as a failure.
  [PR #61](https://github.com/nxrobins/sigil-pi/pull/61) distinguishes pre-admission
  refusals from failures during a turn. The per-client floor applies either way.

What software can do is:
- reach the bound;
- keep admitted turns fast;
- make every rejection retry-safe.

## 3. Where v0.5.0 loses the other 83%

1. **It admits without limit.** Every arriving turn starts. Capacity is shared across all of
   them, so every turn slows, all of them miss the deadline together, and the work they did is
   discarded. With 50 clients the original run finished 0 of 1,524.
2. **Each step goes to the back of the queue.** Every forge takes a slot from a FIFO queue,
   so a turn that is three steps in waits behind turns that have not started.
3. **The model call holds a compiler.** Parse and tool forges wait behind model calls, and a
   deadline cancels the call by killing the compiler: 34–68 kills per 10 minutes.
4. **Abandoned provider work keeps running.** The provider keeps generating answers nobody
   will read: 36–439 per 10 minutes.
5. **Every step pays a count round trip.** With this adapter it's a full prefill; with a hosted
   API it's an extra round trip and a separate rate limit.
6. **Every forge recompiles and re-verifies its guest.** That's 0.4 s per model step natively.
7. **Failures happen after acceptance, which makes them the costly kind.** `502` and `504` may
   leave a partial transcript, and the API forbids blind retries of them. Only retry a
   `429` if the service refused the request before the turn began
   ([API retry rules](api.md)). Overload turned almost every
   request into the unsafe kind.

## 4. Principles of the best design

| | Principle | Removes loss |
|---|---|---|
| P1 | Admit only what can finish. Refuse the rest with `429 capacity_exhausted` and an honest `Retry-After`. | 1, 7 |
| P2 | Finish started work first. A turn's later steps outrank turns that have not started. | 2 |
| P3 | Never hold one scarce resource while waiting on another. Compilers do CPU work only. | 3 |
| P4 | Cancel what you abandon. Stream provider calls and close them at the deadline. | 3, 4 |
| P5 | Don't pay a remote call for a bound you can compute locally. | 5 |
| P6 | Verify a guest once per (source, profile, compiler, stdlib), not once per call. | 6 |
| P7 | Budget retries globally, not per call, so a slow provider doesn't trigger a retry storm. | 4 |
| P8 | Add capacity at the real bottleneck: provider concurrency, then workers. | the bound itself |
| P9 | Keep the bottleneck busy. Admit by the provider's own queue, not by an extrapolated turn time. Never leave a free slot idle for the sake of fairness. | idle provider (§7.2) |
| P10 | Bound the worst call. Cap output (or thinking) tokens so one call cannot hold a serial provider near the deadline. | 94 s runaway (§7.2) |

P1 matters most for reliability. Under any overload, the service either serves at capacity
or tells the client exactly when to come back. It never produces an ambiguous failure.

## 5. Options for each lever

### 5.1 Admission (P1)

| Policy | How it decides | Strength | Weakness |
|---|---|---|---|
| Fixed concurrency limit | `in_flight < L` | Simple, predictable | `L` must be retuned when the provider or model changes |
| Deadline-predictive | Admit if (queue ahead × mean turn time) + own time < budget | Ties directly to the deadline contract | Needs a service-time estimate; noisy turn mix |
| Adaptive (gradient or AIMD, like TCP Vegas or Netflix concurrency-limits) | Raise `L` while latency stays near its minimum, cut it when latency rises | Follows provider changes with no configuration | More moving parts; needs a sane floor |
| Per-tenant fair share on top of any of these | No tenant takes more than its share of `L` | Isolation between tenants (readiness area 2) | Wastes capacity when only a few tenants are active, unless work-conserving |
| Bounded wait queue | Hold an arriving turn up to `T` seconds in a fair queue, start it when a slot frees, answer `429` after `T` | Work-conserving: a free slot is filled at once, not when a sleeping client returns. Still never refuses after a turn begins | Holds a connection per waiting turn. In v0.5.0's threaded server that is also a thread, and criterion 6 allows only 64 more |

Measured inputs that `L` depends on locally: the provider serves 1 request at a time, and a
turn needs 1.2–2.9 s of provider time. So the latency target, not the throughput target, sets
`L`. Throughput saturates at `L` ≈ 2–3.

What the first policy taught (§7.2):
- **A latency guard fed by whole-turn time is unstable.** The turn-time average cannot tell
  queueing from turns that got slower, and it mixes 5 s and 10 s turn types. Measure what the
  guard protects: the provider's queue depth and its per-call service time. The host-call path
  sees both directly.
- **`429` plus `Retry-After` moves the queue into sleeping clients.** The service cannot wake
  them when a slot frees. Only a server-side wait, however short, is work-conserving.
- **Fairness must be work-conserving.** Refuse a client for being ahead only when a client
  behind it is waiting now.
- **On a serial local provider, keeping it busy is worth little.** With the guard off, the
  provider was 99–100% busy instead of 81–86%. Goodput rose 4%, and median latency rose about
  50% (§7.4). All a work-conserving policy recovers here is the host-side share of a turn.
  Where idle slots are real capacity, as with a hosted API or a batching server, P9 is worth
  more.

### 5.2 Where the model call runs (P3, P4)

| Option | Holds a compiler while waiting | Cancellable | Security change | Effort |
|---|---|---|---|---|
| (a) The host makes the HTTPS call | No | Yes (close the stream) | Egress enforcement and the audit record move from the language to host code. Contradicts "There is no Python provider HTTP path" ([operations.md](operations.md)). The key still never enters guest memory. | Medium: 8 test files, the `_forge` guard, coverage inventory, docs |
| (b) Separate pool of compilers used only for model calls, sized to provider concurrency | Yes, but only from its own pool | No (still kill-to-cancel) | None | Small |
| (c) One sigil-mcp process runs forges on a thread pool. A model call blocks only its own worker. | Only one worker thread | Yes, with the cancel notification, epoch interruption and an HTTP cancel token | None: model calls stay granted, audited forges | Medium in SIGIL (§5.4): measured safe at 94–107 forges/s per process |
| (d) v0.5.0 as shipped | Yes, from the shared pool | No | — | — |

(b) is the best fit for a local, serial provider: 1–2 model-call compilers cost about
250 MiB and stop parse forges waiting behind model calls. Against a hosted API with 35+
calls in flight, (b) needs 35+ compilers (about 4–6 GiB), so it doesn't scale.
(c) is the long-term answer. It scales to hosted-API concurrency inside one process and
keeps the security design whole, so (a)'s security change is never needed.
Measured warning: (a) alone made goodput worse (3.8 vs 4.5 per minute). Removing the compiler cap also removed the only
limit on load. (a) is safe only together with P1.

### 5.3 Token count (P5)

| Option | Provider calls per step | Admission guarantee |
|---|---:|---|
| Count every step (v0.5.0) | 2 | Estimate plus headroom |
| Local upper bound: UTF-8 bytes of the exact request | 1 | Over-reserves, then settles on the receipt |
| Two-tier: local bound, and a provider count only when the bound doesn't fit the remaining turn or daily budget | ≈ 1 | Exact where it matters |

The local bound was prototyped: no count calls, every turn succeeded, and no token-budget overruns.
Over-reserving only affects tenants close to their daily limit; the two-tier option removes
that too. Caveat: a provider whose tool use adds a large hidden system prompt needs a fixed
overhead term; it has to be measured per provider.

### 5.4 Compiler cost, caching and cancellation (P6)

Measured natively on SIGIL `09939979` with a timer-instrumented copy. The scripts, logs and the
cache prototype were never committed and were lost in the same restart.

**Where compile time goes.** For parse_token_count / parse_reply:
- **The Lean CSIR v9 verifier:** one uninterruptible FFI call that takes 110 / 200 ms, **82–85%**
  of `check_ms`. It costs about 90 µs per KB of CSIR, and CSIR is about 35× the source size.
- **Z3:** 0.9 / 1.0 ms, under 1%. A solver-off build was within noise.
- **The rest of the front end:** about 5 ms.
- **A fixed 4.2 ms per compile** spent re-hashing the 1.8 MB embedded Lean checker. It's constant
  for a build, so it can be memoized.
- **Most of the compiled source is stdlib.** 98% of parse_token_count's 37 KB is the composed json
  library. parse_reply is at 84% of the 64 KB source cap.

**A verified-guest cache is sound in-process: small change, low risk.**
- The artifact depends only on the exact source, the host profile and the build itself.
- Grants, fuel, input and `http_timeout_ms` are not compile inputs. They are checked per call
  at execution. `solver_verified` is a property of the program, not of the grants.
- Compile and execute are already separate stages (`CompileResult` then `execute_ephemeral`).
- 240 concurrent compiles produced identical fingerprints.
- A 15-line prototype keyed on (host profile, SHA-256 of the source), plus a multi-entry Wasmtime
  module cache, took warm forges from 121 / 215 / 5.3 ms (parse_token_count / parse_reply /
  list_dir) to **0.2 / 0.4 / 0.2 ms**.
- To keep the security claims:
  - cache only results this process derived itself;
  - re-apply the R817 gate on the cached verdict;
  - never accept artifacts from the client;
  - keep the cache in memory. A disk or shared cache needs build identity plus integrity
    protection.

**Concurrency in one process: medium change, low-to-medium risk.**
- Today the server loop is strictly serial, and `notifications/cancelled` is dropped.
- The compiler is re-entrant in practice: Z3 contexts are per call, globals are thread-local or
  mutexed, and Lean is initialized once.
- A threaded harness measured 94–107 forges/s at 16–24 threads, with identical results. Lean's
  thread safety is empirical, not documented.
- Needed:
  - a worker pool and id-tagged responses;
  - the cancel notification;
  - Wasmtime epoch interruption (only fuel exists today);
  - an HTTP cancel token for a guest blocked on the network.
- A compile can't be interrupted (it's the Lean call). Cancelling one means discarding its
  result, which takes at most about 250 ms.

**Process weight.**
- **Threads:** 27 on a 24-core host is cores + 3. Most are idle rayon workers from Wasmtime's
  parallel Cranelift compilation. `parallel_compilation(false)` removes them, which matters for
  the harness's thread-growth bound.
- **Memory:** about 107 MB steady, mostly retained high-water pages from the largest guest
  compiled so far. It grows with that guest: 23 MB after list_dir, 90 MB after parse_reply.
- **Start-up:** spawning a compiler costs about 4 ms.

### 5.5 Provider capacity (P8)

- **This Mac's Inkling:** about 29–40 turns/min at session start whatever the setting. That
  falls to about 10 after 20 minutes of sustained load (§7.4), so it can't qualify 50 clients.
- **A hosted API:** concurrency limited by account rate limits, not one GPU. P1 still applies,
  sized to the rate limit.
- **A batching server** (continuous batching): aggregate throughput grows with concurrency.
  That needs a serving stack and model build that batch; Ollama's MLX runner doesn't today.

## 6. Recommendations from the Inkling experiments

1. **Admission and count bound** in sigil-pi (P1, P5, P7, P9, P10). This works with any provider
   and needs no security change. Use a bounded, fair wait queue sized by the provider's own
   queue depth, and an output-token cap that fits the deadline. Measured with a first policy:
   every admitted turn succeeded and every refusal was retry-safe (§7.1). With the latency
   guard off, the provider stayed saturated, but goodput rose only 4% while latency rose about
   50% (§7.4). So keep a latency target, and measure it at the provider's queue rather than
   from whole-turn time.
2. **Verified-guest cache in SIGIL** (P6): small, low risk. It removes about 30% of every turn's
   time and makes compiler slots nearly free. Also memoize the 4.2 ms checker hash and turn off
   parallel Cranelift compilation.
3. **A separate model-call compiler pool** in sigil-pi (option (b)), plus
   finish-started-work-first priority (P2). This is a near-term step that keeps the security
   design.
4. **Concurrent sigil-mcp with real cancellation** (option (c), P4): medium change in SIGIL. One
   process serves many model calls without blocking parsing, and a deadline cancels instead of
   killing. This replaces (b) and makes the host-HTTP option (a) unnecessary.
5. **Provider capacity and multiple workers** (P8): the only step that moves the bound itself.

## 7. Experiments

The scripts are in [`bench/`](../bench/README.md), which also says how to run them. The
benchmark prototype is `bench/serve_supremum.py`, and its levers can be combined:
- `hostcall`
- `nocount`
- `admit`, whose policy is `bench/admission.py`
- `noguard`, which turns that policy's latency guard off, leaving a fixed limit of 3 turns

Provider-side numbers come from Ollama's own log: `bench/ollama_busy.py` (busy time and
per-call service time) and `bench/ollama_calls.py` (prefix-cache result, prefill and decode
per call).

The experiments used a copy of the harness that honored `Retry-After` and counted
refusals separately. The benchmark driver now uses [the repository harness](../scripts/load_test.py)
directly. The numbers support comparisons only.
Use the unmodified qualification harness and its [scoring rules](capacity.md) for a gate run.

### 7.1 Admission, 50 clients, one hour

Run on 2026-11-29, 20:17–21:18 UTC, with levers `hostcall,admit,nocount` and Inkling on
:11434, digest `4645c417…` before and after.

The policy:
- at most provider slots + 2 = 3 turns in flight;
- refuse a turn whose expected latency is over 15 s;
- strict round-robin by session;
- a jittered `Retry-After`.

| | v0.5.0, 10 min | Host call, 10 min | Admission, 3 min | Admission, 60 min | Guard off, 60 min (§7.4) |
|---|---:|---:|---:|---:|---:|
| Measured turns that succeeded | 50 / 275 | 41 / 386 | 78 / 78 | **816 / 816** | **859 / 859** |
| `502` / `504` | 39 / 186 | 238 / 107 | 0 / 0 | **0 / 0** | **0 / 0** |
| `429` refusals (retried, not measured) | — | — | 1,449 | 15,319 | 16,126 |
| Turns/min | 4.5 | 3.8 | 25.7 | 13.6 | 14.2 |
| Single-step latency p50 / p95 | 120.0 / 120.0 s | 60.1 / 120.1 s | 4.2 / 6.6 s | 4.7 / 13.3 s | 6.9 / 17.6 s |
| Tool latency p50 / p95 | 120.0 / 120.3 s | 60.1 / 120.1 s | 8.5 / 11.2 s | 9.4 / 22.7 s | 14.1 / 33.7 s |
| Compiler kills | 34 | 0 | 0 | 0 | 0 |
| Provider answers discarded | 36 | 439 | 0 | 0 | 0 |
| Provider calls in flight, peak | 8 | 143 | 3 | 3 | 3 |

**Admission prevented HTTP errors on accepted turns in these runs.** The prototype
reported every refusal as retry-safe. The answer checks below still found errors.

The hour still failed three criteria:
- every client got 16–17 successes, against a floor of 26;
- 8 tool-profile turns called no tool;
- 1 continuity check failed.

The last two are Inkling's answers, not admission. The guard-off hour failed two criteria:
17–18 successes per client, and 3 tool turns that called no tool.

### 7.2 Why throughput fell during the hour

Each 10-minute window below comes from the service log, using the 5-second `/v1/metrics` poll as
the clock. "Turns in flight" is the sum of turn durations divided by the window (Little's law).
The first window includes the 50 setup turns.

| Minutes | Turns/min | Median latency | Mean turns in flight | Time the guard could not go from 1 turn to 2 (average over 7.5 s) |
|---|---:|---:|---:|---:|
| 0–10 | 29.2 | 5.6 s | 3.0 | 21% |
| 10–20 | 18.0 | 6.7 s | 2.4 | 54% |
| 20–30 | 11.8 | 7.1 s | 1.8 | 64% |
| 30–40 | 9.5 | 7.8 s | 1.5 | 82% |
| 40–50 | 9.5 | 8.0 s | 1.6 | 78% |
| 50–60 | 8.5 | 7.8 s | 1.4 | 86% |

Throughput fell 3.4× while latency rose only 1.4×. That looked like lost concurrency. But the
guard-off hour fell almost as far (3.1×) with 3 turns in flight throughout (§7.4), so most of
the loss is the provider slowing down.

1. **The latency guard gets stuck at one turn.** It predicts the latency of one more turn as
   `turn_seconds × (L + 1) / L`.
   - At `L = 1` that is 2 × `turn_seconds`, so a second turn needs an average of at most
     7.5 s. At `L = 2` it is 1.5 ×, so a third needs at most 10 s.
   - Between 7.5 s and 10 s the guard keeps 2–3 turns only while it already has 2. Once it
     drops to one, it stays there until the average falls back under 7.5 s. Above 10 s it
     holds one.
   - Tool turns alone have a 9.4 s median, so the mixed average crossed 7.5 s within 20
     minutes and mostly stayed above it.
   - With one turn at a time, the provider idles during that turn's compile, parse and tool
     steps, and from the end of a turn until a refused client comes back.
   - That cost less than it looked: the provider was still 81–86% busy in the last half hour
     (§7.4).
2. **Each turn's provider time grew.** Replaying the run's final transcripts one call at a
   time (`bench/late_service_probe.py`) gave 2.85 s for a single-step turn and 3.76 s for a
   tool turn, against 1.2 s and 2.9 s at session start. That replay understated the run by
   about 1.7×. It ran on a rested machine, and 14 of its 64 calls hit the prefix cache, which
   no call in the run did. An estimate built on it said the provider was idle about half of
   the last half hour. Ollama's log shows it was 81–86% busy. §7.4 has the run's own per-call
   costs.
3. **A runaway call exists.** One replay call (`bench/history_probe.py`) generated the full
   16,000-token `max_tokens` and took 94 s. Every other call took at most 7 s.
   - None ran away during the run; the longest provider call was 27 s.
   - On a serial provider, one such call stalls every client for 1.5 minutes, close to the
     120 s deadline. That is the reason for P10.

### 7.3 What this hardware allows

These are estimates, built from the per-call costs measured in §7.4:
- 1.6 provider calls per turn;
- prefill at about 1,400 tokens/s, over a history that grows about 70 tokens per turn;
- about 120 output tokens per call.

At turn `k` a turn then costs about 2.3 s + 0.08 s × `k` at the rested decode speed (about 95
tokens/s). At the slowed speed (about 50 tokens/s) it costs about 4.1 s + 0.08 s × `k`. The
slowed figure predicts 5.5 s at turn 17, against 5.7 s measured.

- **Rested all hour, 26 turns for each of 50 sessions needs about 4,300 s of provider time,**
  including setup. That is more than the hour holds. A perfect schedule would give about 22
  per client.
- **As the provider actually ran, saturated all hour, it gave 17–18 per client** (§7.4). That
  was the highest sustained throughput measured with this configuration.

So the floor is out of reach here by about 1.5×. On this machine the decode slowdown is a
bigger lever than scheduling.

An earlier version of this section predicted about 24 per client from a work-conserving
policy. The guard-off hour tested that and got 17–18. The prediction rested on the replay
service times that §7.2 corrects.

### 7.4 Guard off, 50 clients, one hour

Run on 2026-11-29, 22:00–23:01 UTC, with levers `hostcall,admit,nocount,noguard`, digest
`4645c417…` before and after. Ollama logged 1,455 `/v1/messages` calls in the run's span, and
the adapter counted 1,455, so no other traffic reached the provider. The guarded hour matches
the same way: 1,374 and 1,374. Both hours ran on a freshly loaded runner with `parallel=1`.

**Provider busy** is the union of each call's time in Ollama, `[end − latency, end]`. That is
exact for a server that serves one call at a time.

| Minutes | Turns/min (guarded / off) | Median latency | Mean turns in flight | Provider busy |
|---|---:|---:|---:|---:|
| 0–10 | 29.2 / 28.8 | 5.6 / 5.4 s | 3.0 / 3.1 | 97% / 99% |
| 10–20 | 18.0 / 19.4 | 6.7 / 8.1 s | 2.4 / 3.0 | 94% / 99% |
| 20–30 | 11.8 / 11.2 | 7.0 / 13.8 s | 1.8 / 2.9 | 86% / 99% |
| 30–40 | 9.5 / 10.6 | 7.8 / 13.9 s | 1.5 / 2.9 | 84% / 100% |
| 40–50 | 9.5 / 11.2 | 8.0 / 13.7 s | 1.6 / 2.9 | 83% / 99% |
| 50–60 | 8.5 / 9.3 | 7.8 / 16.4 s | 1.4 / 2.9 | 81% / 100% |

- **Keeping the provider busy bought 4%.** Goodput was 14.2 against 13.6 turns/min, and each
  client got 17–18 successes against 16–17. In exchange, median latency rose 47% for
  single-step turns and 50% for tool turns. Tool p95 was 33.7 s, still far inside the 120 s
  deadline.
- **The guard-off hour hit the slowdown about 5 minutes sooner:** 19.6 minutes after the
  runner loaded (738 calls), against 24.7 (860 calls) for the guarded hour. That is why the two
  are level in minutes 20–30.

**Per call, guard-off hour.** These come from the runner's prefix-cache, prefill and
speculative-decode log lines. The guarded hour is within a few percent.

| Minutes | Prompt tokens (median) | Prefill | Decode | Output tokens (mean) | Decode speed (median) |
|---|---:|---:|---:|---:|---:|
| 0–10 | 312 | 0.30 s | 1.16 s | 112 | 99 tok/s |
| 10–20 | 671 | 0.47 s | 1.33 s | 107 | 89 tok/s |
| 20–30 | 919 | 0.62 s | 2.58 s | 128 | 49 tok/s |
| 30–40 | 1,119 | 0.71 s | 2.78 s | 136 | 49 tok/s |
| 40–50 | 1,294 | 0.85 s | 2.26 s | 116 | 50 tok/s |
| 50–60 | 1,461 | 0.95 s | 2.90 s | 132 | 45 tok/s |

- **No call hit the prefix cache:** 0 of 2,829 calls across both hours. With 50 sessions
  interleaved on one slot, every call re-reads its whole history. The replay probes got hits
  because they asked the same session twice in a row.
- **Decode speed halves in a step, not a slope.** The 2-minute medians run 85–100 tokens/s,
  then 44–61 from minute 18–20 on.
  - Short and long prompts slow alike. Late in the run, prompts under 800 tokens decoded at
    44–51 tokens/s. A rested runner decoded 1,400+ token prompts at 91.
  - Speculative drafting (1.8–2.1 accepted draft tokens per decode step) and prefill speed
    (1,100–1,550 tokens/s) stay flat. So the slowdown is in the decode step itself.
- **Rest restores it.** The same runner process (same pid, no reload in the log), after 5
  idle minutes, decoded at 72–92 tokens/s.
- **It isn't heat that macOS reports.** The machine is a Mac Studio, M3 Ultra, 96 GB.
  `pmset -g therm` has no thermal or performance warning on record, the system reported
  thermal pressure 0 at 14:58, and Low Power Mode is off.
- **Memory pressure coincided with the slowdown.** §7.5 shows how the timing changed
  when the runner restarted under load.
- **Ollama picks parallelism every time it loads the model,** from free memory: `parallel=2`
  at 13:25 and `parallel=1` at 12:12 and 13:58. A gate run should pin `OLLAMA_NUM_PARALLEL`
  so runs stay comparable.

**What it means.** On this Mac the provider, not the admission policy, sets the rate. A
work-conserving policy reaches the bound, but here it gains little and costs latency. The
levers left on this machine, largest first:
1. the decode slowdown, worth about 2× in the second half of a run;
2. re-reading history, a fifth to a quarter of a late call;
3. reply length, capped per P10.

### 7.5 Where the slowdown comes from

Allocated GPU memory reached 96–97 GiB as decode speed roughly halved. Restarting
the runner reduced allocations and delayed the slowdown. Growth in MLX's buffer
cache is one hypothesis. The experiments did not measure that cache directly.

**First run: 50 clients, 25 minutes.** Run on 2026-12-08, 15:32–15:58 PST, with levers `hostcall,admit,nocount,noguard` and digest
`4645c417…` before and after. The model was loaded fresh with `parallel=1`, and one runner
process (the same pid) served the whole run. Ollama logged 828 calls during the load.

`bench/gpu_watch.py` sampled every 5 s what macOS shows without sudo:
- GPU utilization and GPU driver memory, from `ioreg`;
- `vm_stat`;
- processes over 20% CPU.

GPU clock and power need `sudo powermetrics`, which did not run, so they were not recorded.
All 484 measured turns succeeded (19.4 turns/min). Each client got 9–10 against a pro-rated
floor of 11, and 2 tool turns called no tool.

| Minute | Decode (median) | GPU busy | GPU memory in use | GPU memory allocated | Compressed | Swap-outs |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 95 tok/s | 96% | 24.9 GiB | 46 GiB | 7.6 GiB | 0 |
| 4 | 92 | 96% | 24.6 | 59 | 14.7 | 0 |
| 8 | 94 | 96% | 24.5 | 60 | 25.8 | 0 |
| 12 | 89 | 95% | 24.3 | 70 | 34.6 | 0 |
| 16 | 85 | 96% | 24.3 | 81 | 39.1 | 3.0 GiB/min |
| 19 | 81 | 96% | 23.5 | 96 | 39.6 | 4.4 GiB/min |
| 20 | 70 | 84% | 23.3 | 97 | 40.0 | 7.2 GiB/min |
| 21 | 52 | 82% | 23.5 | 98 | 40.2 | 1.2 GiB/min |
| 23 | 49 | 76% | 23.3 | 100 | 40.0 | 5.1 GiB/min |
| 25 | 52 | 79% | 23.2 | 100 | 40.0 | 1.2 GiB/min |

- **The slowdown came back at minute 20.** Decode ran at 95 tokens/s in the first 10 minutes,
  83 in minutes 15–19, and 52 in minutes 21–25. The guard-off hour stepped down 19.6 minutes
  after its runner loaded.
- **It starts as GPU memory fills the machine.**
  - Memory the GPU was actually using stayed at 23–25 GiB throughout.
  - Memory the GPU driver had *allocated* grew about 2.5 GiB a minute, from 46 to 97 GiB. The
    step came as it passed the Mac's 96 GiB of RAM.
  - On the way there, macOS compressed other memory (7.6 → 40 GiB by minute 15) and then
    started swapping (from minute 16). The run wrote 98 GiB to swap, counting the 5-minute
    rest after the load.
  - Allocated memory the GPU isn't using is what MLX's buffer cache looks like: MLX keeps
    freed buffers for reuse. By default its limit is MLX's memory limit, which is larger than
    the recommended GPU working set.
  - Ollama 0.40.19 calls MLX's `clear_cache` and `set_wired_limit`, but not `set_cache_limit`,
    and has no setting for it.
  - `ioreg` reports the whole GPU, not one process. So on its own this is a close match in
    time. The reload test below gives further evidence about the runner's contribution.
- **The GPU waits rather than only running slower.** GPU busy fell from 96% to about 80% at
  the step. A lower clock alone would keep the GPU busy. Idle time accounts for about 40% of
  the drop, in log terms. The rest is slower work while busy, which could be the clock or
  memory stalls.
- **But one idle minute restores the speed while memory stays full.** One minute after the
  load stopped, three probe calls decoded at 92 tokens/s. At that moment allocated GPU memory
  was still 98 GiB, compression 40 GiB, and macOS was swapping about 11 GiB a minute. So full
  memory does not slow every call. Either the slowdown needs back-to-back calls on top of full
  memory, or it comes from something an idle minute resets, such as GPU clocks or temperature.
- **Other processes don't explain it.** Comparing the 5 minutes either side of the step:
  - `syspolicyd` went from 18% to 27% CPU on average;
  - the Docker VM went from 23% to 18%;
  - the only newcomers were other sessions' SIGIL test binaries, at 10–13%.

**Reload test: 50 clients, 42 minutes, runner restarted at minute 15.** Run on 2026-12-08,
16:21–17:05 PST, same levers and digest, with `bench/knee_run.sh nopm dur=2520 reload=900`.
- **The restart:** at minute 15 the script asked Ollama to unload Inkling. Under steady load
  Ollama kept the runner, because each new call brings its own keep-alive. After 30 s the
  original script sent the runner SIGTERM. The [current benchmark](../bench/README.md#optional-inkling-reload)
  drains its own calls and verifies a model-specific unload through Ollama's API. It never
  signals an Ollama process, so timings from the two procedures can differ.
- **The new runner** was serving 3 s later. Two provider calls failed with `500`, but no
  measured turn failed: 801 of 801 succeeded, 19.1 turns/min, 16 per client against a
  pro-rated floor of 18.
- **A confound:** the new runner chose `parallel=2` (the first chose 1), so per-call decode
  speed after the restart mixes calls that shared the GPU with calls that ran alone. The
  table therefore uses output tokens per minute across all calls. The change in parallelism
  can also affect aggregate throughput.

| Minute | Output tokens/min (2-min window) | GPU busy | GPU memory allocated | Compressed | Runner |
|---:|---:|---:|---:|---:|---|
| 0 | 4,868 | 97% | 46 GiB | 4.6 GiB | first |
| 8 | 4,178 | 97% | 70 | 23.0 | first |
| 14 | 3,745 | 96% | 84 | 39.5 | first; swapping from minute 13 |
| 16 | 4,284 | 95% | 55 | 0.9 | restarted at 15.6 |
| 20 | 3,968 | 95% | 84 | 20.2 | second |
| 26 | 4,621 | 95% | 85 | 30.5 | second |
| 30 | 3,076 | 95% | 90 | 38.6 | second |
| 32 | 2,381 | 80% | 97 | 40.5 | second |
| 36 | 2,347 | 77% | 97 | 40.2 | second |
| 40 | 2,404 | 93% | 96 | 39.0 | second |

By the same measure, the first run went from 3,700–5,000 output tokens/min to 2,300–2,700 at
minute 20.

- **The step moved with the restart.** It came at minute 32, 16.5 minutes after the restart,
  not at minute 20. Through minutes 16–31 the GPU stayed 95% busy at full output, and the gap
  at the restart was 3 s. GPU clocks and temperature went unmeasured, so the experiment
  cannot rule out a thermal contribution.
- **Memory fell on restart.** Compressed memory fell from 38 GiB to 0.9 GiB and allocated
  GPU memory from 84 to 55 GiB. Both figures are system-wide.
- **The step comes at the same memory level each time.** In both runs it arrived as allocated
  GPU memory reached 96–97 GiB and compression reached about 40 GiB. Swapping alone is not
  enough: the first runner swapped from minute 13 and was still at full speed at minute 15.
- **Still open:** why one idle minute restores speed while memory stays full (first run,
  above). One possibility is that only steady back-to-back calls keep the runner faulting
  pages it needs. These runs can't tell.

**What it means.**
- The single restart interrupted two provider calls. We did not test periodic restarts.
  Even the rested-speed estimate in §7.3 gives about 22 successes per client, below 26.
- To test the cache hypothesis, hold runner parallelism constant, vary the MLX cache
  limit and measure GPU clocks, temperature and memory alongside throughput.
