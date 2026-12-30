# sigil-pi v1 launch-capacity declaration

This is a proposed engineering envelope, not launch evidence and not yet a product-owner
forecast. It becomes the v1 capacity commitment only when an accountable product owner
approves or replaces the forecast, and a digest-bound qualification run passes against the
exact release candidate. `docs/product-readiness.md`, in the repository at this release's version tag, remains authoritative.

## Proposed launch load

| Property | Proposed v1 value |
|---|---:|
| Forecast peak | 25 simultaneously active turns |
| Mandatory qualification target | 50 concurrent clients (`max(2x forecast, 50)`) |
| Test duration | 60 continuous minutes |
| Product workers | 1 process, 4 pinned SIGIL runtime connections (default pool) |
| Tenant distribution | at least 25 credentials, no more than 2 active clients per tenant |
| Traffic mix | 50% single-step turns, 50% turns that must invoke `list_dir` |
| Session pattern | the same two external session names reused in every tenant |

The one-worker topology is intentional: current metrics are process-local rather than
aggregated. Each connection serializes compilation. By default each also serializes
execution. The opt-in `PI_MODEL_IO_PER_COMPILER` allows independent HTTP forges to
overlap on that connection. Record its effective value alongside the pool size. The qualification must measure queueing with the exact
pool size, model HTTP timeout and token ceiling recorded in metrics; a two-client regression
check does not establish the 50-client capacity target. A multi-worker launch declaration requires
aggregate/per-worker metrics and a new qualification run.

A compiler holds about 7 MiB idle and about 120 to 130 MiB once it has served turns (measured
2026-11-15 on macOS arm64 with SIGIL 09939979; current resident memory, not peak). Four
compilers can reach the 512 MiB growth bound by themselves. Fifty independent
compiler processes would need about 6 GiB. Concurrent I/O lets us measure the
same offered load with four compiler processes. The target stands (decided 2026-11-15): the memory bound is to be
re-declared from the peak resident memory that the 60-minute run measures at 50 clients, with
its margin stated. Until then the 512 MiB bound stays as declared. The verifier includes the host
and all compiler processes from before setup.

## Conjunctive pass criteria

A run passes only if every condition below is true:

1. It uses the exact candidate identified by a lowercase SHA-256 digest, runs for at least
   3,600 seconds, offers at least 50 concurrent clients, and names the person who approved
   the 25-turn forecast. The report records the provider endpoint's host, the model and every
   limit the service reports in force (`effective_settings` in `/v1/metrics`); a service that
   reports none, or whose settings change during the run, cannot pass.
2. Total non-success response rate is strictly below 0.5%. Transport failures, malformed
   responses, stable 4xx responses, and 5xx responses all count as failures. A `429` refused
   before its turn began is not a measured response: the API defines it as rejected before
   the requested operation begins (`docs/api.md`), so its client waits its `Retry-After` and
   asks for the same turn again, and the report counts the refusal apart, by error code, for
   each profile and each client. Such a refusal names its error code and carries none of the
   turn's telemetry headers. An empty or malformed header still counts as present.
   The harness always counts `turn_token_budget_exhausted` as a failure even if headers
   are missing. A `429` from inside a turn carries that telemetry and is a failure: the
   turn's token ceiling (`turn_token_budget_exhausted`) or a daily token quota reached
   between model attempts, after the user message and completed steps were saved. So is a
   `429` that names no error code. Refusing turns cannot stand in for serving them: every
   client must still complete its floor of successful requests (criterion 7).
3. The worse of the two traffic profiles has queue-wait p95 strictly below 2,000 ms. Latency
   and queue p50/p95/p99 are reported separately for single-step and tool-using turns using
   nearest-rank percentiles rounded to 1 ms.
4. Every tool-profile turn invokes at least one tool and no single-step turn invokes a tool.
5. Every session-continuity check recalls its own opaque setup marker; no reply contains a
   marker belonging to another tenant/session. Setup, continuity, tool, or isolation failure
   is disqualifying.
6. The measured process remains within all provisional bounds: peak-memory growth at most
   512 MiB, at most 64 additional threads, at most 256 additional open file descriptors,
   state growth at most 10 GiB, audit growth at most 512 MiB, and disk free space never below
   20%.
7. Every authenticated resource sample succeeds, every turn contains queue/tool/retry
   telemetry, every load client is still issuing requests at the deadline, by its own
   account, and terminates after the run; and every client completes at least one successful
   request for each 135 seconds of the planned run (26 over the hour).
