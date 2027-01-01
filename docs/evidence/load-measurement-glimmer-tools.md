# Glimmer tool generation under 50-client load

**The tool generation bottleneck was resolved for the read-only workload.
The service failed the 50-client gate.** In the final hour every tool turn
made exactly one successful directory read. The service returned 57 HTTP
502s in 6,548 measured turns (0.8705%, target below 0.5%). Of 676 session
marker checks, 57 failed. The target is zero.

[Final load report](load-runs/glimmer-tools-20261227/full/load-test.json)
and [independent verdict](load-runs/glimmer-tools-20261227/full/verified.json)
cover one uninterrupted hour on 27 December 2026. This is local engineering
evidence. The forecast approval was given in chat. The harness kept the
prior approver label inferred from local Git identity. No name was independently
confirmed and there is no launch approval.

## What changed

The [previous hour](load-measurement-glimmer-provider.md) had 1,276 missing
tool calls. Glimmer generated a verbose XML envelope and sometimes commentary
before selecting a tool. [Baseline provider timings](load-runs/glimmer-tools-20261227/baseline-timings.json)
show that among 233 completed outputs of 46–120 tokens the median prompt
evaluation took 3.68 seconds and decoding took 49.40 seconds. These length
groups include any reply of that size. Cancelled requests without timings
are excluded.

For the dedicated local model with thinking disabled and only filesystem
reads enabled, the worker now supplies a JSON prefix. Glimmer selects
either a reply or one of the advertised tools and generates every argument.
The worker requires a single complete object with unique keys, valid fields
and a normal end of turn. The usual grants, path checks and dispatch still
apply. Malformed decisions fail with usage charged. No request is answered
from a local response cache. Both counting and generation still use the
SIGIL HTTP guest and the replies still pass through the SIGIL parser.
The [operating conditions](../operations.md) describe the native fallback.

In [paired probes](load-runs/glimmer-tools-20261227/decisions.json), the
three directory requests took 84, 71 and 78 output tokens in native mode
and 8, 8 and 9 in compact mode. All names, paths, plain replies and count
receipts matched. These were sequential first decisions on a diagnostic
server. Their small sample and cache state limit wall-time comparisons.

The first full hour exposed two additional problems. The provider inserted an
empty reasoning section on assistant prefill and dropped it on replay, breaking
prefix reuse. A constant space on both wire messages made the rendered
headers match. No generated reasoning is retained. In a [separate replay
probe](load-runs/glimmer-tools-20261227/replay.json), prompt work fell from
58 to 41 tokens on repeated plain replies and from 64–95 to 43–44 on tool
steps. The probe varied only the header. We also made success explicit for
empty tool results and instructed the model to avoid repeating completed
operations. These changes were measured together in the final hour.

## Separate full hours

| Configuration | Plain successes | Tool successes | Successful reads | HTTP 502s | Error rate | Tool p50 / p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Native baseline](load-runs/glimmer-provider-20261227/full/load-test.json) | 7,724 / 7,724 | 189 / 1,466 | 190 | 1,277 | 13.90% | 60.085 / 69.266 s |
| [Compact](load-runs/glimmer-tools-20261227/first/load-test.json) | 3,787 / 3,833 | 2,152 / 2,158 | 2,202 | 52 | 0.8680% | 39.371 / 66.054 s |
| [Aligned replay and explicit result status](load-runs/glimmer-tools-20261227/full/load-test.json) | 4,089 / 4,138 | 2,402 / 2,410 | 2,410 | 57 | 0.8705% | 35.609 / 61.876 s |

The first compact hour passed the harness's minimum-call check but had
44 surplus reads. The final hour had zero missing reads, exactly one per
tool turn in aggregate, no tool calls on plain turns and 2,410 successful
tool forges. Together these establish one read on every tool turn. No
retries were dispatched. The [audit totals](load-runs/glimmer-tools-20261227/full/run-context.json)
reconcile 9,008 counts and 9,008 generation attempts with 50 setup requests,
6,548 measured turns and 2,410 follow-ups. Of those attempts 8,951 succeeded
and 57 failed. All 17,959 expected parses succeeded.

