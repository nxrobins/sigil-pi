"""Summarize llama.cpp b13562 timing lines. Never export prompts or log lines."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import median
import sys


def summarize(path):
    raw = path.read_bytes()
    launched = {}
    cancels = []
    windows = defaultdict(Counter)
    prompt_sizes = defaultdict(list)
    prefill = {}
    timings = defaultdict(list)
    for line in raw.decode("utf-8", "replace").splitlines():
        clock = re.match(r"^(\d+)\.(\d+)\.(\d+)\.(\d+) ", line)
        if not clock:
            continue
        minute, second, ms, us = map(int, clock.groups())
        timestamp = (minute * 60 + second) * 1000000 + ms * 1000 + us
        start = minute // 5 * 5
        counts = windows[start]
        if event := re.search(r"task (\d+) \| processing task,", line):
            launched[int(event[1])] = timestamp
            counts["launches"] += 1
        if event := re.search(r"cancel task, id_task = (\d+)", line):
            counts["cancellations"] += 1
            if int(event[1]) in launched:
                cancels.append((timestamp - launched[int(event[1])]) / 1000000)
        if event := re.search(r"prompt eval time =.*?ms /\s*(\d+) tokens", line):
            prompt_sizes[start].append(int(event[1]))
            counts["reported_prompt_timings"] += 1
        # Pair by task, since timings from different slots can interleave.
        # Only complete timings are comparable. Output length is observable
        # in the log but neither the request profile nor the answer is.
        if event := re.search(
                r"task (\d+) \|\s+(prompt )?eval time =\s+([\d.]+) ms /\s*(\d+) tokens", line):
            task, prompt, ms, tokens = event.groups()
            if prompt:
                prefill[task] = float(ms)
            elif task in prefill:
                n = int(tokens)
                bucket = next(label for upper, label in (
                    (9, "0-9"), (15, "10-15"), (45, "16-45"), (120, "46-120"),
                    (float("inf"), "121+")) if n <= upper)
                timings[bucket].append((n, prefill.pop(task), float(ms)))
        if event := re.search(r"select: id\s+(\d+) .*selected slot by id \((\d+)\)", line):
            counts["explicit_slot_selections"] += 1
            if event[1] != event[2]:
                counts["slot_mismatches"] += 1
        if "removing oldest entry" in line:
            counts["cache_evictions"] += 1
        if "stop processing:" in line:
            counts["releases"] += 1
    lengths = {}
    for bucket, values in sorted(timings.items()):
        outputs, prompts, decodes = zip(*values)
        lengths[bucket] = dict(
            samples=len(values), median_output_tokens=median(outputs),
            median_prefill_ms=median(prompts), median_decode_ms=median(decodes))
    return dict(timed_by_output_tokens=lengths, source_sha256=sha256(raw).hexdigest(), totals=dict(sum(windows.values(), Counter())),
                matched_cancellations=len(cancels),
                median_launch_to_cancel_seconds=round(median(cancels), 3) if cancels else None,
                cancellations_after_55_to_65_seconds=sum(55 <= t <= 65 for t in cancels),
                by_provider_uptime=[dict(start_minute=start, **counts,
                    median_timed_prompt_tokens=median(prompt_sizes[start]) if prompt_sizes[start] else None)
                    for start, counts in sorted(windows.items())])


if __name__ == "__main__":
    print(json.dumps(summarize(Path(sys.argv[1])), indent=2))
