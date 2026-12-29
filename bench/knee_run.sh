#!/bin/zsh
# Sustained 50-client load long enough to cross Inkling's decode knee (~20 min), timed
# against a powermetrics trace the user starts with sudo (docs/capacity-supremum-
# exploration.md §7.5). Run from anywhere: zsh bench/knee_run.sh [args].
# Environment:
#   RELEASE     required: an extracted sigil-pi-0.5.0-linux-x86_64 release directory
#   BENCH_OUT   run output (default bench/out, which git ignores)
#   IMAGE       linux/amd64 image with Python 3.12 that runs the release
#               (default sigil-pi-h1-drill-amd64:20261112, the image the runs used)
#   OLLAMA_LOG  Ollama's server log (default Homebrew's)
# argv, any order:
#   nopm        start at once without powermetrics, so GPU clock and power go unrecorded;
#               gpu_watch.py's sudo-free samples (GPU busy %, GPU memory, runner RSS, swap,
#               busy processes) still run
#   dur=S       load length in seconds (default 1500)
#   name=N      output dirs $BENCH_OUT/N and $BENCH_OUT/N-host (default knee-25)
#   reload=S    S seconds after the harness starts, drain this adapter's requests and ask
#               a dedicated, initially idle Ollama to unload Inkling. The next benchmark
#               request loads it again. See adapter.json for the observed transitions.
# Phases (marks.jsonl):
#   armed      waiting for powermetrics' output file to appear (up to 2 h; skipped by nopm)
#   baseline   60 s idle, GPU and memory at rest
#   load       dur seconds, same levers as noguard-hour-50 (provider saturated, fixed cap 3)
#   rest-1m    3 probe calls after 60 s idle
#   rest-4m    8 probe calls after 4 min idle (under Ollama's 5-min keep-alive,
#              so the same runner process answers)
set -u
BENCH=${0:A:h}
REPO=${BENCH:h}
RELEASE=${RELEASE:?set RELEASE to an extracted sigil-pi-0.5.0-linux-x86_64 release directory}
RELEASE=${RELEASE:A}
OUT=${BENCH_OUT:-$BENCH/out}
IMAGE=${IMAGE:-sigil-pi-h1-drill-amd64:20261112}
L=${OLLAMA_LOG:-/opt/homebrew/var/log/ollama.log}
nopm=0 dur=1500 O=knee-25 reload_at=0
for a in "$@"; do
  case $a in
    nopm) nopm=1 ;;
    dur=<->) dur=${a#dur=} ;;
    name=?*) O=${a#name=} ;;
    reload=<->) reload_at=${a#reload=} ;;
    *) print "unknown argument: $a"; exit 2 ;;
  esac
done
(( dur > 0 && reload_at < dur )) || { print "need dur > 0 and 0 <= reload < dur"; exit 2 }
H=$OUT/$O-host
PM=$H/powermetrics.plist

mark() {
  python3 -c "import json,sys,time; print(json.dumps({'t': round(time.time(), 2), 'phase': sys.argv[1]}))" "$1" >> $H/marks.jsonl
  print -r -- "$(date '+%H:%M:%S') $1"
}
digest() {
  python3 $BENCH/ollama_reload.py
}
calls() { grep -c 'POST     "/v1/messages"' $L }

[ -e $OUT/$O ] && { print "$OUT/$O already exists"; exit 2 }
docker info > /dev/null 2>&1 || { print "Docker is not reachable; start Docker Desktop first"; exit 4 }
mkdir -p $H || exit 5
log_start=$(wc -l < $L | tr -d ' ')
before=$(digest) || exit 6
print "inkling before: $before"
print "ollama /v1/messages before: $(calls)"
python3 $BENCH/gpu_watch.py $H/gpu.jsonl 5 &
watcher=$!
trap 'kill $watcher 2>/dev/null' EXIT

if (( nopm )); then
  mark "nopm: running without powermetrics"
else
  mark armed
  # -e, not -s: powermetrics creates its -o file at start but may buffer what it writes.
  for i in {1..1440}; do [ -e $PM ] && break; sleep 5; done
  [ -e $PM ] || { mark "gave up: no powermetrics output after 2 h"; exit 3 }
fi

mark baseline
sleep 60

mark load
docker run --rm --platform linux/amd64 -e SERVER_SCRIPT=serve_supremum.py \
  -e RELOAD_AT=$reload_at -e INKLING_DIGEST=$before \
  -v $RELEASE:/rel:ro -v $REPO:/src:ro -v $BENCH:/bench:ro -v $OUT:/out $IMAGE \
  python3 /bench/load_ab.py /rel /src /out/$O hostcall,admit,nocount,noguard $dur 50 > $H/load.out 2>&1
result=$?
mark "load done (exit $result)"
if (( result != 0 )) || [[ ! -s $OUT/$O/adapter.json || ! -s $OUT/$O/load-test.json ]]; then
  mark "load or reload failed: see load.out"
  tail -5 $H/load.out
  exit 5
fi

sleep 60
mark rest-1m
python3 $BENCH/recovery_probe.py 3 rest-1m | tee -a $H/recovery.txt
sleep 180
mark rest-4m
python3 $BENCH/recovery_probe.py 8 rest-4m | tee -a $H/recovery.txt
mark done
sleep 15

after=$(digest) || exit 6
print "inkling after: $after"
[[ $after == $before ]] || { print "Inkling digest changed during the run"; exit 6 }
print "ollama /v1/messages after: $(calls)"
print "runner events during the run:"
tail -n +$log_start $L | grep -E "starting mlx runner|stopping mlx runner|MLX automatic parallelism" | cut -c1-170
print "tracebacks in service.log: $(grep -c Traceback $OUT/$O/service.log 2>/dev/null)"
tail -3 $H/load.out
