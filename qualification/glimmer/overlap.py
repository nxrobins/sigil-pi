"""Prove the packaged SIGIL can hold 50 independent HTTP requests in flight.

This is a loopback transport check. It never generates text or qualifies a model.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.release_drill import _install_artifact


def check(install, root):
    app = install["root"] / "app"
    sys.path.insert(0, str(app))
    os.environ["SIGIL_ROOT"] = str(install["root"] / "runtime")
    from agent import PiAgent, SessionStore
    from product_main import build_runtime
    import toolchain

    arrived = set()
    mutex = threading.Lock()
    release = threading.Event()

    class Server(ThreadingHTTPServer):
        request_queue_size = 128

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            with mutex:
                if body in arrived or self.headers.get("x-key") != "test-" + body.decode():
                    self.send_error(400)
                    return
                arrived.add(body)
                if len(arrived) == 50:
                    release.set()
            if not release.wait(20):
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with Server(("127.0.0.1", 0), Handler) as server, build_runtime(
            toolchain.resolve().forge_bin, 40, toolchain.verify_binary, pool_size=4, io_slots=13) as pool:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_port}/fixture"
            agent = PiAgent(endpoint, "unused", SessionStore(root / "sessions"),
                            root / "sandboxes", mcp=pool)
            source = agent._compose((app / "tools/agent_turn.sigil").read_text(), ["http"])

            def call(index):
                grants = {"http_timeout_ms": 30000, "net": ["127.0.0.1"],
                          "secret": [f"key=test-{index}"]}
                result = pool.forge(source, grants=grants, timeout_s=35, fuel=20000000,
                                    input=endpoint + "|x-key: {{secret:key}}|" + str(index))
                return result["data"]["output_text"] == str(index)

            def rss():
                pids = [lane._client._proc.pid for lane in pool._lanes]
                return [int(Path(f"/proc/{pid}/statm").read_text().split()[1])
                        * os.sysconf("SC_PAGE_SIZE") for pid in pids]

            initial = rss()
            start = time.monotonic()
            with ThreadPoolExecutor(50) as threads:
                replies = list(threads.map(call, range(50)))
            elapsed = time.monotonic() - start
            model = rss()
            for i in range(8):
                content = {"content": [{"type": "text", "text": str(i)}]}
                if agent._parse(json.dumps(content)) != [("text", str(i))]:
                    raise RuntimeError("incorrect SIGIL parse result")
            parsed = rss()
            if not (len(arrived) == 50 and all(replies) and pool.generation == 4
                    and not pool.unhealthy_replacements):
                raise RuntimeError("overlap, response identity or process check failed")
            print(json.dumps(dict(artifact=install["sha256"], simultaneous=len(arrived),
                                  matched=sum(replies), generations=pool.generation,
                                  replacements=pool.unhealthy_replacements,
                                  elapsed_s=round(elapsed, 3), compiler_rss_bytes=dict(
                                      initial=initial, after_http=model, after_parse=parsed)), indent=2))
        finally:
            release.set()
            server.shutdown()
            thread.join(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        installed = _install_artifact(args.archive, path / "install", "candidate")
        if installed["sha256"] != args.sha256:
            raise ValueError("wrong artifact digest")
        check(installed, path)
