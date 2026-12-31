"""Tests for spark.llm: request shape, retries, guards, and usage reports.

The model transport is exercised against a stubbed ``create`` call, so the
tests cover exactly what goes over the wire (``tools``/``tool_choice``
omission, effort, token cap), which faults are retried, and which raise
:class:`spark.llm.ContextFullError` for the caller to shorten.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import httpx  # pylint: disable=wrong-import-position
except ImportError:  # openai>=3 depends on httpx2 instead
    import httpx2 as httpx  # pylint: disable=wrong-import-position
import openai  # pylint: disable=wrong-import-position
import pytest  # pylint: disable=wrong-import-position

from spark import llm  # pylint: disable=wrong-import-position

MESSAGES = [{"role": "user", "content": "hello"}]
TOOLS = [{
    "type": "function",
    "function": {
        "name": "bash",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}]
TOOL_CALLS = [{
    "id": "c1",
    "type": "function",
    "function": {"name": "bash", "arguments": "{}"},
}]


class FakeCreate:
    """Stands in for ``chat.completions.create`` with scripted outcomes."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if not self.outcomes:
            raise AssertionError("unexpected model call")
        item = self.outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_response(text="hi", tool_calls=None, finish_reason="stop",
                  usage=None, empty=False):
    """Builds a ChatCompletion the way the gateway would return one."""
    message = {"role": "assistant", "content": text}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    kwargs = {
        "id": "r",
        "choices": [] if empty else [{
            "index": 0,
            "message": message,
            "finish_reason": finish_reason,
        }],
        "created": 0,
        "model": "test-model",
        "object": "chat.completion",
    }
    if usage is not None:
        kwargs["usage"] = usage
    return openai.types.chat.ChatCompletion.construct(**kwargs)


def api_error(status, message):
    """Builds a real openai exception carrying `status`."""
    request = httpx.Request("POST", "http://test/v1/chat/completions")
    response = httpx.Response(status, request=request, text=message)
    if status == 400:
        cls = openai.BadRequestError
    elif status == 429:
        cls = openai.RateLimitError
    else:
        cls = openai.InternalServerError
    return cls(message, response=response, body=None)


