"""v0.5.0 release + the capacity levers under test. BENCHMARK PROTOTYPE ONLY.

argv: <release root> <levers>, levers a comma list of:
  hostcall  the model call is made by the host, holding no compiler slot
  admit     turns pass bench/admission.py's controller first; a refusal is 429
            capacity_exhausted with Retry-After, before the turn begins
  nocount   no provider count call: the reservation uses a local upper bound
            (UTF-8 bytes of the exact request minus max_tokens); everything
            after it (headroom, output cap, receipt settlement) is unchanged
  noguard   with admit: no latency guard, so the only limit is provider slots +
            EXTRA_IN_FLIGHT turns in flight (fairness and Retry-After unchanged)
"""
import json
import runpy
import sys
import time

ROOT, LEVERS = sys.argv[1], set(filter(None, sys.argv[2].split(",")))
sys.path.insert(0, f"{ROOT}/app")
import serve_variant  # noqa: E402  (also puts the release's app/ on sys.path)
import agent  # noqa: E402
import product_service  # noqa: E402

unknown = LEVERS - {"hostcall", "admit", "nocount", "noguard"}
if unknown:
    raise SystemExit(f"unknown levers {sorted(unknown)}")
if "noguard" in LEVERS and "admit" not in LEVERS:
    raise SystemExit("noguard needs admit")
if "hostcall" in LEVERS:
    serve_variant.apply_hostcall()

if "nocount" in LEVERS:
    def _count_bound(self, payload, session):
        request = {k: v for k, v in payload.items() if k != "max_tokens"}
        # Every token of a byte-level tokenizer covers at least one byte of
        # the text it encodes; the JSON framing more than covers the chat
        # template's own tokens at these sizes. Over-reserving is safe: the
        # receipt settles the debit to actual usage.
        return len(json.dumps(request, ensure_ascii=False).encode())
    agent.PiAgent._count_input_tokens = _count_bound

if "admit" in LEVERS:
    from admission import AdmissionController
    if "noguard" in LEVERS:
        # The guard sticks at one turn once the turn-time average passes 7.5 s
        # (exploration doc §7.2); this run measures what that cost.
        AdmissionController.LATENCY_BUDGET_S = float("inf")
    controller = AdmissionController()
    print(f"admission: cap {controller.provider_slots + controller.EXTRA_IN_FLIGHT}, "
          f"latency budget {AdmissionController.LATENCY_BUDGET_S} s", file=sys.stderr, flush=True)
    original_acquire = product_service.DurableQuotaStore.acquire_turn

    class _Admitted:
        def __init__(self, lease):
            self._lease, self._started, self._left = lease, time.monotonic(), False

        def __getattr__(self, name):
            return getattr(self._lease, name)

        def release(self, *args, **kwargs):
            try:
                return self._lease.release(*args, **kwargs)
            finally:
                if not self._left:
                    self._left = True
                    controller.leave(time.monotonic() - self._started)

    def acquire_turn(self, tenant_id, **kwargs):
        # Fair by session: both v0.5.0 callers pass the internal session,
        # and in the 50-client run each session is one load client.
        key = (tenant_id, kwargs.get("session_id"))
        admitted, retry_after = controller.try_enter(key=key)
        controller._count(admitted)
        if not admitted:
            raise product_service.ProductError(
                429, "capacity_exhausted", "service at capacity",
                retry_after=max(1, int(retry_after)))
        try:
            return _Admitted(original_acquire(self, tenant_id, **kwargs))
        except BaseException:
            # The quota store refused it: the turn never began, so it is not
            # a 0-second turn for the EWMA, nor a turn charged to this key.
            controller.cancel(key)
            raise
    product_service.DurableQuotaStore.acquire_turn = acquire_turn

print(f"capacity prototype levers: {sorted(LEVERS)}", file=sys.stderr, flush=True)
sys.argv = [f"{ROOT}/app/product_main.py"]
runpy.run_path(f"{ROOT}/app/product_main.py", run_name="__main__")
