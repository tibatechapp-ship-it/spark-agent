"""Tests for spark.context: clipping, cache marks, and shortening."""

import sys

import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spark.context import (  # pylint: disable=wrong-import-position
    CUT_KEEP,
    RESULT_CHARS,
    Context,
    clip,
)


def test_clip_short_text_untouched():
    assert clip("hello") == "hello"
    assert clip("x" * RESULT_CHARS) == "x" * RESULT_CHARS


def test_clip_long_text_loses_middle():
    clipped = clip("a" * (RESULT_CHARS + 5000))
    assert len(clipped) < RESULT_CHARS + 200
    assert "characters cut" in clipped
    assert clipped.startswith("a" * (RESULT_CHARS // 2))
    assert clipped.endswith("a" * (RESULT_CHARS // 2))


def test_marked_non_claude_returns_messages():
    ctx = Context("sys", "hello")
    assert ctx.marked(claude=False) is ctx.messages


def test_marked_claude_marks_system_and_newest():
    ctx = Context("sys", "hello")
    ctx.add({"role": "assistant", "content": "working"})
    ctx.add_tool("c1", "result text")
    out = ctx.marked(claude=True)
    assert len(out) == 4
    assert out[0]["content"] == [{
        "type": "text",
        "text": "sys",
        "cache_control": {"type": "ephemeral"},
    }]
    assert out[-1]["content"] == [{
        "type": "text",
        "text": "result text",
        "cache_control": {"type": "ephemeral"},
    }]
    # the middle is untouched and the stored conversation stays raw
    assert out[1] == {"role": "user", "content": "hello"}
    assert ctx.messages[0] == {"role": "system", "content": "sys"}
    assert ctx.messages[-1] == {
        "role": "tool",
        "tool_call_id": "c1",
        "content": "result text",
    }


def test_marked_claude_contentless_assistant_message():
    ctx = Context("sys", "hello")
    ctx.add({"role": "assistant", "content": None})
    out = ctx.marked(claude=True)
    assert out[-1]["cache_control"] == {"type": "ephemeral"}
    assert "content" not in out[-1] or out[-1]["content"] is None


def test_marked_skips_empty_conversation():
    ctx = Context("sys", "hello")
    ctx.messages = []
    assert ctx.marked(claude=True) == []
    assert ctx.marked(claude=False) == []


def test_marked_single_message_marked_once():
    ctx = Context("sys", "hello")
    ctx.messages = [{"role": "system", "content": "only"}]
    out = ctx.marked(claude=True)
    assert len(out) == 1
    assert out[0]["content"][0]["text"] == "only"
    assert out[0]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_last_is_guards_nudges():
    ctx = Context("sys", "hello")
    assert ctx.last_is({"role": "user", "content": "hello"}) is True
    assert ctx.last_is({"role": "user", "content": "other"}) is False
    ctx.add({"role": "assistant", "content": "answer"})
    assert ctx.last_is({"role": "user", "content": "hello"}) is False


def test_shorten_cuts_progressively_and_never_assistant():
    ctx = Context("sys", "hello")
    ctx.add({"role": "assistant", "content": "a" * 5000})
    for i in range(6):
        ctx.add_tool(f"c{i}", "r" * (4 * CUT_KEEP))
    rounds = 0
    while ctx.shorten():
        rounds += 1
        assert rounds < 10  # must terminate
    tools = [m for m in ctx.messages if m["role"] == "tool"]
    assert all(len(m["content"]) <= 2 * CUT_KEEP for m in tools)
    assert all("cut to save context" in m["content"] for m in tools)
    # assistant turns are never touched (Claude thinking blocks stay intact)
    assert ctx.messages[2]["content"] == "a" * 5000


def test_shorten_nothing_to_cut():
    ctx = Context("sys", "hello")
    ctx.add_tool("c1", "short result")
    assert ctx.shorten() is False


@pytest.mark.asyncio
async def test_compact_propagates_cancelled():
    import taskbridge

    class _CancelClient:
        async def chat(self, *args, **kwargs):
            raise taskbridge.Cancelled("cancelled mid-compact")

    ctx = Context("sys", "user task")
    for i in range(12):
        ctx.add({"role": "assistant", "content": f"step {i}"})
        ctx.add_tool(f"id{i}", "short")
    with pytest.raises(taskbridge.Cancelled):
        await ctx.compact(client=_CancelClient(), force=True, threshold=1)


def test_runner_reads_compact_at_tokens_env(monkeypatch):
    import importlib
    from spark import context as ctx_mod, runner

    monkeypatch.setenv("SPARK_COMPACT_AT_TOKENS", "175000")
    monkeypatch.delenv("SPARK_COMPACT_TOKENS", raising=False)
    importlib.reload(ctx_mod)
    importlib.reload(runner)
    assert ctx_mod.COMPACT_AT_TOKENS == 175000
    assert runner.COMPACT_TOKENS == 175000
