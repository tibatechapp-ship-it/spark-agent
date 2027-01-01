"""Regression tests for PR #22: loop detector, W3 stream resume, lean MCP."""

import asyncio
from types import SimpleNamespace

from spark import context, llm, mcp, runner


class _Delta:
    def __init__(self, content):
        self.content = content
        self.tool_calls = None
        self.reasoning_content = None


class _Choice:
    def __init__(self, content, finish_reason=None):
        self.delta = _Delta(content)
        self.finish_reason = finish_reason


class _Chunk:
    def __init__(self, content, finish_reason=None):
        self.choices = [_Choice(content, finish_reason)] if content is not None else []
        self.usage = None


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)


def _fake_client(monkeypatch, outcomes, *, stream_resume):
    calls = []

    async def create(**kwargs):
        calls.append(kwargs)
        return outcomes.pop(0)

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    client = llm.ModelClient(
        model="gemini-helium",
        effort="low",
        stream=True,
        stream_resume=stream_resume,
    )
    client._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )

    async def no_sleep(_secs):
        return None

    monkeypatch.setattr(llm.asyncio, "sleep", no_sleep)
    return client, calls


def test_stream_cut_error_partial_text_default():
    err = llm.StreamCutError("legacy message")
    assert str(err) == "legacy message"
    assert err.partial_text == ""
    err2 = llm.StreamCutError("cut", partial_text="abc")
    assert err2.partial_text == "abc"


def test_stream_resume_off_preserves_retry_from_scratch(monkeypatch):
    cut = _FakeStream([_Chunk("partial")])
    good = _FakeStream([_Chunk("fresh final", finish_reason="stop")])
    client, calls = _fake_client(
        monkeypatch, [cut, good], stream_resume=False
    )
    reply = asyncio.run(client.chat([{"role": "user", "content": "hi"}]))
    assert reply.text == "fresh final"
    assert len(calls) == 2
    assert len(calls[1]["messages"]) == 1


def test_stream_resume_on_keeps_partial_and_continues(monkeypatch):
    cut = _FakeStream([_Chunk("Part 1: ")])
    good = _FakeStream([_Chunk("Part 2 done.", finish_reason="stop")])
    client, calls = _fake_client(
        monkeypatch, [cut, good], stream_resume=True
    )
    notes = []
    client.on_error = notes.append
    reply = asyncio.run(client.chat([{"role": "user", "content": "write"}]))
    assert reply.text == "Part 1: Part 2 done."
    assert reply.turn["content"] == "Part 1: Part 2 done."
    assert len(calls) == 2
    assert calls[1]["messages"][-2] == {
        "role": "assistant",
        "content": "Part 1: ",
    }
    assert "Continue strictly" in calls[1]["messages"][-1]["content"]
    assert notes and "resuming (1/2)" in notes[0]


def test_stream_resume_caps_at_max_stream_resumes(monkeypatch):
    cut1 = _FakeStream([_Chunk("A")])
    cut2 = _FakeStream([_Chunk("B")])
    cut3 = _FakeStream([_Chunk("C")])
    good = _FakeStream([_Chunk("D", finish_reason="stop")])
    client, calls = _fake_client(
        monkeypatch, [cut1, cut2, cut3, good], stream_resume=True
    )
    reply = asyncio.run(client.chat([{"role": "user", "content": "write"}]))
    # First 2 cuts resume (prefix "AB"); 3rd cut hits normal retry and keeps "AB".
    assert len(calls) == 4
    assert reply.text == "ABD"


def test_is_tool_failure_classification():
    assert runner._is_tool_failure("error: boom") is True
    assert runner._is_tool_failure("exit code 1\nTraceback...") is True
    assert runner._is_tool_failure("exit code 0\nerror: benign log") is False
    assert runner._is_tool_failure("exit code 01\nfail") is True
    assert runner._is_tool_failure("check_aabb_clash error: bad json") is True
    assert runner._is_tool_failure("sim_error_metrics error: empty") is True
    assert runner._is_tool_failure("wrote 12 bytes to out.txt") is False