def make_client(monkeypatch, outcomes):
    """Returns a ModelClient whose transport is the scripted `outcomes`."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = llm.ModelClient(model="test-model", effort="low")
    fake = FakeCreate(outcomes)
    monkeypatch.setattr(client._client.chat.completions, "create", fake)
    return client, fake


@pytest.mark.asyncio
async def test_chat_omits_tools_when_none(monkeypatch):
    client, fake = make_client(monkeypatch, [make_response("ok")])
    reply = await client.chat(MESSAGES, None)
    assert reply.text == "ok"
    sent = fake.calls[0]
    # tools=None (or []) must omit both parameters: several gateways reject
    # a "tools": null body, especially alongside tool_choice.
    assert "tools" not in sent
    assert "tool_choice" not in sent
    assert sent["model"] == "test-model"
    assert sent["reasoning_effort"] == "low"
    assert sent["max_completion_tokens"] == llm.MAX_OUTPUT_TOKENS


@pytest.mark.asyncio
async def test_chat_omits_tools_for_empty_list(monkeypatch):
    client, fake = make_client(monkeypatch, [make_response("ok")])
    await client.chat(MESSAGES, [])
    assert "tools" not in fake.calls[0]
    assert "tool_choice" not in fake.calls[0]


@pytest.mark.asyncio
async def test_chat_sends_tools_and_choice(monkeypatch):
    client, fake = make_client(
        monkeypatch, [make_response("ok"), make_response("ok")]
    )
    await client.chat(MESSAGES, TOOLS, tool_choice="none")
    assert fake.calls[0]["tools"] == TOOLS
    assert fake.calls[0]["tool_choice"] == "none"
    # tool_choice=None with tools sends the tools without a choice.
    await client.chat(MESSAGES, TOOLS, tool_choice=None)
    assert fake.calls[1]["tools"] == TOOLS
    assert "tool_choice" not in fake.calls[1]


@pytest.mark.asyncio
async def test_chat_raises_context_full_on_400(monkeypatch):
    client, fake = make_client(
        monkeypatch, [api_error(400, "prompt is too long: 999999 tokens")]
    )
    with pytest.raises(llm.ContextFullError):
        await client.chat(MESSAGES, TOOLS)
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_chat_retries_transient_then_succeeds(monkeypatch):
    monkeypatch.setattr(llm, "RETRY_WAITS", (0, 0))
    notes = []
    client, fake = make_client(
        monkeypatch, [api_error(429, "slow down"), make_response("ok")]
    )
    client.on_error = notes.append  # sync callable is supported
    reply = await client.chat(MESSAGES, TOOLS)
    assert reply.text == "ok"
    assert len(fake.calls) == 2
    assert notes and "retrying" in notes[0]


@pytest.mark.asyncio
async def test_chat_does_not_retry_plain_400(monkeypatch):
    client, fake = make_client(
        monkeypatch, [api_error(400, "invalid parameter: foo")]
    )
    with pytest.raises(openai.APIError):
        await client.chat(MESSAGES, TOOLS)
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_chat_retries_server_error(monkeypatch):
    monkeypatch.setattr(llm, "RETRY_WAITS", (0,))
    client, fake = make_client(
        monkeypatch, [api_error(500, "boom"), make_response("ok")]
    )
    reply = await client.chat(MESSAGES, TOOLS)
    assert reply.text == "ok" and len(fake.calls) == 2


@pytest.mark.asyncio
async def test_chat_empty_choices_retried_then_raises(monkeypatch):
    monkeypatch.setattr(llm, "RETRY_WAITS", (0, 0))
    client, fake = make_client(
        monkeypatch, [make_response(empty=True)] * 3
    )
    with pytest.raises(llm.EmptyReplyError):
        await client.chat(MESSAGES, TOOLS)
    assert len(fake.calls) == 3


@pytest.mark.asyncio
async def test_chat_guards_none_finish_reason_and_reports_usage(monkeypatch):
    client, fake = make_client(monkeypatch, [
        make_response(
            "hi",
            finish_reason=None,
            usage={
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "prompt_tokens_details": {"cached_tokens": 3},
                "total_tokens": 15,
            },
        ),
        make_response("hi"),
    ])
    reported = []

    async def on_usage(model, input_tokens, output_tokens, cached):
        reported.append((model, input_tokens, output_tokens, cached))

    client.on_usage = on_usage
    reply = await client.chat(MESSAGES, TOOLS)
    assert reply.finish_reason is None
    assert reply.usage == (10, 5, 3)
    assert reported == [("test-model", 10, 5, 3)]
    # a reply without usage reports nothing and still parses
    reply = await client.chat(MESSAGES, TOOLS)
    assert reply.usage is None
    assert len(reported) == 1


@pytest.mark.asyncio
async def test_chat_returns_raw_turn_with_tool_calls(monkeypatch):
    client, _ = make_client(monkeypatch, [
        make_response(text=None, tool_calls=TOOL_CALLS,
                      finish_reason="tool_calls")
    ])
    reply = await client.chat(MESSAGES, TOOLS)
    assert reply.text == ""
    assert reply.tool_calls == TOOL_CALLS
    assert reply.turn == {"role": "assistant", "tool_calls": TOOL_CALLS}


@pytest.mark.asyncio
async def test_chat_caps_retry_sleep_at_deadline(monkeypatch):
    monkeypatch.setattr(llm, "RETRY_WAITS", (60,))
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("asyncio.sleep", fake_sleep)
    notes = []

    async def on_error(text):
        notes.append(text)

    client, fake = make_client(
        monkeypatch, [api_error(429, "slow down")] * 2
    )
    client.time_left = lambda: 3
    client.on_error = on_error
    with pytest.raises(openai.APIError):
        await client.chat(MESSAGES, TOOLS)
    # one retry, its sleep capped just before the 3 s deadline
    assert len(fake.calls) == 2
    assert sleeps == [2]
    assert notes and "retrying" in notes[0]


def test_make_client_returns_model_client(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    assert isinstance(llm.make_client(), llm.ModelClient)


import asyncio

# ---------------------------------------------------------------------------
# Streaming transport (ported from the v2 review, with tests of our own).
# ---------------------------------------------------------------------------


class _Chunk:
    """One streamed chunk: a delta, optional finish reason and usage."""

    def __init__(self, delta=None, finish_reason=None, usage=None):
        self.choices = [
            type("C", (), {"delta": delta, "finish_reason": finish_reason})()
        ] if (delta is not None or finish_reason) else []
        self.usage = usage


class _Stream:
    """Async-iterable stand-in for a streamed create() response."""

    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for chunk in self._chunks:
            await asyncio.sleep(0)
            yield chunk


class _Delta:
    """One streamed message delta."""

    def __init__(self, content=None, tool_calls=None):
        if content is not None:
            self.content = content
        if tool_calls is not None:
            self.tool_calls = tool_calls

    def model_dump(self, exclude_none=True):
        out = {}
        if hasattr(self, "content"):
            out["content"] = self.content
        if hasattr(self, "tool_calls"):
            out["tool_calls"] = self.tool_calls
        return out


class _Usage:
    def __init__(self, prompt, completion, cached=0):
        self.prompt_tokens = prompt
        self.completion_tokens = completion
        self.prompt_tokens_details = type("D", (), {"cached_tokens": cached})()


def _stream_client(monkeypatch, outcomes, **kwargs):
    """Builds a ModelClient whose create() returns the scripted outcomes."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = llm.ModelClient(model="fake-model", **kwargs)
    calls = []

    async def fake_create(**request):
        calls.append(request)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client._client.chat.completions.create = fake_create
    return client, calls


