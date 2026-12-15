"""Run the release's product_main as shipped ("baseline") or with the model call
made by the host ("hostcall"). BENCHMARK PROTOTYPE ONLY, never product code.

argv: <release root> <baseline|hostcall>

hostcall intercepts exactly the forges that run tools/agent_turn.sigil (the
generation call and the token count) and performs that HTTP exchange in Python,
WITHOUT taking a compiler slot. Kept the same as the guest: the input format,
the {{secret:NAME}} substitution from the secret grant, no redirects, the
http_timeout_ms budget, guest-style error strings so _llm_error_code and the
retry rules see the same codes (non-2xx -> its status, transport/budget -> 502),
TimeoutError once the turn deadline passes, and one strict audit record per call.
Every other forge (parsing, tools) still runs in the compiler pool.
"""
import http.client
import runpy
import socket
import ssl
import sys
import time
import urllib.parse

ROOT, VARIANT = sys.argv[1], sys.argv[2]
sys.argv = [f"{ROOT}/app/product_main.py"]
if f"{ROOT}/app" not in sys.path:
    sys.path.insert(0, f"{ROOT}/app")
import agent  # noqa: E402

MAX_BODY = 8 * 1024 * 1024
_original_forge = agent.PiAgent._forge


def _guest_error(code):
    return None, f"R803: tool trapped: tool returned error ({code})"


def _host_exchange(self, input_text, grants, kind, session):
    deadline = getattr(self._turn_context, "deadline", None)
    url, headers_text, body = input_text.split("|", 2)
    secrets = dict(item.split("=", 1) for item in (grants or {}).get("secret", []))
    headers = {}
    for line in headers_text.split("\n"):
        name, _, value = line.partition(":")
        value = value.strip()
        for secret_name, secret in secrets.items():
            value = value.replace("{{secret:%s}}" % secret_name, secret)
        headers[name.strip()] = value
    budget = (grants or {}).get("http_timeout_ms", 60_000) / 1000
    started = time.monotonic()
    if deadline is not None:
        remaining = deadline - started
        if remaining <= 0:
            raise TimeoutError("turn deadline exceeded before provider call")
        budget = min(budget, remaining)
    parts = urllib.parse.urlsplit(url)
    if parts.hostname not in (grants or {}).get("net", []):
        out, err = _guest_error(403)
    else:
        connection_class = (http.client.HTTPSConnection if parts.scheme == "https"
                            else http.client.HTTPConnection)
        extra = {"context": ssl.create_default_context()} if parts.scheme == "https" else {}
        conn = connection_class(parts.hostname, parts.port, timeout=budget, **extra)
        try:
            path = parts.path + (f"?{parts.query}" if parts.query else "")
            conn.request("POST", path, body=body.encode(), headers=headers)
            response = conn.getresponse()
            raw = response.read(MAX_BODY + 1)
            if time.monotonic() - started > budget:
                out, err = _guest_error(502)
            elif 300 <= response.status < 400:
                out, err = _guest_error(403)
            elif not 200 <= response.status < 300:
                out, err = _guest_error(response.status)
            elif len(raw) > MAX_BODY:
                out, err = _guest_error(413)
            else:
                out, err = raw.decode(), None
        except (OSError, http.client.HTTPException, socket.timeout):
            out, err = _guest_error(502)
        finally:
            conn.close()
    if deadline is not None and time.monotonic() >= deadline:
        if session is not None:
            self.audit.record(session=session, kind=kind, source="host:provider-http",
                              input_text=input_text, output=None,
                              err="turn_deadline_exceeded", grants=grants, fuel=0)
        raise TimeoutError("turn deadline exceeded during provider call")
    if session is not None:
        self.audit.record(session=session, kind=kind, source="host:provider-http",
                          input_text=input_text, output=out, err=err, grants=grants, fuel=0)
    return out, err


def _forge(self, source, input_text, grants, fuel=20_000_000, kind="unknown", session=None):
    if self._llm_src is not None and source == self._llm_src:
        return _host_exchange(self, input_text, grants, kind, session)
    return _original_forge(self, source, input_text, grants, fuel=fuel, kind=kind, session=session)


def apply_hostcall():
    agent.PiAgent._forge = _forge


if __name__ == "__main__":
    if VARIANT == "hostcall":
        apply_hostcall()
    elif VARIANT != "baseline":
        raise SystemExit(f"unknown variant {VARIANT!r}")
    runpy.run_path(f"{ROOT}/app/product_main.py", run_name="__main__")
