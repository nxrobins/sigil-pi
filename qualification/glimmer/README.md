# Local Glimmer capacity run

This fixture runs the original `scripts/load_test.py` in a Linux x86_64
container against a fresh install of a separately verified archive. It reuses
the credential generator and five-second process sampler from the v0.5.0
measurement. All 25 chat credentials, one ops credential, signing material,
service logs and session storage are temporary. The two metadata reads before
and after the measurement identify the server. The only code sending model
requests is the app's SIGIL guest, including for token counting. No Ollama
adapter is involved.

The original harness is SHA-256 `bfbc5adc…`: `measure.py` refuses any other
`scripts/load_test.py`, and `verify.py` compares the recorded digest with the
checkout's. The harness has since begun counting 429 refusals apart from
requests (`docs/capacity.md`, criterion 2), so mount a checkout of `afab14b`,
whose `scripts/load_test.py` is that harness, to run or verify this fixture.

## Turn admission

For [the admission hour](../../docs/evidence/load-measurement-glimmer-admission.md)
use the candidate checkout with only `scripts/load_test.py` mounted from `afab14b`.
This keeps the operator documents identical to the package and the original harness
identical to the baseline. Keep slot affinity and prompt lookup enabled. The
`--admission` comparison checks all prior limits and requires the two new defaults.

## Local Glimmer session recall

See the [50-client results and verification commands](../../docs/evidence/load-measurement-glimmer-recall.md)
for the measured latency, resource headroom and unchanged limits.

For Muse-Glimmer Q8_0 on llama.cpp b13562, use the provider's built-in
prompt lookup to speed up replies that quote earlier messages. The decoder
uses the last five tokens to look up a possible continuation in the same
request and drafts up to eight tokens at a time. Glimmer verifies the
proposals. It can reject a proposed continuation and generate new text.
No second model, external lookup file or app answer cache is involved.
The app sends the same history and pays for the provider's actual token
receipt. This setting belongs to the dedicated provider process.

To run it, follow the concurrent instructions below with these changes.

1. Start the **current** `qualification/glimmer/isolate.py` with
   `--prompt-lookup` added to the split, sliding 50-slot command.
   This appends exactly the following arguments to the reference server.

   ```sh
   --spec-type ngram-simple --spec-ngram-simple-size-n 5 --spec-ngram-simple-size-m 8
   ```

2. Keep the original app archive, `--affinity`, client mix and driver command.
   Use a fresh server for the full hour. After drain and the last GPU sample,
   stop the server, export GPU evidence and compare against the earlier
   [tool-generation hour](../../docs/evidence/load-measurement-glimmer-tools.md).

   ```sh
   RUN="$OUTPUT_DIR/full"
   PYTHONHASHSEED=0 python3 qualification/glimmer/verify.py "$RUN" "$DIGEST" \
     --baseline docs/evidence/load-runs/glimmer-tools-20261227/full --prompt-lookup
   python3 qualification/glimmer/summarize_provider.py "$GPU_DIR/provider.log" > "$RUN/provider-timings.json"
   python3 qualification/glimmer/phase_timings.py "$RUN" "$GPU_DIR/provider.log" > "$RUN/phase-timings.json"
   ```

3. Check the exact app hash, settings, GPU samples, audit totals, successful
   reads and continuity verdict. The per-phase report also counts draft
   candidates and accepted tokens. A proposal isn't a model call or a billed
   output token. The accepted tokens are already part of the output.

On a separate diagnostic server, `python3 qualification/glimmer/probe_recall.py`
runs two interleaved temporary sessions with several similar order numbers.
It checks first and repeated recall, a replacement, the superseded value,
a tool follow-up, an unrelated calculation, metering and the signed audit.
It requires the pinned local SIGIL compiler. Stop the diagnostic server
before starting a new qualification window.

## Concurrent SIGIL qualification

The engineering package uses the local SIGIL pin in `SIGIL_REV`. Build with
the solver enabled on Linux x86_64. Check the package SHA-256 independently.
A public release with the same version has different contents. Keep its
candidate record unchanged. Use the image and digests in the run's environment
record. Set `ARCHIVE_DIR`, `OUTPUT_DIR`, `DIGEST`, `SERVER` and `GGUF` as
described below. Set `GPU_DIR` to a fresh scratch directory outside the
results tree. Only publish the filtered GPU samples. Keep raw server logs local.

On the Mac, run the provider in a separate terminal. For an exact comparison
with the [original provider arguments](../../docs/evidence/load-measurement-glimmer-provider.md),
use the archived fixture below. Its file digest is part of the comparison.

```sh
git show 8f38d05:qualification/glimmer/isolate.py > "$OUTPUT_DIR/original-isolate.py"
```