def test_loop_detector_nudges_after_limit_and_resets(monkeypatch):
    monkeypatch.setattr(runner, "LOOP_LIMIT", 3)
    seq = [
        ("bash", '{"command": "false"}', "exit code 1\nfailed"),
        ("bash", '{"command": "false"}', "exit code 1\nfailed"),
        ("bash", '{"command": "false"}', "exit code 1\nfailed"),
        ("bash", '{"command": "true"}', "exit code 0\nok"),
        ("bash", '{"command": "false"}', "exit code 1\nfailed"),
    ]
    step = {"i": 0}

    class _Client:
        async def chat(self, _msgs, _tools, tool_choice="auto", max_tokens=None):
            idx = step["i"]
            step["i"] += 1
            if idx >= len(seq):
                return llm.Reply(
                    "Done.", [], "stop", None, {"role": "assistant", "content": "Done."}
                )
            name, args, _ = seq[idx]
            tc = {
                "id": f"c{idx}",
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
            return llm.Reply(
                "",
                [tc],
                "tool_calls",
                None,
                {"role": "assistant", "content": "", "tool_calls": [tc]},
            )

    async def fake_run_tool(_session, fn, *_args, **_kwargs):
        for name, args, result in seq:
            if fn["name"] == name and fn["arguments"] == args:
                return result
        return "ok"

    logs = []

    class _Session:
        def time_left(self):
            return 600.0

        async def log(self, text):
            logs.append(text)

    monkeypatch.setattr(runner, "run_tool", fake_run_tool)
    ctx = context.Context("sys", "task")
    out = asyncio.run(runner.run_role(_Session(), _Client(), ctx, [], 30.0))
    assert out == "Done."
    nudges = [
        m["content"]
        for m in ctx.messages
        if m.get("role") == "user" and "repeated the exact same failing call" in str(m.get("content"))
    ]
    assert len(nudges) == 1
    assert any("loop: pivot nudge for bash" in line for line in logs)


def test_loop_detector_suppressed_during_wrap_up(monkeypatch):
    monkeypatch.setattr(runner, "LOOP_LIMIT", 2)
    tool_runs = []

    class _Client:
        async def chat(self, _msgs, _tools, tool_choice="auto", max_tokens=None):
            if tool_choice == "none":
                return llm.Reply(
                    "Wrapped", [], "stop", None,
                    {"role": "assistant", "content": "Wrapped"},
                )
            tc = {
                "id": "c1",
                "type": "function",
                "function": {"name": "read_file", "arguments": '{"path": "x"}'},
            }
            return llm.Reply(
                "",
                [tc],
                "tool_calls",
                None,
                {"role": "assistant", "content": "", "tool_calls": [tc]},
            )

    async def fake_run_tool(*_args, **_kwargs):
        tool_runs.append(1)
        return "error: missing"

    class _Session:
        calls = 0

        def time_left(self):
            self.calls += 1
            return 10.0 if self.calls >= 3 else 600.0

        async def log(self, _text):
            return None

    monkeypatch.setattr(runner, "run_tool", fake_run_tool)
    ctx = context.Context("sys", "task")
    out = asyncio.run(runner.run_role(_Session(), _Client(), ctx, [], 30.0))
    assert out == "Wrapped"
    assert len(tool_runs) == 1
    nudges = [
        m for m in ctx.messages
        if m.get("role") == "user"
        and "repeated the exact same failing call" in str(m.get("content"))
    ]
    assert not nudges


def test_mcp_direct_limit_env_override(monkeypatch):
    monkeypatch.delenv("SPARK_MCP_DIRECT_LIMIT", raising=False)
    assert mcp._resolve_direct_limit() == 30
    monkeypatch.setenv("SPARK_MCP_DIRECT_LIMIT", "12")
    assert mcp._resolve_direct_limit() == 12
    monkeypatch.setenv("SPARK_MCP_DIRECT_LIMIT", "not-a-number")
    assert mcp._resolve_direct_limit() == 30
    monkeypatch.setenv("SPARK_MCP_DIRECT_LIMIT", "-5")
    assert mcp._resolve_direct_limit() == 30

    monkeypatch.setattr(mcp, "DIRECT_LIMIT", 2)
    tools = [
        ("srv", {"name": f"beam_tool_{i}", "description": "beam load"})
        for i in range(5)
    ]
    picked = mcp.select(tools, "beam load")
    assert len(picked) == 2
