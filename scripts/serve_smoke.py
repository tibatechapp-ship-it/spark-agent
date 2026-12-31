"""Offline serve smoke test for the SPARK entry.

Proves, without Docker, a model key, or the competition kit, that the built
entry does what the serve container demands of it:

1. ``serve.py`` binds ``0.0.0.0:$PORT`` and announces it (``listening on``),
2. it accepts a WebSocket connection and a valid task frame,
3. it speaks the competition protocol (its ``exec`` requests are answered and
   its ``log`` frames arrive),
4. it attempts the model call at ``OPENAI_BASE_URL`` through the whole stack
   (a local dummy endpoint records the hit; ``OPENAI_LOG=debug`` puts the
   request lines in the serve output),
5. it degrades cleanly when the model endpoint fails (HTTP 500 forever): the
   step time budget wraps the pipeline up and the session still ends with a
   ``done`` (or, worst case, ``error``) frame, and
6. the server process survives both a finished session and a malformed first
   frame, i.e. it does not crash.

The fake model endpoint answers every request with HTTP 500, standing in for
a model API without a key. The fake evaluator answers protocol requests with
empty but well-formed results (there is no task container offline).

What "good" looks like (also printed by the run):

    [PASS] listen: ... printed "listening on <port>" within <n> s
    [PASS] task frame accepted: server sent <n> frames after the task message
    [PASS] protocol: answered <n> exec request(s)
    [PASS] model attempt: dummy endpoint received <n> POST(s)
          first model request: model='claude-opus-5-5', reasoning_effort='max',
                               max_completion_tokens=32000
    [PASS] clean end: received done after <n> s
    [PASS] still serving: malformed first frame answered with a protocol error
    [PASS] no crash: serve process still alive at teardown
    RESULT: PASS

Run it via ``scripts/serve_smoke.sh`` (which builds the same venv the
submission ``install`` command builds), or directly with a venv python:

    scripts/../<venv>/bin/python scripts/serve_smoke.py

Exit code 0 means every check passed; 1 means at least one failed.
"""

import argparse
import asyncio
import base64
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

# The task frame mirrors docs/protocol.md's opening message and the kit's
# smoke task; a short agent_timeout_sec keeps the run fast: with the model
# endpoint failing, the pipeline's step budgets wrap up within it.
DEFAULT_AGENT_TIMEOUT = 20
LISTEN_WAIT = 30  # kit allows 120 s; anything near 30 s offline is a bug
OVERALL_WAIT = 150  # hard stop for the whole smoke
# Mirrors submission.yaml env (kept in sync by tests/test_submission.py).
SPARK_ENV = {
    "SPARK_PLAN_SHARE": "0.15",
    "SPARK_CHECK_SHARE": "0.25",
    "SPARK_MAX_FIX_ROUNDS": "2",
    "SPARK_MAX_OUTPUT_TOKENS": "32000",
    "SPARK_COMPACT_AT_TOKENS": "150000",
    "SPARK_STREAM": "1",
}
PROXY_VARS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)


def free_port():
    """Returns a free TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class RecordingHandler(BaseHTTPRequestHandler):
    """Stands in for the model gateway: records hits, always fails."""

    hits = []  # (method, path) pairs, appended from the server thread
    bodies = []  # request bodies, so the run can show what was asked

    def do_POST(self):  # pylint: disable=invalid-name
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        type(self).hits.append((self.command, self.path))
        type(self).bodies.append(body)
        body = json.dumps({"error": {"message": "smoke: no model behind me"}})
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):  # pylint: disable=invalid-name
        type(self).hits.append((self.command, self.path))
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):  # keep the smoke output clean
        pass


class ModelEndpoint:
    """A local HTTP server playing the (broken) model API."""

    def __init__(self):
        RecordingHandler.hits = []  # class-level state: reset per endpoint
        RecordingHandler.bodies = []
        self.port = free_port()
        self._server = ThreadingHTTPServer(
            ("127.0.0.1", self.port), RecordingHandler
        )
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    @property
    def hits(self):
        return list(RecordingHandler.hits)

    def start(self):
        self._thread.start()

    def stop(self):
        self._server.shutdown()
        self._server.server_close()


def read_stream(stream, sink, echo, prefix):
    """Reads lines from `stream` into `sink` (and echoes them)."""

    for line in iter(stream.readline, ""):
        text = line.rstrip("\n")
        sink.append(text)
        if echo:
            print(f"{prefix}{text}", flush=True)


def start_serve(python, repo, port, model_base_url, echo):
    """Starts serve.py as the serve container would, with a dummy model env."""
    env = {
        **{k: v for k, v in os.environ.items() if k not in PROXY_VARS},
        "PORT": str(port),
        "MODEL_API": "google-cloud/claude-opus-5-5",  # mirrors submission.yaml
        "MODEL_NAME": "claude-opus-5-5",
        "MODEL_BASE_URL": model_base_url,
        "MODEL_API_KEY": "dummy-key",
        "OPENAI_BASE_URL": model_base_url,
        "OPENAI_API_KEY": "dummy-key",
        "OPENAI_LOG": "debug",  # makes the SDK log each request to stderr
        **SPARK_ENV,
    }
    # argv is the chosen interpreter and this repo's own serve.py —
    # no untrusted input reaches the command line.
    proc = subprocess.Popen(  # pylint: disable=consider-using-with  # nosec B603
        [python, str(repo / "serve.py")],
        cwd=repo,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,  # its own process group for teardown
    )
    out, err = [], []
    for stream, sink, pfx in (
        (proc.stdout, out, "serve | "),
        (proc.stderr, err, "serve! | "),
    ):
        threading.Thread(
            target=read_stream, args=(stream, sink, echo, pfx), daemon=True
        ).start()
    return proc, out, err


def wait_for_line(lines, needle, timeout):
    """Returns the line containing `needle`, or "" after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for line in lines:
            if needle in line:
                return line
        time.sleep(0.05)
    return ""