async def test_stream_accumulates_text_tools_and_usage(monkeypatch):
    chunks = [
        _Chunk(_Delta(content="Hello ")),
        _Chunk(_Delta(content="world")),
        _Chunk(_Delta(tool_calls=[
            {"index": 0, "id": "c1", "type": "function",
             "function": {"name": "bash", "arguments": "{\"comm"}},
        ])),
        _Chunk(_Delta(tool_calls=[
            {"index": 0,
             "function": {"arguments": "and\":\"ls\"}"}},
        ])),
        _Chunk(delta=_Delta(), finish_reason="tool_calls",
               usage=_Usage(120, 30, 5)),
    ]
    client, calls = _stream_client(monkeypatch, [_Stream(chunks)])
    seen = []
    client.on_usage = lambda *u: seen.append(u)
    reply = await client.chat([{"role": "user", "content": "hi"}])
    assert reply.text == "Hello world"
    assert reply.finish_reason == "tool_calls"
    assert reply.tool_calls[0]["function"]["name"] == "bash"
    assert reply.tool_calls[0]["function"]["arguments"] == '{"command":"ls"}'
    assert reply.tool_calls[0]["id"] == "c1"
    assert reply.usage == (120, 30, 5)
    assert seen == [("fake-model", 120, 30, 5)]
    assert calls[0]["stream"] is True
    assert calls[0]["stream_options"] == {"include_usage": True}
    # the assembled turn round-trips as a valid assistant message
    assert reply.turn["role"] == "assistant"
    assert reply.turn["tool_calls"][0]["function"]["arguments"] == (
        '{"command":"ls"}')


async def test_stream_cut_without_finish_reason_retries(monkeypatch):
    monkeypatch.setattr(llm, "RETRY_WAITS", (0,))
    good = _Stream([
        _Chunk(_Delta(content="complete answer")),
        _Chunk(delta=_Delta(), finish_reason="stop",
               usage=_Usage(10, 5)),
    ])
    cut = _Stream([_Chunk(_Delta(content="partial that never"))])
    client, _ = _stream_client(monkeypatch, [cut, good])
    notes = []
    client.on_error = lambda text: notes.append(text)
    reply = await client.chat([{"role": "user", "content": "hi"}])
    assert reply.text == "complete answer"
    assert any("retrying" in n for n in notes)


async def test_empty_stream_raises_and_retries(monkeypatch):
    monkeypatch.setattr(llm, "RETRY_WAITS", (0,))
    good = _Stream([
        _Chunk(_Delta(content="ok")),
        _Chunk(delta=_Delta(), finish_reason="stop"),
    ])
    client, _ = _stream_client(monkeypatch, [_Stream([]), good])
    reply = await client.chat([{"role": "user", "content": "hi"}])
    assert reply.text == "ok"


async def test_stream_options_remedy_on_400(monkeypatch):
    good = _Stream([
        _Chunk(_Delta(content="ok")),
        _Chunk(delta=_Delta(), finish_reason="stop"),
    ])
    client, calls = _stream_client(
        monkeypatch,
        [api_error(400, "stream_options is not supported"), good],
    )
    reply = await client.chat([{"role": "user", "content": "hi"}])
    assert reply.text == "ok"
    assert calls[0]["stream_options"] == {"include_usage": True}
    assert "stream_options" not in calls[1]
    assert calls[1]["stream"] is True  # still streaming, just without it


