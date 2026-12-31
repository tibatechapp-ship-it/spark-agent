"""Transport chaos tests for spark.llm (ROADMAP W3).

Exercises realistic gateway failure modes deterministically with zero real
sleep: mid-stream drops, mid-stream connection resets, empty streams,
one-time 400 parameter rejections, 429 rate-limit bursts, compound chaos
sequences, and secret redaction before logging.
"""

import asyncio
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

MESSAGES = [{"role": "user", "content": "check deflection"}]


class _Chunk:
    def __init__(self, content=None, finish_reason=None):
        delta = None
        if content is not None:
            delta = type("Delta", (), {
                "content": content,
                "model_dump": lambda self, exclude_none=True: {"content": content},
            })()
        self.choices = [
            type("Choice", (), {"delta": delta, "finish_reason": finish_reason})()
        ] if (delta is not None or finish_reason) else []
        self.usage = None


class _Stream:
    def __init__(self, items):
        self._items = items

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for item in self._items:
            await asyncio.sleep(0)
            if isinstance(item, Exception):
                raise item
            yield item


def _http_err(status, message):
    req = httpx.Request("POST", "http://chaos-gateway/v1/chat/completions")
    resp = httpx.Response(status, request=req, text=message)
    if status == 400:
        return openai.BadRequestError(message, response=resp, body=None)
    if status == 429:
        return openai.RateLimitError(message, response=resp, body=None)
    return openai.InternalServerError(message, response=resp, body=None)


def _conn_err(message="connection reset mid-stream"):
    req = httpx.Request("POST", "http://chaos-gateway/v1/chat/completions")
    return openai.APIConnectionError(message=message, request=req)


def _no_sleep(monkeypatch):
    sleeps = []

    async def fake_sleep(seconds):
        if seconds > 0:
            sleeps.append(seconds)

    monkeypatch.setattr(llm.asyncio, "sleep", fake_sleep)
    return sleeps


def _chaos_client(monkeypatch, outcomes, **kwargs):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-test-key")
    client = llm.ModelClient(model="chaos-model", **kwargs)
    calls = []

    async def fake_create(**request):
        calls.append(request)
        idx = len(calls) - 1
        assert idx < len(outcomes), f"unexpected retry #{idx + 1}"
        item = outcomes[idx]
        if isinstance(item, Exception):
            raise item
        return item

    client._client.chat.completions.create = fake_create
    return client, calls


@pytest.mark.asyncio
async def test_chaos_mid_stream_cut_retries_and_recovers(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    cut = _Stream([_Chunk("partial answer without finish")])
    good = _Stream([_Chunk("final "), _Chunk("answer", finish_reason="stop")])
    client, calls = _chaos_client(monkeypatch, [cut, good], stream=True, effort="low")
    reply = await client.chat(MESSAGES)
    assert reply.text == "final answer"
    assert len(calls) == 2
    assert sleeps == [llm.RETRY_WAITS[0]]


@pytest.mark.asyncio
async def test_chaos_mid_stream_connection_reset_recovers(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    dropped = _Stream([_Chunk("halfway"), _conn_err()])
    good = _Stream([_Chunk("recovered", finish_reason="stop")])
    client, calls = _chaos_client(monkeypatch, [dropped, good], stream=True, effort="low")
    reply = await client.chat(MESSAGES)
    assert reply.text == "recovered"
    assert len(calls) == 2
    assert sleeps == [llm.RETRY_WAITS[0]]


@pytest.mark.asyncio
async def test_chaos_empty_streams_retry_then_succeed(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    empty_a = _Stream([])
    empty_b = _Stream([])
    good = _Stream([_Chunk("ok", finish_reason="stop")])
    client, calls = _chaos_client(monkeypatch, [empty_a, empty_b, good], stream=True, effort="low")
    reply = await client.chat(MESSAGES)
    assert reply.text == "ok"
    assert len(calls) == 3
    assert sleeps == list(llm.RETRY_WAITS[:2])


@pytest.mark.asyncio
async def test_chaos_one_time_400_max_completion_tokens_remedy(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    err = _http_err(400, "Unsupported parameter: 'max_completion_tokens' is not supported")
    good = _Stream([_Chunk("ok", finish_reason="stop")])
    client, calls = _chaos_client(monkeypatch, [err, good], stream=True, effort="low")
    reply = await client.chat(MESSAGES)
    assert reply.text == "ok"
    assert sleeps == []
    assert "max_completion_tokens" in calls[0]
    assert "max_tokens" in calls[1]
    assert "max_completion_tokens" not in calls[1]


@pytest.mark.asyncio
async def test_chaos_one_time_400_multimodal_rejection_strips_images(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    err = _http_err(400, "This model does not support image_url input")
    good = _Stream([_Chunk("text-only fallback ok", finish_reason="stop")])
    client, calls = _chaos_client(monkeypatch, [err, good], stream=True, effort="low")
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": "Inspect drawing"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
        ],
    }]
    reply = await client.chat(messages)
    assert reply.text == "text-only fallback ok"
    assert sleeps == []
    retry_parts = calls[1]["messages"][0]["content"]
    assert all(p.get("type") != "image_url" for p in retry_parts)


@pytest.mark.asyncio
async def test_chaos_429_burst_backs_off_and_recovers(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    burst = [_http_err(429, "rate limit exceeded") for _ in range(3)]
    good = _Stream([_Chunk("survived burst", finish_reason="stop")])
    client, calls = _chaos_client(monkeypatch, burst + [good], stream=True, effort="low")
    reply = await client.chat(MESSAGES)
    assert reply.text == "survived burst"
    assert len(calls) == 4
    assert sleeps == list(llm.RETRY_WAITS[:3])


@pytest.mark.asyncio
async def test_chaos_429_burst_exhausts_retries_and_raises(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    total = len(llm.RETRY_WAITS) + 1
    burst = [_http_err(429, "rate limit exceeded") for _ in range(total)]
    client, calls = _chaos_client(monkeypatch, burst, stream=True, effort="low")
    with pytest.raises(openai.RateLimitError):
        await client.chat(MESSAGES)
    assert len(calls) == total
    assert sleeps == list(llm.RETRY_WAITS)


@pytest.mark.asyncio
async def test_chaos_compound_429_remedy_and_stream_cut(monkeypatch):
    sleeps = _no_sleep(monkeypatch)
    outcomes = [
        _http_err(429, "too many requests"),
        _http_err(400, "stream_options is not supported"),
        _Stream([_Chunk("partial")]),
        _Stream([_Chunk("done", finish_reason="stop")]),
    ]
    client, calls = _chaos_client(monkeypatch, outcomes, stream=True, effort="low")
    reply = await client.chat(MESSAGES)
    assert reply.text == "done"
    assert len(calls) == 4
    assert "stream_options" not in calls[2]
    assert sleeps == list(llm.RETRY_WAITS[:2])


def test_redact_secrets_strips_common_token_formats():
    # Built dynamically so static secret scanners never flag synthetic fixtures.
    fake_gh = "ghp_" + "A" * 20
    fake_hf = "hf_" + "B" * 20
    fake_bearer = "Bearer " + "C" * 24
    raw = f"err {fake_gh} and {fake_hf} with {fake_bearer}"
    cleaned = llm._redact_secrets(raw)
    assert fake_gh not in cleaned
    assert fake_hf not in cleaned
    assert fake_bearer not in cleaned
    assert cleaned.count("[REDACTED]") == 3