Throughput shifted under the closed-loop driver. Plain median latency
increased from 9.238 to 19.485 seconds and p95 from 28.312 to 50.152 seconds.
Total successful turns fell from 7,913 to 6,491 as many more tool requests
ran a second generation. All 50 clients met the per-client floor of 26,
with 149–171 plain successes and 88–99 tool successes per client. Both
profiles recorded 1 ms queue p95, zero missing telemetry and zero cross-session
markers. Plain marker checks failed 49 times in 426 checks. Tool marker
checks failed 8 times in 250.

## Where the remaining latency occurs

The [per-phase analysis](load-runs/glimmer-tools-20261227/full/phase-timings.json)
infers provider stages using one slot per client and the original driver
order. The 25 plain traces each have one setup and 161–171 generations.
The 25 tool traces each have one setup and 188–198 generations, two per
turn. Their lengths are disjoint and their counts match every reported
client. The first hour with surplus reads is ineligible for this analysis.
Times run from slot launch to release, including cancelled tasks. Token
medians use completed timing records.

| Final hour stage | Launches | Median tokens | Median time | p95 time | Cancellations |
| --- | ---: | ---: | ---: | ---: | ---: |
| Plain answer | 3,712 | 7 | 17.32 s | 20.62 s | 0 |
| Tool decision | 2,410 | 8 | 18.74 s | 22.00 s | 0 |
| Ordinary answer after a tool | 2,160 | 6 | 13.58 s | 16.47 s | 0 |
| Plain marker answer | 426 | 26 | 48.22 s | 61.01 s | 36 |
| Marker answer after a tool | 250 | 26 | 41.10 s | 56.68 s | 5 |

The slowest tool decision took 24.112 seconds. All 41 [provider
cancellations](load-runs/glimmer-tools-20261227/full/provider-timings.json)
occurred 55–65 seconds from launch and align with final marker replies.
There were 45 releases at or beyond 60 seconds. The provider and driver
lack shared request IDs, so the identical totals for HTTP errors and marker
failures do not establish a one-to-one mapping. The next measurement should
distinguish time waiting before slot launch, active decoding and response
delivery for long final answers.

## Conditions and verification

Both full hours ran on fresh installations and dedicated loopback instances
of Muse-Glimmer-1.5-30B-Q8_0. The [first verdict](load-runs/glimmer-tools-20261227/first/verified.json)
and final verdict match the native baseline's harness, SIGIL revision,
model, server, options, forecast, topology, bounds and 33 service limits.
The 25 temporary tenants each drove two clients for 3,600 seconds after
setup. Model HTTP remained at 60 seconds, the turn at 120 seconds, retries
at two, output at 16,000 tokens, the turn at 1,000,000 tokens and context
at 16,384 tokens per slot. Four compilers had 13 I/O slots each.

The final driver started at 21:24:49 UTC. All setups succeeded. All clients
remained active through the deadline and the service drained. Measurement
and outstanding requests took 3,619.434 seconds. All 722 metrics samples
and 718 process samples were available. Combined app and compiler RSS grew
493.38 MiB against 512 MiB. Thread and descriptor growth were 59 and 195
against 64 and 256. The Mac provider sits outside the Linux process budget.

After 1,200 quiet seconds the [GPU monitor](load-runs/glimmer-tools-20261227/full/gpu.jsonl)
observed no competing activity or change among eight tracked peers across
1,746 samples. The combined GPU memory peak was 37.26 GiB. Activity shorter
than the sampling interval can go unseen. Both test servers were stopped.

The [smoke](load-runs/glimmer-tools-20261227/smoke/verified.json) used an
earlier build on the diagnostic server. Its 760 successful turns are excluded
from both full hours. The [environment](load-runs/glimmer-tools-20261227/environment.json)
identifies the engineering archives and checks. The published release record
is unchanged. See [fixture instructions](../../qualification/glimmer/README.md)
for the protocol. Each verification below exits 1 because the gate failed.

```sh
RUN=docs/evidence/load-runs/glimmer-tools-20261227
(cd "$RUN" && shasum -a 256 -c SHA256SUMS)
for name in first full; do
    digest=$(python3 -c 'import json,sys
print(json.load(open(sys.argv[1]))["packages"][sys.argv[2]]["sha256"])' "$RUN/environment.json" "$name")
    PYTHONHASHSEED=0 python3 qualification/glimmer/verify.py "$RUN/$name" "$digest" \
        --baseline docs/evidence/load-runs/glimmer-provider-20261227/full
done
```
