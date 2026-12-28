# Local Glimmer session recall at 50 clients

**Passed on 28 December 2026.** The [load harness](load-runs/glimmer-recall-20261228/full/load-test.json)
and [independent verifier](load-runs/glimmer-recall-20261228/full/verified.json)
both passed one uninterrupted hour with a fresh, dedicated Muse-Glimmer
Q8_0 server. All 6,625 measured turns returned HTTP 200. All 700 session
marker checks passed, including 250 after a tool call. There were no
retries, provider cancellations, cross-session markers or missing telemetry.

This result covers the engineering archive and provider configuration
below. The 25-active-turn forecast carries the same operator approval
as the prior run. The harness label infers a name from local Git identity.
That name was never independently confirmed. Launch approval remains separate.

## Why recall timed out

In the [previous hour](load-measurement-glimmer-tools.md), the app returned
57 HTTP 502s and failed 57 of 676 recall checks. Queue wait p95 was 1 ms
in both profiles. All 41 recorded provider cancellations occurred during
final recall answers. Those replies typically required 26 tokens to repeat
an opaque identifier, compared with 6–7 tokens for ordinary answers.
Generating the identifier consumed most of the time. Evaluating the
prompt took a median 5.52 seconds on plain recall and 3.96 seconds on
recall after a tool.

The dedicated server now supports `--prompt-lookup`. It matches the last
five tokens against the current request and proposes up to eight tokens
at once. Glimmer verifies the proposed continuation. The provider accepted
14,251 of 22,008 proposed tokens across the 700 recall replies (64.8%).
There is no second model or application answer cache. The only change to
the [server arguments](load-runs/glimmer-recall-20261228/full/instance.json) was

```sh
--spec-type ngram-simple --spec-ngram-simple-size-n 5 --spec-ngram-simple-size-m 8
```

| Provider stage | Median decoding before → after | p95 slot time before → after | Cancellations before → after |
| --- | ---: | ---: | ---: |
| Plain recall reply | 42.11 → 14.27 s | 61.01 → 32.06 s | 36 → 0 |
| Recall reply after a tool | 37.42 → 14.94 s | 56.68 → 27.63 s | 5 → 0 |

The [previous](load-runs/glimmer-recall-20261228/baseline-phases.json)
and [new](load-runs/glimmer-recall-20261228/full/phase-timings.json)
phase summaries infer stages from the pinned driver order and one slot
per client. The new plain traces contain 172–173 generations including
setup and the tool traces 187–193. These disjoint lengths match the driver
counts. Slot time runs from provider launch to release, including cancelled
tasks. Decode medians use available timing records. The previous run
reported output timings for 649 of 676 recall tasks and the new run for
all 700. Without shared request IDs the analysis cannot pair every HTTP
error with a particular provider cancellation.

## End-to-end results

| Profile | Successful turns before → after | Median before → after | p95 before → after | p99 before → after |
| --- | ---: | ---: | ---: | ---: |
| Plain | 4,089 → 4,276 | 19.485 → 20.345 s | 50.152 → 29.586 s | 60.064 → 36.057 s |
| With a tool | 2,402 → 2,349 | 35.609 → 36.907 s | 61.876 → 48.901 s | 71.422 → 59.193 s |

These are client timings across all turns in each profile. The slowest
turns improved substantially. Median latency increased by 0.860 seconds
for plain turns and 1.298 seconds for tool turns. Prompt evaluation on
recall increased to 9.26 and 7.80 seconds respectively. With a closed-loop
driver the tool clients completed fewer requests (2,349 versus 2,410).
Two separate hours cannot establish a general speedup for other workloads.

The [audit and process record](load-runs/glimmer-recall-20261228/full/run-context.json)
reconciles 50 setups, 6,625 measured turns and 2,349 tool follow-ups with
9,024 token counts, 9,024 generations and 18,048 parses, all successful
inside SIGIL. Every tool turn made exactly one successful directory read.
Plain turns made none. [Provider timings](load-runs/glimmer-recall-20261228/full/provider-timings.json)
account for all 9,024 launches and releases. Queue p95 was 1 ms for plain
requests and 2 ms for tool requests.

## Controls and isolation

* The [environment record](load-runs/glimmer-recall-20261228/environment.json)
  identifies the same Linux archive, SIGIL revision, harness, model and
  llama.cpp build as the prior hour. All 33 service limits matched, including
  60 seconds for model HTTP, 120 seconds per turn, two retries, eight steps,
  16,000 output tokens and 1,000,000 tokens per turn. There were 50 slots
  of 16,384 tokens and four compilers with 13 I/O channels each.
* The driver started at 04:33:45 UTC. After setup, 25 tenants drove 50
  clients for 3,600 seconds. Measurement including drain took 3,623.262
  seconds. All clients were active at the deadline and exceeded the
  26-success floor, with 171–172 plain and 93–96 tool successes per client.
  The service drained cleanly.
* The [GPU monitor](load-runs/glimmer-recall-20261228/full/gpu.jsonl)
  recorded 1,288.98 quiet seconds before startup and 1,746 samples during
  the run. Eight tracked peers had no counter changes. No competing activity
  was detected. Peak GPU use was 40.87 GiB against 72 GiB. Sampling about
  every two seconds can miss short-lived processes.
* The run recorded 722 resource samples and 716 process samples with the
  same four compilers. App and compiler RSS growth reached 486.95 MiB of
  512 MiB, leaving about 25 MiB of headroom. Thread growth was 60 of 64
  and file descriptor growth was 217 of 256.
* [Excluded runs](load-runs/glimmer-recall-20261228/excluded.json) contributed
  no observations to the hour. A 420-second diagnostic shared a server
  with the recall probe. The first full attempt stopped after four samples
  showed competing GPU activity. The qualifying run used a fresh provider,
  new state and a new quiet interval.

## Verification

The separate [two-session probe](load-runs/glimmer-recall-20261228/probe-recall.json)
passed 16 of 16 cases, including similar identifiers, original and updated
values, a tool call, an unrelated calculation, token charges and audit
verification. Selected tests passed on macOS (997) and Linux (95), along
with 16 GPU and configuration checks. The Linux image lacked pytest-timeout.
An external 180-second timeout bounded that suite.

For a new measurement follow the [dedicated provider instructions](../../qualification/glimmer/README.md).
To check the saved evidence from this checkout, run

```sh
RUN=docs/evidence/load-runs/glimmer-recall-20261228
(cd "$RUN" && shasum -a 256 -c SHA256SUMS)
PYTHONHASHSEED=0 python3 qualification/glimmer/verify.py "$RUN/full" \
  b44cdd62807cc58ea3bdf66622fd7fc8632c3ff2966062a6324c05da2c5e23f7 \
  --baseline docs/evidence/load-runs/glimmer-tools-20261227/full --prompt-lookup
```

The checksum list covers the filtered evidence. The phase summaries record
the hashes of the original provider logs, which remain local. Recomputing
those summaries requires the logs. The qualification verdict uses the
saved driver, process and GPU evidence.