8. The first turn after a compiler replacement pays one spawn plus one handshake (~16 ms
   measured locally) out of its own budget and therefore has a different latency profile;
   `sigil_pi_runtime_unhealthy_replacements_total` must not climb during a qualifying run.
   The harness reads `runtime_unhealthy_replacements_total` with every resource sample; a
   sample without it, a rise, or a counter that goes backwards fails the run.

These are initial engineering bounds and need operations approval before they become release
limits. Passing them does not replace the 30-day pilot SLOs, security review, recovery drills,
or approval of the implemented tenant quota values and reservations.

## Turn admission

The [Glimmer admission qualification](evidence/load-measurement-glimmer-admission.md)
passed on a local engineering build with all 50 clients active for an hour. All 6,500
measured turns and 675 recall checks succeeded. The 50 sessions fit the configured
provider capacity. Separate regression tests exercise overlapping turns and fair retries.

v0.5.0 began every turn it was asked for. Against local Inkling, which serves one model call
at a time, the 50-client hour then queued every turn behind the provider until the 120 s
deadline (`docs/evidence/load-measurement-0.5.0.md`). The product now refuses a turn before it
begins when one more would only queue (`TurnAdmission` in `product_service.py`; settings in
`docs/operations.md`, the API contract in `docs/api.md`):

- **Capacity.** At most `PI_PROVIDER_SLOTS + PI_EXTRA_IN_FLIGHT_TURNS` turns are in flight
  across interactive and scheduled work in one service process. The provider count defaults
  to the explicit llama.cpp slot count when routing is enabled and to one otherwise. Two
  extra turns cover time spent compiling and running tools. Each session may hold one ticket.
  An overlapping request for that session receives a retry delay based on mean turn time.
  It holds no quota, slot or place in line. Other sessions can still use free slots.
  There is no latency guard: a turn's latency is bounded by the turns that
  can be in flight ahead of it, and by the hard turn deadline.
- **Fairness**, by tenant and then by session within the tenant. No turn is admitted to a
  tenant ahead of a tenant waiting for a slot, nor to a session ahead of one of its tenant's
  sessions that waits. Fairness is owed only while turns are contended: when contention
  begins every key starts level, so turns taken while nobody waited are never held against
  anyone, and a key that was away is lifted to where the line stands, owed nothing for the
  time it was gone. Where the line stands is the highest its lowest count has been while
  contention lasts, so a newcomer starts level with the line, not with a key that is owed
  turns. Being away only lifts: a key that left while ahead keeps its lead, so staying away
  does not forgive turns it took while others waited. A key still present keeps its count, so
  a client whose only turn was in flight is owed the turns others took meanwhile.
