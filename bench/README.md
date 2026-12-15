# Capacity benchmarks

The scripts behind [docs/capacity-supremum-exploration.md](../docs/capacity-supremum-exploration.md).
They are benchmark prototypes. Several patch a release's `agent` and `product_service` at run
time to try a design; none of that is product code, and nothing here is part of the gate.

They were rebuilt from session transcripts after the original copies were lost: every write
and edit of each file was replayed in order, and every edit had to match its target exactly.
The raw run data is gone; the doc's tables are the record.

## What you need

- **The v0.5.0 release**, extracted: `sigil-pi-0.5.0-linux-x86_64` (archive sha256
  `136dc95a…`, the digest `load_ab.py` reports to the harness).
- **Docker** that runs `linux/amd64` (Rosetta on Apple silicon), and an image with Python 3.12
  that runs the release. The runs used a local image tagged
  `sigil-pi-h1-drill-amd64:20261112`, the image of the original v0.5.0 load run.
- **Ollama** on the Docker host's port 11434 serving `inkling-2-mini`. The runs used Ollama
  0.40.19 and model digest `4645c417…`.
- **macOS**, for `gpu_watch.py` (`ioreg`, `vm_stat`) and `knee_run.sh` (zsh).

## Scripts

Running load:

| Script | What it does |
|---|---|
| `load_ab.py` | One load run inside the container: auth files, a loopback adapter to Ollama that records upstream latency and calls in flight, the service, then the harness. |
| `serve_variant.py` | The release as shipped (`baseline`) or with the model call made by the host instead of a compiler slot (`hostcall`). |
| `serve_supremum.py` | The release plus any of the levers `hostcall`, `admit`, `nocount`, `noguard` (doc §5, §7). |
| `admission.py` | The fair admission policy behind `admit`. |
| `load_test_backoff.patch` | Applied to `scripts/load_test.py`: a `429` is retried after its `Retry-After` and counted apart from measured requests. This is the scoring proposed in #61; once that lands, use the harness as is. |
| `knee_run.sh` | A sustained 50-client run with GPU and memory sampling, optional powermetrics, and an optional mid-run runner restart (doc §7.5). |

Timing one turn:

| Script | What it does |
|---|---|
| `turn_bench.py` | Times whole product turns, one client and then a pair, and splits each into forge, compiler, model HTTP, audit, quota and session time. |
| `serve_instrumented.py` | The release unchanged, with timing wrappers; used by `turn_bench.py`. |

Probing the provider:

| Script | What it does |
|---|---|
| `parallel_probe.py` | Does an Ollama port serve requests concurrently? Serial against concurrent. |
| `history_probe.py` | Does a long history, or switching sessions, slow one call? Replays a run's stored transcripts. |
| `late_service_probe.py` | Back-to-back provider time of a run's late turns, from its stored transcripts. |
| `recovery_probe.py` | Short decode-bound calls, used before and after rest. |

Analysis:

| Script | What it does |
|---|---|
| `compare.py` | Side-by-side summary of `load_ab.py` runs. |
| `hour_bins.py` | Per-10-minute throughput, latency and concurrency from a run's service log. |
| `ollama_busy.py` | Provider busy time and per-call service time from Ollama's log. |
| `ollama_calls.py` | Prefix-cache result, prefill and decode per call from Ollama's log. |
| `gpu_watch.py` | Samples GPU utilization and driver memory, the runner's RSS, `vm_stat` and busy processes every few seconds, without sudo. |
| `knee_analyze.py` | Lines decode speed up with `gpu_watch.py` (and powermetrics, if present) minute by minute, and compares the 5 minutes either side of the slowdown. |

## Running

An hour with admission control (doc §7.1), from the repo root:

```bash
export RELEASE=/path/to/sigil-pi-0.5.0-linux-x86_64 OUT=$PWD/bench/out
mkdir -p "$OUT"
patch -o "$OUT/load_test_backoff.py" scripts/load_test.py bench/load_test_backoff.patch
docker run --rm --platform linux/amd64 \
  -e SERVER_SCRIPT=serve_supremum.py -e HARNESS=/out/load_test_backoff.py \
  -v "$RELEASE":/rel:ro -v "$PWD":/src:ro -v "$PWD/bench":/bench:ro -v "$OUT":/out \
  sigil-pi-h1-drill-amd64:20261112 \
  python3 /bench/load_ab.py /rel /src /out/fair-hour-50 hostcall,admit,nocount 3600 50
python3 bench/compare.py bench/out/fair-hour-50
python3 bench/hour_bins.py bench/out/fair-hour-50
python3 bench/ollama_busy.py /opt/homebrew/var/log/ollama.log bench/out/fair-hour-50
```

Add `noguard` to the levers for the guard-off hour (§7.4).

The reload test (§7.5), 42 minutes of load with the runner restarted at minute 15:

```bash
RELEASE=/path/to/sigil-pi-0.5.0-linux-x86_64 zsh bench/knee_run.sh nopm dur=2520 name=reload-42 reload=900
python3 bench/knee_analyze.py bench/out/reload-42-host
```

Leave out `nopm` to have `knee_run.sh` wait, up to 2 hours, for a powermetrics trace in the
run's `-host` directory. Start it yourself, since it needs sudo:

```bash
sudo powermetrics --samplers gpu_power,cpu_power,thermal,tasks --show-process-gpu -i 5000 -n 480 -f plist -o bench/out/knee-25-host/powermetrics.plist
```

Run output goes to `bench/out/`, which git ignores.
