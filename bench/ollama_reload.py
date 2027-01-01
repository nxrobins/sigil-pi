"""Opt-in Inkling unload experiment. The CLI only reads the installed digest."""

import http.client
import json
import re
import subprocess
import time
from contextlib import closing


MODEL = "inkling-2-mini:latest"
NAMES = (MODEL, "inkling-2-mini")


def request(upstream, path, payload=None):
    with closing(http.client.HTTPConnection(*upstream, timeout=5)) as conn:
        if payload is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Ollama {path} returned HTTP {response.status}")
        data = json.loads(response.read())
        if not isinstance(data, dict) or "error" in data:
            raise RuntimeError(f"unexpected Ollama {path} response")
        return data


def models(upstream, path):
    rows = request(upstream, path).get("models")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError(f"invalid model list from {path}")
    return rows


def installed_digest(upstream):
    matches = [m for m in models(upstream, "/api/tags") if m.get("name") in NAMES]
    if (len(matches) != 1 or not isinstance(matches[0].get("digest"), str)
            or not re.fullmatch("[0-9a-f]{64}", matches[0]["digest"])):
        raise RuntimeError(f"expected one installed {MODEL} with a valid digest")
    return matches[0]["digest"]


def check_idle(upstream, digest):
    if installed_digest(upstream) != digest:
        raise RuntimeError("Inkling digest differs from the host's preflight")
    if models(upstream, "/api/ps"):
        raise RuntimeError("reload requires a dedicated Ollama with no models initially loaded")


def loaded(upstream, digest):
    rows = models(upstream, "/api/ps")
    if not rows:
        return False
    if (len(rows) != 1 or rows[0].get("name") not in NAMES
            or rows[0].get("model", MODEL) not in NAMES or rows[0].get("digest") != digest):
        raise RuntimeError("expected only the original Inkling model on this Ollama")
    return True


def wait_loaded(upstream, digest, harness, expected, timeout):
    end = time.monotonic() + timeout
    while loaded(upstream, digest) != expected:
        if harness.poll() is not None or time.monotonic() >= end:
            raise RuntimeError("could not verify Inkling " + ("reload" if expected else "unload"))
        time.sleep(0.25)


def reload_during_run(harness, seconds, upstream, digest, drain):
    """Schedule against the live harness. Never leave a detached reload timer."""
    record = {"at_seconds": seconds, "digest": digest, "verified": False}
    try:
        harness.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        pass
    else:
        record["error"] = "harness stopped before scheduled reload"
        return record

    try:
        record["pause_at"] = time.time()
        with drain():
            if installed_digest(upstream) != digest or not loaded(upstream, digest):
                raise RuntimeError("the benchmark's Inkling model is no longer loaded")
            if harness.poll() is not None:
                raise RuntimeError("harness stopped before unload")
            reply = request(upstream, "/api/generate",
                            {"model": MODEL, "keep_alive": 0, "stream": False})
            if (reply.get("done") is not True or reply.get("done_reason") != "unload"
                    or reply.get("model") not in NAMES):
                raise RuntimeError("Ollama did not acknowledge the Inkling unload")
            wait_loaded(upstream, digest, harness, False, timeout=10)
            record["unloaded_at"] = time.time()
        # Only the run's ordinary requests should load Inkling again.
        wait_loaded(upstream, digest, harness, True, timeout=60)
        record.update(verified=True, reloaded_at=time.time())
    except (OSError, http.client.HTTPException, ValueError, RuntimeError) as error:
        record["error"] = str(error)
    return record


if __name__ == "__main__":
    print(installed_digest(("127.0.0.1", 11434)))
