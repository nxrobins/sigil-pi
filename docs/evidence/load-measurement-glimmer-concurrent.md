# Local Glimmer with concurrent SIGIL I/O, 27 December 2026 UTC

**The memory optimization passed. The 50-client qualification failed.**
The service completed 871 of 2,171 measured turns. All 1,300 unsuccessful
turns returned HTTP 504 with `turn_deadline_exceeded`. Both traffic
profiles had a 1 ms queue p95. The [raw report](load-runs/glimmer-concurrent-20261227/full/load-test.json)
and [independent verification](load-runs/glimmer-concurrent-20261227/full/verified.json)
agree on the rejection. The 25-active-turn forecast remains unqualified.

## Test conditions

The Linux x86_64 package ran on Docker Desktop on a 96 GiB Apple M3 Ultra.
A fresh installation used one service worker, four SIGIL compilers, 25
temporary tenants and two sessions per tenant. Half the clients requested
plain responses and half requested a directory listing. Setup succeeded
for all 50 clients. Load ran for 3,600 seconds after setup. Measured wall
time including outstanding turns was 3,701.247 seconds. All 50 clients
remained active through the deadline. The service drained cleanly.

The [run context](load-runs/glimmer-concurrent-20261227/full/run-context.json)
records the driver start at 03:23:34 UTC, package identity, audit totals and
754 process samples. All 722 authenticated service samples reported generation
four. The same four compiler PIDs served the run. The original harness and
limits stayed fixed, including the 60-second provider allowance, 120-second
turn deadline, two retries, 16,000 output tokens and 1,000,000 tokens per turn.
Token counting and generation both ran in SIGIL.

The operator approved the forecast in chat. The report identifies Nigel
Robinson by inference from the local Git identity, as in the
[previous run](load-measurement-glimmer.md). No separate reviewer or launch
approval was recorded. The optimized engineering archive retained the 0.5.0
version string and has its own SHA-256. The frozen release record is unchanged.

## Qualification results

| Check | Observed | Gate |
| --- | ---: | ---: |
| Unsuccessful turns | 59.88% | <0.5% |
| Worst queue p95 | 1 ms | <2,000 ms |
| Clients reaching 26 successes | 6 of 50 | 50 of 50 |
| Recall failures | 139 of 245 | 0 |
| Tool contract violations | 699 of 799 | 0 |
| Cross-session marker violations | 0 | 0 |
| Missing turn telemetry or failed metrics samples | 0 | 0 |
| Unhealthy compiler replacements | 0 | 0 |
| Combined RSS growth from before setup | 494.82 MiB | ≤512 MiB |
| Combined thread growth | 59 | ≤64 |
| Combined file descriptor growth | 224 | ≤256 |

| Profile | Successes | HTTP 504 | Latency p50 | Latency p95 | Queue p95 | Retries |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Plain | 772 / 1,372 | 600 | 45.599 s | 122.033 s | 1 ms | 815 |
| Directory listing | 99 / 799 | 700 | 120.022 s | 122.036 s | 1 ms | 934 |

Recall checks failed 64 times on plain turns and 75 times on tool turns.
The tool and recall counters overlap with failed requests. They cannot be
added to the HTTP failure total or interpreted as independent evidence of
incorrect answers. Clients completed between 3 and 86 successful turns.

## Memory and concurrency

The optimized scheduler gives the parser and local tools two compilers.
All four accept HTTP forges, with 13 slots each. Both packages completed
50 simultaneous loopback requests before releasing any response, matched all
50 bodies and synthetic credentials, and needed no compiler replacement.
After eight parser invocations the four compilers together used
[560.4 MiB before](load-runs/glimmer-concurrent-20261227/overlap-base.json)
and [491.5 MiB after](load-runs/glimmer-concurrent-20261227/overlap-optimized.json).
Only two compilers grew during the optimized parse stage.

