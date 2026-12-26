# Local Glimmer capacity run

This fixture runs the original `scripts/load_test.py` in a Linux x86_64
container against a fresh install of a separately verified archive. It reuses
the credential generator and five-second process sampler from the v0.5.0
measurement. All 25 chat credentials, one ops credential, signing material,
service logs and session storage are temporary. The two metadata reads before
and after the measurement identify the server. The only code sending model
requests is the app's SIGIL guest, including for token counting. No Ollama
adapter is involved.

## Reproduce the measurement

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
