# Fair turn admission on local Glimmer

**Passed on 30 December 2026 UTC.** All 50 clients stayed active for the full
3,600 seconds. Every measured request returned HTTP 200 and every client completed
at least 93 turns. This is an engineering qualification for the
[recorded build and environment](load-runs/glimmer-admission-20261230/environment.json).
The published release record and launch gates remain unchanged.

| Measure | [Previous hour](load-measurement-glimmer-recall.md) | [Admission hour](load-runs/glimmer-admission-20261230/full/load-test.json) |
|---|---:|---:|
| Successful measured turns | 6,625 | 6,500 |
| Single-step / tool turns | 4,276 / 2,349 | 4,156 / 2,344 |
| Session recall checks passed | 700 / 700 | 675 / 675 |
| Single-step p95 | 29.586 s | 33.541 s |
| Tool p95 | 48.901 s | 48.280 s |
| Worst queue p95 | 2 ms | 2 ms |
| Fewest successes per client | 93 | 93 |
| Host and compiler peak RSS growth | 486.9 MiB | 486.7 MiB |

The hour completed 1.9% fewer turns and single-step p95 increased by 3.955 s.
One pair of runs cannot establish the cause. No requests were refused. There
were no retries, compiler replacements, tool contract errors, cross-session
violations, missing telemetry or provider cancellations. The host and four
compilers grew by 59 threads and 211 descriptors. RSS growth left 25.3 MiB
of the 512 MiB allowance. All four compilers stayed up and the service drained.

## What the checks cover

The 25 tenants each used two sessions. At 50 routed Glimmer slots and two
extra turns the full workload fits. The hour tests sustained service across
sessions. The overlapping-request regression in `tests/test_product_admission.py`
holds one session open, checks the duplicate gets a pre-turn 429 with no new
quota lease, and runs the same external session name for another tenant.
`tests/test_fair_turn_admission.py` checks that the retry still gives way to a
tenant owed the next slot.

The [original harness](../../qualification/glimmer/README.md) counted every
429 against the run. The [comparison](load-runs/glimmer-admission-20261230/full/verified.json)
matched the previous hour's 33 limits, all six driver file hashes, SIGIL pin,
forecast, provider identity, arguments, topology, bounds and timeouts. The
only additional settings were the reported admission defaults of 50 provider
slots and two extra turns. No admission overrides were set. The test kept
13 I/O slots per compiler, a 60 s model timeout, 120 s turn deadline, 16,000
output tokens and 1,000,000 tokens per turn.

Including the 50 setup turns, [SIGIL audit counts](load-runs/glimmer-admission-20261230/full/run-context.json)
show 8,894 model calls, 8,894 token counts and 2,344 `list_dir` calls.
The [provider summary](load-runs/glimmer-admission-20261230/full/provider-timings.json)
records the same 8,894 launches and releases, all with explicit slot selection.
Both generation and token counting stayed inside SIGIL.

The dedicated provider started after 1,200.66 quiet seconds. The monitor
recorded 1,754 samples during the run, zero competing samples and no changes
to the eight tracked peers. [Three earlier hours](load-runs/glimmer-admission-20261230/excluded.json)
were excluded. Other models used the GPU twice and a tracked client restarted
during the third hour. Only the qualifying hour contributes to the table.

## Replay the verification

Run from the repository root on a checkout containing the evidence.
The commands read the pinned harness in a temporary copy and leave the
working tree unchanged. The first verification recomputes the original
verdict. The second also checks the admission defaults and prior conditions.

```sh
set -eu
results="$PWD/docs/evidence/load-runs"
evidence="$results/glimmer-admission-20261230"
(cd "$evidence" && shasum -a 256 -c SHA256SUMS)
digest=1e7127efa6416562814012fcc7eb5ca632f1047e036bb2ab03a57f39faa3152b
work=$(mktemp -d)
git archive 45a84b92d92bfb9a1e1ff40681860c0b994c1410 | tar -x -C "$work"
git show afab14b:scripts/load_test.py > "$work/scripts/load_test.py"
git show afab14b:qualification/glimmer/verify.py > "$work/qualification/glimmer/original_verify.py"
export PYTHONHASHSEED=0
python3 "$work/qualification/glimmer/original_verify.py" "$evidence/full" "$digest"
python3 "$work/qualification/glimmer/verify.py" "$evidence/full" "$digest" \
  --baseline "$results/glimmer-recall-20261228/full" --admission
```

To repeat the measurement, use the [concurrent fixture](../../qualification/glimmer/README.md)
with the recorded image, compiler, model and server digests. Package the candidate
commit above with the pinned solver-enabled Linux compiler. Use the temporary
checkout as `/src` for the driver, run the split sliding-window server with
prompt lookup, and pass `--slots 50 --io-slots 13 --affinity` and the same
forecast attribution. Use a fresh server and preserve the full isolation check.
