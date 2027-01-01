"""Shared test infrastructure: fake container, fake model, mock evaluator.

- :class:`FakeSession` stands in for ``taskbridge.Session`` backed by a
  real temp directory: ``exec`` runs bash there under an explicit
  per-call timeout, and ``read_file`` / ``write_file`` do real file IO
  with the protocol's error semantics (``TaskError`` for missing or
  oversized files, ``Cancelled`` once cancelled).
- :class:`FakeModel` replaces ``spark.llm.ModelClient` with a scripted
  list of :class:`spark.llm.Reply` objects and records every
  conversation it is shown; :func:`make_fake_client` adapts it for
  monkeypatching ``spark.llm.make_client``.
- :class:`MockEvaluator` plays the competition evaluator over a real
  WebSocket: it connects to a live ``taskbridge.serve_forever``
  instance, sends the task message, answers the harness's
  exec/read_file/write_file/http requests against a fake container, and
  collects log/usage/done/error frames until the harness finishes.
- :func:`start_server` / :func:`stop_server` run a harness server on a
  free localhost port for one test, always cleaning the task up.

Every subprocess, connection, and await in here is bounded by an
explicit timeout so a hung harness fails a test instead of stalling it.
"""

import asyncio
import base64
import contextlib
import itertools
import json
import os
import shutil
import signal
import socket
import sys
import tempfile
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import taskbridge  # noqa: E402  (needs the sys.path bootstrap above)
import websockets  # noqa: E402
from spark import llm  # noqa: E402

# Protocol limits the fakes honor.
READ_CAP = 10_000_000  # one read_file returns at most 10 MB
MAX_OUTPUT = 100_000  # exec output past this is head/tail clipped
# A single fake exec never runs longer than this, whatever the request.
EXEC_TIMEOUT_CAP = 30.0