Matched 75-second shared-cache runs used the same 131,072-token cache and
50 slots. Combined app and compiler growth fell from
[566.73 MiB](load-runs/glimmer-concurrent-20261227/preflight/verified.json)
to [490.91 MiB](load-runs/glimmer-concurrent-20261227/optimized/verified.json).
Both had 1 ms worst queue p95 and zero measured errors, with 250 and 249
turns respectively. A [split-cache smoke test](load-runs/glimmer-concurrent-20261227/split/run-context.json)
completed 191 measured turns and recorded 50 generation errors across setup
and measurement. None of these short tests qualifies an hour.

In the isolated hour, combined RSS started at 103.89 MiB, peaked at
598.71 MiB and ended at 594.91 MiB. That leaves 17.18 MiB below the growth
limit. Threads went from 121 to a peak of 180, including the fixed SIGIL
execution and transport threads already present at readiness. Descriptors
went from 46 to 270. The separate Mac model server falls outside these
Linux process bounds. The GPU and provider measurements are reported
separately.

## GPU isolation and the remaining constraint

The [test provider](load-runs/glimmer-concurrent-20261227/full/instance.json)
served Muse-Glimmer-1.5-30B-Q8_0 on loopback port 18082. It used 50 separate
16,384-token slots, native sliding-window allocation, Q8 KV and no shared
prefix cache between slots. Its process stayed up through the drain.
The [Metal samples](load-runs/glimmer-concurrent-20261227/full/gpu.jsonl)
recorded a 1,200-second quiet period and no competing activity in 1,829
samples during setup and load. All eight tracked peer counters stayed fixed,
including the ordinary Glimmer server on port 8082. Combined GPU memory in
use peaked at 39.37 GiB. This establishes sampled isolation on a shared Mac.
It cannot rule out a process that starts and ends between samples.

The evidence points to **provider throughput and repeated model work** as
the remaining constraint. GPU utilization was at least 90% in 1,822 samples.
All 2,321 token counts succeeded. SIGIL audited 1,021 successful generation
forges and 2,674 generation errors, including setup and retries. The
[provider timings](load-runs/glimmer-concurrent-20261227/full/provider-timings.json)
show 2,667 cancellations. Of 2,666 matched to a launch, 2,345 occurred
55–65 seconds later, with a median across all matched cancellations of
58.505 seconds. The [service counts](load-runs/glimmer-concurrent-20261227/full/progress.json)
show only three more HTTP 200 responses between minutes eight and ten.
Cancellation counts, forge errors and failed user turns describe different
stages of the same work.

The provider also evicted 1,679 prompt-cache entries. These observations
do not isolate the cost of eviction, batching or retries individually.
A useful follow-up is a controlled comparison of model concurrency and
retry behavior at the same 50-client offered load, retaining all queue
time in the measurement.

## Excluded attempts and reproducibility

The first two attempts were drained when other inference clients started.
The third lost its provider after a shared-cache assertion on a copied
prefix. The original fixture could not read the final provider identity,
so that attempt has no run context. The fixture now saves the context on
that error and fails the check. The [first](load-runs/glimmer-concurrent-20261227/interrupted/interruption.json),
[second](load-runs/glimmer-concurrent-20261227/interrupted-2/interruption.json)
and [third](load-runs/glimmer-concurrent-20261227/interrupted-3/interruption.json)
partial runs are retained separately. A subsequent
[complete hour](load-runs/glimmer-concurrent-20261227/system-activity/verified.json)
had 61.84% errors and 494.17 MiB growth. It failed isolation when macOS
media analysis registered in ten samples. The final hour above started
from a fresh provider and installation. No observations were pooled.

See the [fixture and commands](../../qualification/glimmer/README.md),
[environment and digests](load-runs/glimmer-concurrent-20261227/environment.json)
and [file checksums](load-runs/glimmer-concurrent-20261227/SHA256SUMS).
The two app packages use the same solver-enabled SIGIL binary. The optimized
app is `aaa545f` with SIGIL `0e65bb6`. Both are local development commits.
