# Local Glimmer provider admission, 27 December 2026 UTC

**50-client qualification failed.** The final hour completed 7,913 of 9,190
measured turns. Every plain turn succeeded. Only 189 of 1,466 directory
listing turns succeeded. All 1,277 failures returned HTTP 502. The overall
error rate was 13.90%, against a target below 0.5%. None of the 25 tool
clients reached the required 26 successes. The 25-active-turn forecast
remains unqualified.

The [raw load report](load-runs/glimmer-provider-20261227/full/load-test.json)
and [independent check](load-runs/glimmer-provider-20261227/full/verified.json)
agree on the failure. Queueing, memory, retries and sampled GPU isolation
are no longer the failing checks. The next constraint is generating a tool
request within the existing provider allowance.

## Three complete isolated hours

Each row is a separate run with fresh sessions, a fresh installation and a
fresh local Muse-Glimmer-1.5-30B-Q8_0 process. The first row is the earlier
comparison point. No trials or partial runs are pooled.

| Build | Plain successes | Tool successes | Errors | Reported retries | Worst queue p95 | Combined RSS growth |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [Prior concurrent I/O](load-measurement-glimmer-concurrent.md) | 772 / 1,372 | 99 / 799 | 59.88% | 1,749 | 1 ms | 494.82 MiB |
| [Adaptive window](load-runs/glimmer-provider-20261227/adaptive/verified.json) | 1,824 / 1,824 | 169 / 830 | 24.91% | 0 | 90,266 ms | 500.99 MiB |
| [Dedicated slots](load-runs/glimmer-provider-20261227/dedicated/verified.json) | 8,005 / 8,005 | 189 / 1,474 | 13.56% | 0 | 1 ms | 525.55 MiB |
| [Dedicated slots with shared parser](load-runs/glimmer-provider-20261227/full/verified.json) | 7,724 / 7,724 | 189 / 1,466 | 13.90% | 0 | 1 ms | 486.25 MiB |

The harness uses a closed loop. Faster clients immediately send more turns.
Plain turns therefore dominate the new totals. Tool success rose only from
12.39% to 12.89%. Comparing total successes alone overstates the benefit
for tool users. The previous telemetry counted a scheduled retry before
backoff and quota checks. The new counter advances at forge dispatch.

Each worker staggers cold starts, beginning with up to eight generations.
Concurrent retries require spare capacity, time for a repeat of the
observed duration, a fresh token debit and shared retry credit. New
attempts take priority. Each product turn leases a provider slot keyed
by its internal session identity. Only a numeric slot hint is added to
count and generation requests. Every request still sends the full
applicable transcript through the same SIGIL guests.

The first policy interpreted slow failures as general congestion. In the
[adaptive run](load-runs/glimmer-provider-20261227/adaptive/load-test.json)
tool turns spent a median 73.763 seconds queueing. The dedicated policy
keeps the other slots open after an individual timeout and still responds
to explicit 429, 503 or 529 overload signals. This restored the queue
target but the higher-volume [second run](load-runs/glimmer-provider-20261227/dedicated/load-test.json)
exceeded the combined 512 MiB growth ceiling. Routing both parsers to
the first healthy local compiler saved a duplicate working set.
The [before](load-runs/glimmer-provider-20261227/overlap-dedicated.json)
and [after](load-runs/glimmer-provider-20261227/overlap-final.json)
packaged transport checks each matched 50 simultaneous requests. Compiler
RSS after eight parses fell from 484.83 to 445.62 MiB. All four compilers
remain available for model I/O.

## Final hour

| Check | Plain | Directory listing |
| --- | ---: | ---: |
| Latency p50 | 9.238 s | 60.085 s |
| Latency p95 | 28.312 s | 69.266 s |
| Queue p95 | 1 ms | 1 ms |
| HTTP 502 | 0 | 1,277 |
| Failed marker checks | 0 / 787 | 126 / 150 |
| Tool contract violations | 0 | 1,276 |
| Successes per client | 291–325 | 0–11 |
| Clients at or above 26 successes | 25 / 25 | 0 / 25 |