class FakeSession:
    """Full stand-in for ``taskbridge.Session`` backed by a temp directory.

  Mirrors the protocol's semantics: ``exec`` runs ``bash -c`` in
  ``workdir`` with a per-call timeout (killed process group on expiry,
  exit code 124), ``read_file`` returns raw bytes for regular files
  under 10 MB, ``write_file`` creates parent directories, and every
  failure raises ``taskbridge.TaskError`` rather than an OS error. A
  set ``cancelled`` event makes later calls raise ``Cancelled``.

  Attributes:
    instruction: The task instruction text.
    workdir: The container directory commands run in.
    mcp_servers: Always empty (no MCP in tests).
    limits: Limits mapping, like the task message's.
    final_message: Last summary recorded, as the real session tracks.
    cancelled: ``asyncio.Event`` set once the task is cancelled.
    logs: Every text passed to :meth:`log`.
    usages: Every usage record passed to :meth:`usage`, as dicts.
  """

    def __init__(self, workdir=None, instruction="", agent_timeout_sec=None,
                 mcp_servers=None, limits=None):
        self._owns_dir = workdir is None
        self.workdir = str(workdir) if workdir is not None else tempfile.mkdtemp(
            prefix="fake-container-")
        self.instruction = instruction
        self.mcp_servers = list(mcp_servers or [])
        self.limits = dict(limits or {})
        self.final_message = ""
        self.cancelled = asyncio.Event()
        self.logs = []
        self.usages = []
        self._deadline = (
            time.monotonic() + agent_timeout_sec
            if isinstance(agent_timeout_sec, (int, float))
            and agent_timeout_sec > 0
            else None
        )

    def close(self):
        """Removes the backing directory when this session created it."""
        if self._owns_dir:
            with contextlib.suppress(OSError):
                shutil.rmtree(self.workdir, ignore_errors=True)

    def time_left(self):
        """Returns seconds before the deadline, or ``None`` when untimed."""
        return None if self._deadline is None else self._deadline - time.monotonic()

    def _resolve(self, path):
        """Resolves `path` against the workdir like the protocol does."""
        return path if os.path.isabs(path) else os.path.join(self.workdir, path)

    @staticmethod
    def _clip(data):
        """Clips exec output to MAX_OUTPUT bytes, keeping head and tail."""
        if len(data) <= MAX_OUTPUT:
            return data.decode("utf-8", "replace"), False
        half = MAX_OUTPUT // 2
        text = (
            data[:half].decode("utf-8", "replace")
            + "\n[... output truncated ...]\n"
            + data[-half:].decode("utf-8", "replace")
        )
        return text, True

    async def exec(self, command, timeout_sec=120):
        """Runs ``bash -c command`` in the workdir with a hard timeout.

    Args:
      command: Shell command string.
      timeout_sec: Requested timeout, capped at ``EXEC_TIMEOUT_CAP``.

    Returns:
      A result dict with ``exit_code``, ``output``, ``truncated``, and
      ``timed_out``, like the protocol's exec result.

    Raises:
      taskbridge.Cancelled: If the session was cancelled.
    """
        if self.cancelled.is_set():
            raise taskbridge.Cancelled()
        timeout = min(float(timeout_sec or 120), EXEC_TIMEOUT_CAP)
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c", command,
            cwd=self.workdir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 2)
            return {
                "exit_code": 124,
                "output": f"the command timed out after {timeout:.0f}s",
                "truncated": False,
                "timed_out": True,
            }
        text, truncated = self._clip(out)
        return {
            "exit_code": proc.returncode,
            "output": text,
            "truncated": truncated,
            "timed_out": False,
        }

    async def read_file(self, path):
        """Reads a regular file under the 10 MB protocol cap.

    Args:
      path: File path, absolute or relative to the workdir.

    Returns:
      The file's raw bytes.

    Raises:
      taskbridge.Cancelled: If the session was cancelled.
      taskbridge.TaskError: If the file is missing, not a regular file,
        unreadable, or over the 10 MB cap.
    """
        if self.cancelled.is_set():
            raise taskbridge.Cancelled()
        full = self._resolve(path)
        if not os.path.isfile(full):
            raise taskbridge.TaskError(f"no such file: {path}")
        try:
            with open(full, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            raise taskbridge.TaskError(f"could not read {path}: {exc}") from exc
        if len(data) > READ_CAP:
            raise taskbridge.TaskError(
                f"{path} is {len(data)} bytes, over the 10 MB a read returns;"
                " read it in parts"
            )
        return data

    async def write_file(self, path, data, append=False):
        """Writes bytes to `path`, creating parent directories.

    Args:
      path: Destination path, absolute or relative to the workdir.
      data: Bytes or str content.
      append: Whether to append instead of overwriting.

    Returns:
      The resulting file size in bytes.

    Raises:
      taskbridge.Cancelled: If the session was cancelled.
      taskbridge.TaskError: If the write fails.
    """
        if self.cancelled.is_set():
            raise taskbridge.Cancelled()
        full = self._resolve(path)
        payload = data.encode() if isinstance(data, str) else bytes(data)
        try:
            os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
            with open(full, "ab" if append else "wb") as handle:
                handle.write(payload)
            return os.path.getsize(full)
        except OSError as exc:
            raise taskbridge.TaskError(f"could not write {path}: {exc}") from exc

    async def http(self, url, method="POST", headers=None, body=b"",
                   timeout_sec=120):
        """Always fails: the fake session serves no MCP servers.

    Raises:
      taskbridge.TaskError: Always, like a real session with no servers.
    """
        raise taskbridge.TaskError(
            f"http: {url} is not one of the task's MCP servers, nor a path"
            " under one"
        )

    async def log(self, text):
        """Records a log line instead of sending it to an evaluator."""
        self.logs.append(text)

    async def usage(self, model, input_tokens=0, output_tokens=0,
                    cache_read_tokens=0):
        """Records one token-usage report."""
        self.usages.append({
            "model": model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read_tokens,
        })


_REPLY_ID = itertools.count()


def reply(text="", calls=None, usage=(120, 30, 0), finish_reason="stop"):
    """Builds a :class:`spark.llm.Reply` the way ModelClient would.

  Args:
    text: The assistant message text ("" for a pure tool-call turn).
    calls: Optional list of ``(tool_name, args_dict)`` pairs to run.
    usage: ``(input_tokens, output_tokens, cache_read_tokens)`` or None;
      a non-None tuple makes the fake report usage.
    finish_reason: "stop" or "length".

  Returns:
    A Reply whose ``turn`` is a raw OpenAI assistant message dict.
  """
    tool_calls = []
    for name, args in calls or []:
        tool_calls.append({
            "id": f"call_{next(_REPLY_ID)}",
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(args or {}, allow_nan=False),
            },
        })
    turn = {"role": "assistant"}
    if text:
        turn["content"] = text
    if tool_calls:
        turn["tool_calls"] = tool_calls
    return llm.Reply(text, tool_calls, finish_reason, usage, turn)