Use `"$OUTPUT_DIR/original-isolate.py"` in place of `qualification/glimmer/isolate.py`
in the next command for that comparison only. Use the current fixture for
the idle-copy experiment.

```sh
python3 qualification/glimmer/isolate.py "$SERVER" "$GGUF" "$GPU_DIR" \
  --context 819200 --slots 50 --split --sliding --standby-port 8082 --max-seconds 28800
```

The test instance uses loopback port 18082. If the regular llama-server
listens on 8082, the monitor identifies it during the wait and pins its PID
on startup. An operator can also supply a known standby PID via `--idle-peer`
instead of the port. The standby server's Metal counters must stay unchanged.

On this 96 GiB host the sliding-window layout reserves 40 GiB of headroom
under a 72 GiB combined GPU ceiling. It requires 20 minutes with no competing
submissions and at most 32 GiB already in use. The last 45 seconds must also
stay at or below 20% utilization. A reading above 72 GiB stops the test
provider. Earlier full-size cache layouts required 45 seconds with at most
6 GiB already in use and at most 20% utilization. These GPU bounds are
separate from the unchanged 512 MiB app and compiler RSS growth limit.

The monitor samples about every two seconds.
It checks for other model processes, Python clients using Metal and large
Metal clients. A new or missing tracked client, a change in GPU time or
last submission, missing samples or a provider restart invalidates isolation.
These are observations on a shared Mac. The file lock coordinates this
fixture only. An unrelated process could start and exit between samples.

Wait for `Ready`. The following commands use the `run_load` function below.
Supply the forecast approver's name as `APPROVER`. Use a fresh server for
the hour to avoid carrying over the smoke test's prompt cache.
For provider admission runs, `--affinity` configures `PI_LLAMA_SLOTS` from
the verified slot count. The server must support explicit `id_slot` on
Messages. Omit this switch when reproducing the earlier concurrent baseline.

```sh
run_load /results/full --slots 50 --io-slots 13 --affinity --approver "$APPROVER"
# Allow the monitor to capture a sample beyond the end of the run.
sleep 5
touch "$GPU_DIR/stop"
python3 qualification/glimmer/gpu_evidence.py "$GPU_DIR" "$OUTPUT_DIR/full"
PYTHONHASHSEED=0 python3 qualification/glimmer/verify.py "$OUTPUT_DIR/full" "$DIGEST"
```

For the comparison, append
`--baseline docs/evidence/load-runs/glimmer-concurrent-20261227/full`
to the verification command. This also checks the provider arguments,
runtime pin, topology, harness identity, forecast and every earlier setting.
The only additional service setting must be the verified llama.cpp slot count.

For the compact tool comparison use
`--baseline docs/evidence/load-runs/glimmer-provider-20261227/full` instead.
Keep the archived isolation fixture and `--affinity`. The reference hour
already sets the same 50 slots. All 33 limits must match.

To measure the model decision alone, use a separate diagnostic instance
with the same options on port 18082. From the checkout with the pinned
SIGIL compiler available, run
`python3 qualification/glimmer/probe_tools.py`. It alternates the order of
native and compact requests and checks tool names, arguments, a plain reply
and count receipts. Wall time covers generation and SIGIL parsing, excluding
the count preflight. This probe makes no tool dispatches. Never run it on
the server reserved for a qualification hour. The timing summarizer groups
complete provider timings by generated token count, independent of the
profile. It excludes cancellations without a matching timing pair.

After stopping the server, run the summarizer against the finished log
and save it as `provider-timings.json` in the verified run directory.
For a run with exactly one read per tool turn and no retries, run
`python3 qualification/glimmer/phase_timings.py "$OUTPUT_DIR/full" "$GPU_DIR/provider.log"`.
This reconstructs phases from per-slot generation counts and driver order.
It requires disjoint trace lengths between profiles and checks cancellation,
launch, audit and driver totals. It cannot match individual HTTP responses
to provider tasks. Results include cancelled tasks in elapsed time and
exclude unreported token counts from output medians.

For the separate-slot run without idle copies, add `--no-cache-idle-slots`
to both `isolate.py` and the `verify.py --baseline` command. Keep the
`measure.py` command identical. This disables saving every idle slot to
the RAM prompt cache on arrivals. It retains the 4,096 MiB cache ceiling,
the in-place KV state and all 50 contexts. The comparison checks the exact
additional flag and rejects any other change in the provider arguments.

The fixed Python hash seed makes the first failure reported by the repository
readiness check reproducible when both profiles fail. The driver computes
all failures independently. To check the isolation logic or generate
aggregate timings without copying any prompt text, run

