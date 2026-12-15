"""Run the release's product_main unchanged, with timing wrappers on its parts.

argv: <release root> <span log path>. Each wrapped call appends one JSON line:
thread id, label, start (monotonic), duration, and for forges the kind.
Nothing the release decides is changed; wrappers only time and pass through.
"""
import functools
import json
import runpy
import sys
import threading
import time

ROOT, LOG = sys.argv[1], sys.argv[2]
sys.argv = [f"{ROOT}/app/product_main.py"]
sys.path.insert(0, f"{ROOT}/app")
import agent  # noqa: E402
import product_service  # noqa: E402
import runtime_client  # noqa: E402

_lock = threading.Lock()
_out = open(LOG, "a", buffering=1)


def _emit(record):
    with _lock:
        _out.write(json.dumps(record) + "\n")


def wrap(cls, name, label, detail=None):
    original = getattr(cls, name)

    @functools.wraps(original)
    def timed(*args, **kwargs):
        started = time.monotonic()
        try:
            return original(*args, **kwargs)
        finally:
            record = {"tid": threading.get_ident(), "what": label, "t0": started,
                      "dt": time.monotonic() - started}
            if detail is not None:
                record["detail"] = detail(args, kwargs)
            _emit(record)

    setattr(cls, name, timed)


wrap(product_service.ProductService, "dispatch", "dispatch", lambda a, k: f"{a[1]} {a[2]}")
for name in ("admit_request", "acquire_turn", "reserve_model_tokens",
             "reconcile_model_tokens", "settle_turn", "release_turn"):
    wrap(product_service.DurableQuotaStore, name, f"quota.{name}")
wrap(product_service.ProductDataManager, "footprint", "footprint")
wrap(agent.PiAgent, "turn_with_usage", "agent.turn")
wrap(agent.PiAgent, "_forge", "forge", lambda a, k: k.get("kind", "?"))
wrap(agent.AuditLog, "append_or_raise", "audit.append")
wrap(agent.SessionStore, "load", "session.load")
wrap(agent.SessionStore, "save", "session.save")
wrap(runtime_client.SupervisedRuntime, "forge", "compiler.forge")
runpy.run_path(f"{ROOT}/app/product_main.py", run_name="__main__")