class FakeModel:
    """Scripted stand-in for ``spark.llm.ModelClient``.

  Returns the scripted replies in order and records every message list
  it is shown (as shallow snapshots). Once the script runs out it
  returns a marker text reply instead of raising, so an unexpectedly
  long pipeline still finishes with ``done`` while ``exhausted`` counts
  the overrun for assertions.

  Attributes:
    on_usage: Optional async ``(model, input, output, cached)`` callback,
      wired by the pipeline to ``session.usage``.
    calls: Number of ``chat`` calls made.
    exhausted: How many calls went past the end of the script.
    messages_seen: Snapshot of the messages passed to each call.
  """

    def __init__(self, script, model="fake-model"):
        self.script = list(script)
        self.model = model
        self.on_usage = None
        self.calls = 0
        self.exhausted = 0
        self.messages_seen = []

    async def chat(self, messages, tools=None, *, tool_choice="auto",
                   max_tokens=None):
        """Returns the next scripted reply.

    Args:
      messages: Conversation messages (recorded, not interpreted).
      tools: Ignored.
      tool_choice: Ignored (the script decides what the model does).
      max_tokens: Ignored.

    Returns:
      The next :class:`spark.llm.Reply` from the script, or a marker
      text reply once the script is exhausted.
    """
        self.messages_seen.append([dict(m) for m in messages])
        if self.calls < len(self.script):
            answer = self.script[self.calls]
        else:
            self.exhausted += 1
            answer = reply(text="(fake model script exhausted)")
        self.calls += 1
        if answer.usage and self.on_usage:
            await asyncio.wait_for(
                self.on_usage(self.model, *answer.usage), timeout=5)
        return answer


def make_fake_client(script, sink=None):
    """Builds a ``spark.llm.make_client`` replacement for monkeypatching.

  Args:
    script: Reply list the fake model returns, in order.
    sink: Optional list that receives the FakeModel instance created.

  Returns:
    A zero-argument callable handing out one :class:`FakeModel`.
  """

    def factory():
        model = FakeModel(script)
        if sink is not None:
            sink.append(model)
        return model

    return factory


def task_message(instruction, workdir, agent_timeout_sec=None,
                 mcp_servers=()):
    """Builds a protocol task message for the mock evaluator to send.

  Args:
    instruction: The task instruction text.
    workdir: The task's working directory (a temp dir in tests).
    agent_timeout_sec: Time budget, or ``None`` for an untimed task.
    mcp_servers: Optional MCP server descriptors (none in tests).

  Returns:
    A task message dictionary per the serve protocol.
  """
    return {
        "type": "task",
        "protocol": 1,
        "session": "test-session",
        "instruction": instruction,
        "workdir": str(workdir),
        "limits": {
            "agent_timeout_sec": agent_timeout_sec,
            "exec_timeout_sec": 600,
            "max_output_bytes": MAX_OUTPUT,
            "max_write_bytes": 10_000_000,
        },
        "mcp_servers": list(mcp_servers),
    }


