# Glimmer 50-client qualification, 26 December 2026

**Failed.** The engineering build served 580 of 1,791 measured turns. All 50
setups succeeded and all 50 clients stayed active for the hour. No client met
the minimum of 26 successful turns. The [raw report](load-runs/glimmer-20261226/full/load-test.json)
and [independent check](load-runs/glimmer-20261226/full/verified.json) both
reject the deployment. The published v0.5.0 release and its earlier
[Inkling measurement](load-measurement-0.5.0.md) are unchanged.

## What changed

The agent used to compete for the same four compilers at every step. A token
count could get ahead of the reply parser for another request that had
already paid for generation. In the Glimmer baseline, SIGIL executed all 25
requested directory listings but no tool turn returned successfully. The
queue consumed 109 seconds at the median for that profile, leaving 11 seconds
of the whole-turn deadline for all other work.

The fix in `1ac35db` admits turns in arrival order, with one place per
pooled compiler. An admitted turn can finish its sequence of forges before
another turn takes its place. Every forge still leases an independently
supervised compiler. Admission time counts against both queue telemetry and
the original deadline. The compiler defaults to a single Rayon worker and
limits glibc allocation arenas and retained memory. Explicit operator
settings take precedence. The HTTP guest performs token counts and generation.
The budget, retries, grant checks, audit path and 120-second deadline are unchanged.

## Short comparisons

Each smoke run used 50 clients for 75 seconds after setup. Requests in flight
were allowed to finish. Counts therefore cover different drain times. Host
load varied, and the runs were sequential. The four-slot provider also used a
shared KV cache and a larger prompt cache. The measurements capture the
combined effect of each configuration. They cannot isolate the contribution
of individual changes.

| App and Glimmer slots | Plain successes | Tool successes | Error rate | Worst queue p95 | Combined RSS growth | Extra threads |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Published, two](load-runs/glimmer-20261226/baseline/load-test.json) | 27/27 | 0/25 | 48.08% | 111.713 s | 755.2 MiB | 154 |
| [Fixed, two](load-runs/glimmer-20261226/fifo/load-test.json) | 36/41 | 29/37 | 16.67% | 119.830 s | 501.5 MiB | 62 |
| [Fixed, four](load-runs/glimmer-20261226/four/load-test.json) | 43/43 | 44/44 | 0% | 88.400 s | 518.9 MiB | 62 |

The two-slot change improved completion of tool turns and reduced resource
growth. Its worst queue p95 increased. Even the four-slot run with no HTTP
errors missed the queue limit by a factor of 44 and exceeded the combined
memory bound. None of these short runs qualifies.

## Full hour

One Linux x86_64 service with four pinned compilers ran in Docker Desktop on
an Apple M3 Ultra. A dedicated loopback llama.cpp process served local
Muse-Glimmer-1.5-30B-Q8_0 with four 16,384-token slots. The service used
`PI_THINKING=disabled` and the shipped 16,000-token reply limit. The
[fixture](../../qualification/glimmer/README.md) used the original load
harness, 25 fresh tenants and both session names in every tenant. The
operator confirmed the forecast as "approved". The name recorded for the
25-turn forecast, Nigel Robinson, was inferred from the repository's local
Git identity. No distinct reviewer or launch approval was recorded.

The harness started at 10:10:16 UTC. After setup it offered load for 3,600
seconds, then waited for the last requests. Measured wall time including
that wait was 3,716.579 seconds. The service drained cleanly.

| Measure | Observed | Required |
| --- | ---: | ---: |
| HTTP failures | 890 HTTP 504, 321 HTTP 502, 67.62% | <0.5% |
| Plain turns | 341/905 succeeded, queue p95 119.736 s | Queue p95 <2 s |
| Tool turns | 239/886 succeeded, queue p95 118.444 s | Queue p95 <2 s |
| Successes per client | 5 to 18 | At least 26 |
| Failed continuity checks | 127/200 | 0 |
| Tool contract violations | 603 | 0 |
| Cross-session markers seen | 0 | 0 |
| Combined service and compiler growth | 586.8 MiB, 63 threads, 129 descriptors | ≤512 MiB, ≤64 threads, ≤256 descriptors |

The audit recorded 284 successful directory-listing forges, matching the
tool telemetry. A failed request can count as a failed recall or a missed
tool call. A lack of observed marker leaks only covers replies the harness
received. All 722 authenticated samples succeeded. The compiler generation
counter rose from 4 to 876. The unhealthy replacement counter stayed at
zero because caller deadline cancellations are counted separately. Seventeen
service samples showed fewer than four live compilers. Six of 742 independent
process samples were incomplete. Combined growth is the observed peak minus
the first pre-setup sample among complete readings. The service-only memory
metric excludes the compiler processes.

## Why capacity is still blocked

The four compilers hold their connections while Glimmer is working. The
provider's mean prompt processing time rose from 0.96 s in the first five
minutes, including setup, to 1.77 s in the next five. The first sampled
compiler replacement occurred 515 seconds into measured traffic. At
10:34:17 UTC the app had already returned 265 timeouts. Once a queued
request has little time left, its deadline can kill a compiler partway
through a model call, forcing a replacement for the next request.

The GPU was shared with other local inference work. Around 10:34:36 UTC the
dedicated provider reported Metal out of memory and stopped generating.
At 10:36:29 UTC only that process was restarted with identical settings.
Service, clients, state and timing continued. The outage is included in the
score. Before-and-after model metadata alone cannot detect this restart.
The run cannot establish capacity on an otherwise idle GPU.

- [Cumulative HTTP counts](load-runs/glimmer-20261226/full/http-progress.csv) exclude setup.
- [Provider timings](load-runs/glimmer-20261226/full/provider-timings.csv) group llama.cpp timing records by five-minute intervals from harness start. Unfinished requests may lack timings.
- [Provider events](load-runs/glimmer-20261226/full/provider-events.json) record the failure and restart.
- [Process samples and audit counts](load-runs/glimmer-20261226/full/run-context.json) include the full measured run and setup.
- [Environment](load-runs/glimmer-20261226/environment.json) and [checksums](load-runs/glimmer-20261226/SHA256SUMS) identify the inputs and evidence.

The unreleased archive retains the 0.5.0 version string and has SHA-256
`7e853429e973467a9fe58c05a065e73aaa38d4ed90ad67f51970510a54451cf9`.
Reproduce from the recorded app commit. The later README collection count
is outside this archive. Keep the 50-client gate closed. The next capacity
work needs an isolated inference budget and a way for SIGIL to multiplex
model I/O without occupying a compiler per outstanding HTTP request. Any
such change must preserve per-request cancellation, grants, quotas, audit
and queue accounting.