def stop_serve(proc):
    """Terminates the serve process group, escalating to SIGKILL."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        proc.wait(timeout=5)


def task_frame(agent_timeout):
    """The opening message, mirroring docs/protocol.md."""
    return {
        "type": "task",
        "protocol": 1,
        "session": "smoke-0001",
        "instruction": (
            "Write /app/hello.txt containing the single line: hello"
        ),
        "workdir": "/app",
        "limits": {
            "agent_timeout_sec": agent_timeout,
            "exec_timeout_sec": 600,
            "max_output_bytes": 100000,
            "max_write_bytes": 10000000,
        },
        "mcp_servers": [],
    }


async def run_task(ws, agent_timeout, answered, events):
    """Sends the task, answers protocol requests, collects frames.

  Returns "done", "error", or "timeout" (no end frame before the deadline).
  """
    await ws.send(json.dumps(task_frame(agent_timeout)))
    deadline = time.monotonic() + agent_timeout * 2 + 30
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return "timeout"
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=left)
        except (TimeoutError, ConnectionClosed):  # TimeoutError: asyncio timeout
            return "timeout"
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind in ("exec", "read_file", "write_file", "http"):
            answered[kind] = answered.get(kind, 0) + 1
            await ws.send(json.dumps(fake_result(kind, msg)))
        elif kind == "log":
            events.append(("log", str(msg.get("text", ""))[:160]))
        elif kind == "usage":
            events.append(("usage", json.dumps(msg)[:160]))
        elif kind in ("done", "error"):
            events.append((kind, json.dumps(msg)[:240]))
            return kind
        # anything else: ignore


def fake_result(kind, request):
    """A well-formed result for one protocol request (no task container)."""
    rid = request.get("id")
    if kind == "exec":
        return {
            "type": "result", "id": rid, "ok": True, "exit_code": 0,
            "output": "smoke: no task container; empty output",
            "truncated": False, "timed_out": False,
        }
    if kind == "read_file":
        content = base64.b64encode(b"smoke\n").decode()
        return {
            "type": "result", "id": rid, "ok": True, "content_b64": content,
            "size": 6, "truncated": False,
        }
    if kind == "write_file":
        size = len(base64.b64decode(request.get("content_b64") or ""))
        return {"type": "result", "id": rid, "ok": True, "size": size}
    return {"type": "result", "id": rid, "ok": False,
            "error": "smoke: no MCP servers"}


async def probe_bad_first_frame(port):
    """Connects again and sends garbage; expects a protocol error frame back.

  A crash here (or a dead socket) would fail the task in evaluation: the
  server must keep serving after any single bad connection.
  """
    async with connect(f"ws://127.0.0.1:{port}") as ws:
        await ws.send("this is not json")
        raw = await asyncio.wait_for(ws.recv(), timeout=10)
        msg = json.loads(raw)
        return msg.get("type") == "error" and "task" in msg.get("message", "")


def report(checks):
    """Prints the check results and returns the overall verdict."""
    print()
    for name, ok, note in checks:
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name}: {note}")
    passed = sum(1 for _, ok, _ in checks if ok)
    print(f"RESULT: {'PASS' if passed == len(checks) else 'FAIL'}"
          f" ({passed}/{len(checks)} checks)")
    return passed == len(checks)


async def amain(args):
    checks = []
    endpoint = ModelEndpoint()
    endpoint.start()
    port = free_port()
    log_path = Path(args.log)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"==> dummy model endpoint on {endpoint.base_url} (always HTTP 500)")
    print(f"==> starting {args.python} {args.repo / 'serve.py'} on port {port}")
    proc, out, err = start_serve(
        args.python, args.repo, port, endpoint.base_url, echo=args.echo
    )
    try:
        line = wait_for_line(out, "listening on", LISTEN_WAIT)
        checks.append((
            "listen", bool(line),
            f"serve.py printed {line!r} within {LISTEN_WAIT} s"
            if line else
            f"no 'listening on' line within {LISTEN_WAIT} s (kit allows 120 s)",
        ))
        if not line:
            return report(checks)  # nothing more can be tested

        answered, events = {}, []
        async with connect(f"ws://127.0.0.1:{port}",
                           max_size=16 << 20) as ws:
            started = time.monotonic()
            end_kind = await run_task(ws, args.agent_timeout, answered, events)
            elapsed = time.monotonic() - started
        checks.append((
            "task frame accepted",
            bool(events) or bool(answered),
            f"server sent {len(events)} log/usage frame(s) after the task message"
            if events or answered else "server sent nothing after the task",
        ))
        execs = answered.get("exec", 0)
        checks.append((
            "protocol", execs >= 1,
            f"answered {execs} exec, {answered.get('read_file', 0)} read_file,"
            f" {answered.get('write_file', 0)} write_file,"
            f" {answered.get('http', 0)} http request(s)",
        ))
        for kind, text in events:
            if kind == "log":
                print(f"      log: {text}")
        hits = endpoint.hits
        checks.append((
            "model attempt", len(hits) >= 1,
            f"dummy endpoint received {len(hits)} request(s) to"
            f" {sorted({p for _, p in hits}) or 'nothing'}",
        ))
        if RecordingHandler.bodies:
            try:
                first = json.loads(RecordingHandler.bodies[0])
                keys = ", ".join(
                    f"{key}={first[key]!r}" for key in
                    ("model", "reasoning_effort", "max_completion_tokens")
                    if key in first
                )
                print(f"      first model request: {keys or first}")
            except ValueError:
                pass
        checks.append((
            "clean end", end_kind in ("done", "error"),
            f"received {end_kind!r} after {elapsed:.1f} s (done expected; error"
            " still proves the failure was reported, not a hang)"
            if end_kind != "timeout" else
            "no done/error frame before the deadline",
        ))

        # Liveness: one more connection with a malformed first frame.
        try:
            ok_probe = await probe_bad_first_frame(port)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            ok_probe = False
            print(f"      probe failed: {type(exc).__name__}: {exc}")
        checks.append((
            "still serving", ok_probe,
            "malformed first frame answered with a protocol error"
            if ok_probe else
            "server did not answer a malformed first frame with an error",
        ))
        alive = proc.poll() is None
        checks.append((
            "no crash", alive,
            "serve process still alive at teardown"
            if alive else f"serve exited with {proc.returncode}",
        ))
        return report(checks)
    finally:
        stop_serve(proc)
        log_path.write_text(
            "\n".join(out + err) + "\n", encoding="utf-8"
        )
        print(f"==> serve output saved to {log_path}")
        endpoint.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--python", default=sys.executable,
        help="python that runs serve.py (default: this interpreter)",
    )
    parser.add_argument(
        "--repo", default=Path(__file__).resolve().parent.parent, type=Path,
        help="entry repository root (default: the parent of scripts/)",
    )
    parser.add_argument(
        "--agent-timeout", type=int, default=DEFAULT_AGENT_TIMEOUT,
        help=f"agent_timeout_sec in the task frame (default {DEFAULT_AGENT_TIMEOUT})",
    )
    parser.add_argument(
        "--log",
        default=os.path.join(
            tempfile.gettempdir(), "spark-serve-smoke", "serve.log"
        ),
        help="where to save the serve output (default: <system temp>"
        "/spark-serve-smoke/serve.log)",
    )
    parser.add_argument(
        "--echo", action=argparse.BooleanOptionalAction, default=True,
        help="echo serve output live (default on; --no-echo to quiet it)",
    )
    args = parser.parse_args()
    print(f"==> smoke: repo {args.repo}, agent_timeout_sec"
          f" {args.agent_timeout}, deadline {OVERALL_WAIT} s")
    try:
        ok = asyncio.run(asyncio.wait_for(amain(args), OVERALL_WAIT))
    except (TimeoutError, asyncio.TimeoutError):
        print("\nRESULT: FAIL (the smoke exceeded its overall deadline)")
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
