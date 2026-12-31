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