async def test_reasoning_effort_remedy_downgrades_then_drops(monkeypatch):
    good = _Stream([
        _Chunk(_Delta(content="ok")),
        _Chunk(delta=_Delta(), finish_reason="stop"),
    ])
    client, calls = _stream_client(monkeypatch, [
        api_error(400, "reasoning_effort 'max' is unsupported for this model"),
        api_error(400, "reasoning_effort is not supported"),
        good,
    ], effort="max")
    reply = await client.chat([{"role": "user", "content": "hi"}])
    assert reply.text == "ok"
    assert calls[0]["reasoning_effort"] == "max"
    assert calls[1]["reasoning_effort"] == "high"  # downgraded, not dropped
    assert "reasoning_effort" not in calls[2]      # then dropped outright


async def test_non_stream_mode_sends_no_stream_fields(monkeypatch):
    client, calls = _stream_client(
        monkeypatch, [make_response("ok")], stream=False
    )
    reply = await client.chat([{"role": "user", "content": "hi"}])
    assert reply.text == "ok"
    assert "stream" not in calls[0]
    assert "stream_options" not in calls[0]


async def test_stream_preserves_unknown_delta_fields(monkeypatch):
    """Gateway-specific fields (e.g. signatures) round-trip onto the turn."""
    chunks = [
        _Chunk({"content": "hi", "signature": "sig-abc",
                "tool_calls": []}),
        _Chunk(delta=_Delta(), finish_reason="stop"),
    ]
    client, _ = _stream_client(monkeypatch, [_Stream(chunks)])
    reply = await client.chat([{"role": "user", "content": "hi"}])
    assert reply.turn["signature"] == "sig-abc"


def test_effort_defaults_per_model_family(monkeypatch):
    # The gateway's own defaults: max for Claude/GLM, xhigh for the Gemini
    # models that top out there (sending "high" would silently downgrade
    # them), high for the rest.
    monkeypatch.setenv("MODEL_NAME", "claude-opus-5-5")
    import importlib
    importlib.reload(llm)
    assert llm.EFFORT == "max"
    monkeypatch.setenv("MODEL_NAME", "gemini-4-neon")
    importlib.reload(llm)
    assert llm.EFFORT == "xhigh"
    monkeypatch.setenv("MODEL_NAME", "gemini-helium")
    importlib.reload(llm)
    assert llm.EFFORT == "xhigh"
    monkeypatch.setenv("MODEL_NAME", "gemini-3.8-flash")
    importlib.reload(llm)
    assert llm.EFFORT == "high"
    monkeypatch.setenv("MODEL_NAME", "qwen3-coder-480b")
    importlib.reload(llm)
    assert llm.EFFORT == "high"
    # restore the module state for the rest of the suite
    monkeypatch.setenv("MODEL_NAME", "fake-model")
    importlib.reload(llm)


def test_claude_keeps_none_tool_choice_for_wrap_up(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = llm.ModelClient(model="claude-opus-5-5", effort="max", stream=False)
    req_none = client._build_request(MESSAGES, TOOLS, tool_choice="none", max_tokens=100)
    assert req_none.get("tool_choice") == "none"
    req_req = client._build_request(MESSAGES, TOOLS, tool_choice="required", max_tokens=100)
    assert "tool_choice" not in req_req



def test_glm_52_uses_max_reasoning_effort(monkeypatch):
    """PLE's GLM 5.2 gateway supports max; keep SPARK's default explicit."""
    import importlib

    monkeypatch.delenv("SPARK_REASONING_EFFORT", raising=False)
    monkeypatch.setenv("MODEL_NAME", "glm-5.2")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    importlib.reload(llm)
    assert llm.EFFORT == "max"
    client = llm.ModelClient()
    assert client.model == "glm-5.2"
    assert client.effort == "max"
    request = client._build_request(MESSAGES, TOOLS, tool_choice="auto", max_tokens=None)
    assert request["reasoning_effort"] == "max"

    # Restore module globals for tests that run after this one.
    monkeypatch.setenv("MODEL_NAME", "fake-model")
    importlib.reload(llm)