```sh
python3 qualification/glimmer/test_gpu_evidence.py
python3 qualification/glimmer/test_conditions.py
python3 qualification/glimmer/summarize_provider.py "$GPU_DIR/provider.log"
```

Always signal `stop` after the run, including a failing run. The monitor
only stops its own child. The evidence exporter saves the idle interval,
measurement and process metadata, excluding model prompts and server logs.
The independent verifier rechecks the HTTP and turn deadlines, token limits,
the per-compiler concurrency, GPU activity, process samples and harness
verdict. An interrupted run cannot be resumed or combined with another run.

For the matched 75-second smoke tests omit `--split --sliding`, use
`--context 131072` and replace
`--approver "$APPROVER"` with `--smoke 50 --seconds 75`. Use a different
results directory for each run. For the split-cache smoke use 819200
tokens with `--split` alone. In all three cases there are 50 slots and each
session has a 16,384-token ceiling. The shared cache supports prefix reuse.

To reproduce the transport comparison without running a model, run this
command separately for each archive. It installs that package in a temporary
directory. A loopback fixture waits for all 50 requests before replying and
checks each request's synthetic credential. It then runs eight real SIGIL
parses and reports compiler RSS separately from the host.

```sh
docker run --rm --platform linux/amd64 -w /src \
  -v "$PWD:/src:ro" -v "$ARCHIVE_DIR:/candidate:ro" \
  -e PYTHONDONTWRITEBYTECODE=1 --entrypoint python3 \
  sigil-pi-h1-drill-amd64:20261112 qualification/glimmer/overlap.py \
  /candidate/sigil-pi-0.5.0-linux-x86_64.tar.gz "$DIGEST"
```

## Original two- and four-slot runs

Use the original fixture commit and toolchain for these historical archives.

Use the [environment record](../../docs/evidence/load-runs/glimmer-20261226/environment.json)
for the binary, weights, Linux image, archive digests and commits. Check both
local files with `shasum -a 256`. On the Mac, use a free loopback port for a
dedicated llama.cpp instance. The commands below assume that `SERVER` and
`GGUF` point to the verified server and Muse-Glimmer Q8_0 file.

```sh
"$SERVER" -m "$GGUF" --alias Muse-Glimmer-1.5-30B-Q8_0.gguf \
  -ngl 99 --jinja --reasoning off --seed 261014 --temp 0 --reasoning-effort low \
  --host 127.0.0.1 --port 18082 -c 65536 -np 4 --kv-unified \
  --kv-unified-per-slot 16384 --cache-ram 12288
```

For the two-slot comparison use `-c 32768 -np 2` in place of the last five
options starting at `-c`, and pass `--slots 2` to the fixture. Both settings
provide 16,384 tokens per slot. The four-slot variant shares KV memory and
allows up to 12 GiB of RAM for cached prompts. Keep the server isolated from
other traffic and never use health metadata alone as a generation check.

From the repository root on Docker Desktop, set `ARCHIVE_DIR` to the folder
containing the Linux tarball, `DIGEST` to its independently recorded SHA-256,
`OUTPUT_DIR` to an empty results folder, and `APPROVER` to the person who
approved the forecast. The runner requires the Python environment and Z3 from
the recorded image. Neither the host's credentials nor the host's session
store need to be mounted.

```sh
run_load() {
    docker run --rm --platform linux/amd64 -w /src \
      -v "$PWD:/src:ro" -v "$ARCHIVE_DIR:/candidate:ro" -v "$OUTPUT_DIR:/results" \
      -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/src --entrypoint python3 \
      sigil-pi-h1-drill-amd64:20261112 -u qualification/glimmer/measure.py \
      /candidate/sigil-pi-0.5.0-linux-x86_64.tar.gz "$DIGEST" "$@"
}
run_load /results/preflight --slots 4 --smoke 50 --seconds 75
run_load /results/full --slots 4 --approver "$APPROVER"
python3 qualification/glimmer/verify.py "$OUTPUT_DIR/full" "$DIGEST"
```

Review the smoke report before the full run. Smoke mode always exits nonzero.
The full run has 50 clients, 3,600 seconds of offered load after setup, and a
final drain. The harness measures until outstanding requests finish. Each run
requires a fresh output directory. The verifier rechecks the original verdict,
the repository readiness gate, the four-compiler topology and resource growth
from before setup. Its exit status is nonzero whenever any condition fails.

The local archive keeps the 0.5.0 version string and has a distinct SHA-256.
It was built at the engineering app commit using
`scripts.build_release.build_release(build_runtime=False, ...)`, the clean
pinned SIGIL source and the solver-enabled compiler extracted from the
verified published release. The package verifier checks the supplied archive
digest and manifest. The frozen candidate record remains unchanged. Any
change to the archive requires a new measurement.