- **Retry-After.** A key ahead of the line is told the turns it owes at the time a turn takes
  to leave (a moving average of admitted turns over the turns in flight, by Little's law),
  capped at the turn deadline. A key in line is told a random whole number of seconds up to
  twice its expected wait, spread over the line so that the line as a whole returns about
  eight times for each slot that frees.
- **Refusal.** A chat turn is `429 capacity_exhausted`, before the quota store reserves
  anything. A scheduled turn is held back: its schedule stays due, and is not looked at again
  until the Retry-After a client would have been told. An admitted turn that never begins (the
  quota store refuses it, the service starts draining, it waits out its deadline for its own
  session) gives its admission back, charging no one and teaching the average nothing.

### Why there is no latency guard

The bench prototype also refused a turn when one more was expected to take longer than 15 s,
by Little's law on the average turn: `turn_seconds * (L + 1) / L`. That average cannot tell
queueing from turns that got slower. As session history grew, turns grew costlier with no
queueing at all: provider time per turn rose from 1.2 to 2.85 s single-step and from 2.9 to
3.76 s for a tool turn, all of it in output tokens, with Ollama's prefix cache serving the
input. A second turn needs an average of at most 7.5 s, a third at most 10 s, so once in-flight
fell to one it could not climb again. Over the measured hour the mean in flight fell from 3.0
to 1.4 and throughput fell 3.4 times while median latency rose 1.4 times; in minutes 50 to 60 the
provider did about 280 s of work in 600 s. The provider was not saturated: the guard set the
rate. A guard that protected the deadline without this would need the provider's own queue
depth and per-call time, which the host cannot see while the model call is made inside the
forge. It belongs with the host-made model call of the capacity plan. Until then the cap,
which bounds what can queue ahead of a turn, and the hard deadline are the bound. The cost
falls on a provider much slower than this one: turns that would have been refused queue and
take longer, inside the deadline (modelled below).

How the other open points of the bench prototype were settled:

1. *Fairness unit.* Tenant first, then session. Keyed by session alone, a tenant with six
   sessions took 6 of every 11 turns from five single-session tenants
   (`tests/test_fair_turn_admission.py`). In the qualification's shape, two sessions in every
   tenant, either unit gives every client the same share.
2. *Configuration.* Two settings, `PI_PROVIDER_SLOTS` and `PI_EXTRA_IN_FLIGHT_TURNS`, both
   reported in `effective_settings`.
3. *Memory.* A key not heard from for longer than the longest wait it could have been told
   plus the 5 s grace is forgotten once what is kept has doubled: at most about twice as many
   entries as sessions heard from in the last two minutes.
4. *Rate limiting.* Refusals count against the per-tenant 60 requests per minute, so the line
   is spread over its length rather than told one slot's time. See the modelled figures below.
   A per-tenant pacer that guaranteed half the limit was tried and rejected: strict fairness
   waits for the keys it paces, and it cost a third of the throughput.
5. *Where the check sits.* In both turn paths, after authentication, the request-rate count,
   the scope and body checks (so a malformed request is still `400`) and before the quota
   store. Each path calls admission before anything is reserved, which a guard in
   `tests/test_guards.py` holds, with a second guard that an idle session gets a free slot
   while nobody waits.

Fairness is work-conserving at the provider, not strictly at every slot. A `429` moves the
wait into sleeping clients, which the service cannot wake when a slot frees, and a key ahead
is refused while a key behind it sleeps until its Retry-After. The extra turns in flight cover
those gaps: modelled with growing turn costs, the provider stays 99% busy with 2.83 of 3 turns
in flight, where a plain cap without fairness keeps 2.99. Only a server-side wait, holding an
arriving turn briefly in a fair queue, never leaves a slot empty while a turn waits. It holds
a thread per waiting turn in v0.5.0's threaded server, against the 64 additional threads
criterion 6 allows, and is not built.

### What is measured and what is modelled

The bench prototype, guard and all, hooked in by monkeypatching, ran a real 60-minute,
50-client hour against local Inkling: 816 of 816 measured turns succeeded at 13.6 turns/min,
p50/p95 4.7/13.3 s single-step and 9.4/22.7 s tool-using, every client 16 or 17 successes,
about 19 `capacity_exhausted` refusals per success. The product controller has not served a
real hour. These are modelled figures for both, from one run of an event-driven model of that
hour: 25 tenants of two clients, one serial provider, 1 s a turn away from it (3 s where
turns grow), 60 requests per minute per tenant, five seeds each. The prototype's jitter is
unseeded, so its figures move slightly between runs. Where the model's provider grows
costlier as the measured one did, it comes close to the measured prototype hour: 14.3
turns/min against 13.6, and 17 successes for the fewest client against 16. Elsewhere its provider is faster than the one measured,
so compare the two controllers, not the absolute rates:

| Scenario | Controller | Turns/min | Latency p50 / p95 | Refusals per success | Busiest tenant-minute | Fewest successes per client |
|---|---|---:|---:|---:|---:|---:|
| Turn costs grow 2.5x over the hour | prototype | 14.3 | 7.5 / 12.9 s | 18.8 | 50 | 17 |
| | product | 18.0 | 8.7 / 16.8 s | 8.9 | 26 | 21 |
| Fixed costs (1.2 to 2.9 s of model time a turn) | prototype | 30.2 | 5.2 / 8.4 s | 15.1 | 57 | 36 |
| | product | 30.1 | 5.2 / 8.4 s | 8.3 | 30 | 35 |
| Provider 3x faster | prototype | 99.2 | 1.5 / 2.5 s | 9.1 | 64, rate-limited | 116 |
| | product | 98.2 | 1.5 / 2.5 s | 6.4 | 54 | 117 |
| Provider 10x faster | prototype | 247.8 | 0.6 / 0.9 s | 4.5 | 64, rate-limited | 289 |
| | product | 235.0 | 0.6 / 0.9 s | 4.8 | 64, rate-limited | 278 |
| Provider 5x slower | prototype | 5.0 | 10.7 / 15.4 s | 30.4 | 49 | 5 |
| | product | 6.0 | 26.1 / 41.9 s | 11.6 | 20 | 7 |
| 48 clients join two after 15 min (counted after) | prototype | 30.2 | 5.2 / 8.4 s | 14.6 | 53 | 1 |
| | product | 30.2 | 5.1 / 8.3 s | 8.2 | 35 | 27 |

A provider ten times faster than local Inkling turns slots over faster than whole-second
Retry-After can express. A tenant's two waiting clients can then reach its rate limit under
either controller.

### Measuring turn admission against the product

For a separate serial Inkling measurement, replace the bench hook with the product itself.
The current harness retries pre-turn refusals after `Retry-After` and counts them separately.
Historical Glimmer comparisons use the original pinned harness, which counts every `429`
against the result.

1. Build a candidate from the merged change, its digest recorded, and run it as the
   qualification runs it: one worker, `PI_COMPILER_POOL_SIZE=4`, and the endpoint, model and
   token limits of the 2026-11-28 measurement. `PI_PROVIDER_SLOTS=1` and
   `PI_EXTRA_IN_FLIGHT_TURNS=2`, so the report's `effective_settings` show both.
2. Preflight as before: Inkling up, a two-client smoke run (`--smoke-test`), and a check that
   `capacity_exhausted` refusals reach the client with a `Retry-After`.
3. Run `scripts/load_test.py` for 3,600 s with 50 clients, 25 tenants of two, the mixed
   profile, against the local provider.
4. Compare with the bench hour. Every measured turn should succeed. Turns in flight should stay
   near 3 all hour, where the bench fell to 1.4 (sum the turn durations in each 10-minute
   window of the service log). Expect about 20 turns/min and about 24 successes per client
   (the bench analysis's estimate at 95% provider use), against 13.6 and 16 to 17. Check the
   per-client spread (within one or two), p50/p95 by profile, and `capacity_exhausted`
   refusals per success, expected about half the bench's 19, from the harness's `refusals`
   and the service's own `error_classes` in `/v1/metrics`. The busiest tenant-minute, from the
   requests the harness counts, should be well under 60, with no `rate_limited`. Memory,
   threads and descriptors should stay within their bounds.
5. Record it as a measurement, not qualification, with what limits it. On this Mac, 26
   successes for each of 50 clients needs about 3,700 s of provider time in the hour, more
   than the hour holds, so criterion 7 needs the provider capacity steps of the plan, and the
   floor is not to be read as met by refusing turns. Note any model call that runs to the
   output cap: one replayed call generated all 16,000 tokens and took 94 s, which on a serial
   provider stalls every client for most of the turn deadline.

## Qualification procedure

Create a `0600` credential file outside the repository. It contains an `ops:read` token and
at least 25 tenant chat tokens whose policies authorize `list_dir`:

```json
{
  "ops_token": "from-secret-manager",
  "tenants": [
    {"tenant": "load-tenant-01", "chat_token": "from-secret-manager"}
  ]
}
```

Run the harness from the release checkout, replacing the digest and accountable approver:

```sh
.venv/bin/python scripts/load_test.py \
  --target https://candidate.example \
  --credentials /secure/load-credentials.json \
  --artifact-digest <64-lowercase-hex> \
  --version 1.0.0 \
  --forecast-approved-by "<accountable product owner>" \
  --output /secure/load-report.json
```

The harness refuses group/world-readable or symlinked credentials, never copies credentials
or tenant names into its report, creates the report as `0600`, and refuses to overwrite it.
It also refuses non-loopback plaintext targets. It refuses redirects, so the bearer token goes
only to the target, and builds one TLS context for the run before any client starts.
`--minimum-requests-per-client N` raises the per-client floor and cannot lower it. A response
the harness does not expect is a failed request and its client carries on. A `429` refused
before its turn began (criterion 2 says how the harness tells) is a refusal, not a request:
the client asks for the same turn again after its `Retry-After`,
never past the run's deadline (a setup turn until its request timeout, after which it is a
setup failure), and the report's `refusals` count it by error code; a client that
stops for any other reason is named in `clients.records` with what stopped it, and the run
cannot pass. `scripts/check_readiness_evidence.py` requires the client records, the floor,
the unchanged counter, the recorded configuration and complete telemetry from the report
itself, and recomputes the resource bounds from its samples; a report from the earlier
harness, or from a release that does not report its settings (the frozen v0.4.0), does not
validate. Use `--smoke-test` for a deliberately short
mechanics check; smoke reports are always marked `qualification_eligible: false` and exit
nonzero, even if their measured assertions pass.

After a qualifying pass, retain the raw JSON in the approved evidence system and write
`docs/evidence/load-test.md` with the artifact digest, date, topology, command parameters,
raw-evidence location, result, exceptions, and reviewer. No qualifying run has occurred yet.