The [audit totals and process samples](load-runs/glimmer-provider-20261227/full/run-context.json)
account for 9,430 successful token counts and 9,430 generation attempts,
including setup. Of these, 8,153 generations succeeded and 1,277 failed.
The totals reconcile with 50 setup calls, 9,190 measured turns and 190
tool follow-ups. No retries were dispatched. The service recorded 190
successful directory listing forges. All 1,276 tool contract violations
were turns without a tool call. Marker failures include HTTP errors and
can overlap with contract violations. No cross-session marker or missing
turn telemetry was observed.

The [provider timing summary](load-runs/glimmer-provider-20261227/full/provider-timings.json)
records 9,430 explicit slot selections with no mismatches and 1,260
cancellations. All 1,260 cancellations came 55–65 seconds after launch,
with a median of 60.870 seconds. The counts and timings point to generation
before tool dispatch as the dominant bottleneck. The records do not
attribute every HTTP 502 to a specific cancellation. Host errors, provider
cancellations and contract violations measure different events.

The driver started at 13:35:19 UTC. All 50 setup requests succeeded, all
clients remained active at the deadline and the service drained cleanly.
The measured 3,600 seconds plus outstanding turns took 3,650.289 seconds.
All 722 metrics samples and 730 process samples were available. The same
four compiler processes served the run. Combined host and compiler RSS
went from 104.26 to a peak of 590.51 MiB. Thread and descriptor growth
were 59 and 217 against bounds of 64 and 256. The Mac model process is
outside the Linux RSS measurement.

After 1,200 seconds of quiet, the [GPU monitor](load-runs/glimmer-provider-20261227/full/gpu.jsonl)
found no competing activity in 1,773 samples, with eight tracked peers
unchanged. GPU utilization reached at least 90% in 1,758 samples.
Peak combined GPU memory was 37.12 GiB. The monitor cannot exclude
activity that starts and ends between samples.

## Limits and reproducibility

The verifier compared all 32 previous service settings, the harness and
SIGIL identities, topology, forecast, bounds, model, server and exact
provider arguments with the prior hour. The additional service setting
`PI_LLAMA_SLOTS=50` matches the original physical slots. The same 25
temporary tenants each ran two clients. The worker used four compilers
with 13 I/O slots each. The 60-second HTTP allowance, 120-second turn
deadline, maximum of two retries, 16,000 output tokens, 1,000,000 tokens
per turn, 16,384-token contexts and 4,096 MiB provider cache ceiling
stayed fixed. No model request ran outside SIGIL.

The [environment and build identities](load-runs/glimmer-provider-20261227/environment.json)
identify the local engineering archives. They share the release version
string and leave the frozen release record untouched. The operator approved
the forecast in chat. As in the baseline, the harness records Nigel
Robinson by inference from local Git identity. There is no separately
confirmed approver name or launch approval.

Three excluded attempts are retained. A preliminary [smoke test](load-runs/glimmer-provider-20261227/smoke/verified.json)
lost 25 setup requests with a larger cold batch. A [contended run](load-runs/glimmer-provider-20261227/interrupted/invalidation.json)
exceeded the 72 GiB GPU ceiling. A [separate idle-copy experiment](load-runs/glimmer-provider-20261227/no-idle-copies/invalidation.json)
lost a tracked Metal peer and had 27 setup failures. Its provider option
was omitted from all three complete hours. None of the excluded attempts
establishes capacity.

See the [fixture instructions](../../qualification/glimmer/README.md)
and [file hashes](load-runs/glimmer-provider-20261227/SHA256SUMS).
The following check should exit 1 and print the failed gates.

```sh
RUN=docs/evidence/load-runs/glimmer-provider-20261227
(cd "$RUN" && shasum -a 256 -c SHA256SUMS)
PYTHONHASHSEED=0 python3 qualification/glimmer/verify.py "$RUN/full" \
  326c45279a62b59cac018d25ffb66ae3227c963a38a7675941ed74a190e76b84 \
  --baseline docs/evidence/load-runs/glimmer-concurrent-20261227/full
```