def _free_port():
    """Returns a free localhost TCP port."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def start_server(handler):
    """Starts ``taskbridge.serve_forever(handler)`` on a free port.

  Args:
    handler: Async ``handler(session)`` (e.g. ``spark.agent.solve``).

  Returns:
    ``(task, port)`` where task is the serve_forever asyncio task.

  Raises:
    Exception: Whatever the server task raised if it died at startup.
    TimeoutError: If the server does not accept connections within 5 s.
  """
    port = _free_port()
    task = asyncio.create_task(taskbridge.serve_forever(handler, port))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if task.done():
            task.result()  # surface a startup crash (e.g. the port was taken)
        try:
            # A completed WebSocket handshake proves the listener is up; the
            # harness's session handler exits cleanly on the early close.
            async with websockets.connect(
                f"ws://127.0.0.1:{port}", open_timeout=1, ping_interval=None
            ):
                pass
            return task, port
        except (OSError, websockets.WebSocketException):
            await asyncio.sleep(0.02)
    task.cancel()
    raise TimeoutError(f"serve_forever did not listen on port {port}")


async def stop_server(task):
    """Cancels a serve_forever task and waits for it to finish.

  Args:
    task: The task returned by :func:`start_server`.
  """
    task.cancel()
    try:
        await asyncio.wait_for(task, timeout=5)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        pass
    # Any other exception (the server crashed mid-test) propagates.


class MockEvaluator:
    """The competition evaluator's side of the protocol, for E2E tests.

  Connects to a live serve instance, sends one task message, answers
  the harness's requests against a :class:`FakeSession` standing in for
  the task container, and collects log/usage/done/error frames until
  the harness finishes or the overall timeout expires. With
  ``cancel_after`` set, sends a cancel frame once that many requests
  have been answered and fails later requests like the real evaluator
  does when the time budget expires.

  Attributes:
    requests: Every request frame the harness sent.
    logs: Every log text the harness sent.
    usages: Every usage frame the harness sent.
    done: The done frame, or ``None`` if the task never finished.
    error: The error frame, or ``None``.
    cancel_sent: Whether the cancel frame was sent.
    started_at / finished_at / cancel_sent_at: monotonic timestamps.
  """

    def __init__(self, port, workdir, cancel_after=None):
        self.port = port
        self.container = FakeSession(workdir=workdir)
        self.cancel_after = cancel_after
        self.requests = []
        self.logs = []
        self.usages = []
        self.other = []
        self.done = None
        self.error = None
        self.cancel_sent = False
        self.cancel_sent_at = None
        self.started_at = None
        self.finished_at = None

    async def run(self, task, timeout=25.0):
        """Runs one full evaluator exchange with the harness.

    Args:
      task: The task message dictionary to send first.
      timeout: Overall wall-clock budget for the whole exchange.

    Returns:
      self, for inline assertions.

    Raises:
      TimeoutError: If the harness does not finish within `timeout`.
    """
        self.started_at = time.monotonic()
        deadline = self.started_at + timeout
        ws = await self._connect(deadline)
        try:
            await asyncio.wait_for(ws.send(json.dumps(task)), timeout=5)
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("the harness did not finish before the deadline")
                frame = await asyncio.wait_for(ws.recv(), timeout=left)
                message = json.loads(frame)
                kind = message.get("type")
                if kind in ("exec", "read_file", "write_file", "http"):
                    self.requests.append(message)
                    result = await self._serve_request(message)
                    await asyncio.wait_for(ws.send(json.dumps(result)), timeout=5)
                    if (self.cancel_after is not None and not self.cancel_sent
                        and len(self.requests) >= self.cancel_after):
                        self.cancel_sent = True
                        self.cancel_sent_at = time.monotonic()
                        await asyncio.wait_for(
                            ws.send(json.dumps({"type": "cancel", "reason": "timeout"})),
                            timeout=5,
                        )
                elif kind == "log":
                    self.logs.append(message.get("text", ""))
                elif kind == "usage":
                    self.usages.append(message)
                elif kind == "done":
                    self.done = message
                    self.finished_at = time.monotonic()
                    break
                elif kind == "error":
                    self.error = message
                    self.finished_at = time.monotonic()
                    break
                else:
                    self.other.append(message)
        finally:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(), timeout=2)
        return self

    async def _connect(self, deadline):
        """Connects to the harness, retrying while it is still starting.

    Args:
      deadline: Monotonic time after which connecting gives up.

    Returns:
      An open client WebSocket connection.

    Raises:
      TimeoutError: If no connection succeeds before `deadline`.
    """
        url = f"ws://127.0.0.1:{self.port}"
        last = None
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"could not connect to {url}: {last!r}")
            try:
                return await websockets.connect(
                    url,
                    open_timeout=max(0.2, min(5.0, left)),
                    max_size=16 << 20,
                    ping_interval=None,
                )
            except (OSError, websockets.WebSocketException) as exc:
                last = exc
                await asyncio.sleep(0.05)

    async def _serve_request(self, message):
        """Answers one harness request against the fake task container.

    Args:
      message: The request frame from the harness.

    Returns:
      The result frame to send back.
    """
        kind, rid = message["type"], message["id"]
        result = {"type": "result", "id": rid}
        try:
            if self.cancel_sent:
                result.update(ok=False, error="cancelled: the time is up")
            elif kind == "exec":
                run = await self.container.exec(
                    message["command"], message.get("timeout_sec") or 120)
                result.update(
                    ok=True,
                    exit_code=run["exit_code"],
                    output=run["output"],
                    truncated=run["truncated"],
                    timed_out=run["timed_out"],
                )
            elif kind == "read_file":
                data = await self.container.read_file(message["path"])
                result.update(
                    ok=True,
                    content_b64=base64.b64encode(data).decode(),
                    size=len(data),
                    truncated=False,
                )
            elif kind == "write_file":
                payload = base64.b64decode(message.get("content_b64") or "")
                size = await self.container.write_file(
                    message["path"], payload, bool(message.get("append")))
                result.update(ok=True, size=size)
            else:  # http
                result.update(ok=False,
                              error="no MCP servers are configured in this test")
        except taskbridge.TaskError as exc:
            result.update(ok=False, error=str(exc))
        except taskbridge.Cancelled:
            result.update(ok=False, error="cancelled")
        return result


import pytest  # noqa: E402


@pytest.fixture
def strict_gates(monkeypatch):
    """Runs a test with the opt-in blocking gates and diagnostic footer."""
    monkeypatch.setenv("SPARK_STRICT_GATES", "1")
