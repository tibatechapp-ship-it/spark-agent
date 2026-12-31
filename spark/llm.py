"""Model transport for the SPARK harness.

Wraps the OpenAI-compatible Chat Completions API (the evaluator provides
``OPENAI_BASE_URL`` / ``OPENAI_API_KEY`` / ``MODEL_NAME`` for every supported
model) with the behavior the PLE protocol demands:

- generous client timeout (reasoning models can think silently for many
  minutes; the egress proxy closes idle connections at 30 minutes),
- retry with exponential backoff on rate limits, server errors, dropped
  connections, and replies with no choices; never on plain 400s except
  context overflow (handled by the caller by shortening the conversation),
- retry sleeps capped at the task deadline (``time_left`` hook) and a log
  hook (``on_error``) so the pipeline can trace transport problems,
- token usage reporting through a callback the pipeline wires to
  ``session.usage``.

The module exposes :func:`make_client` as the single construction point so
tests can substitute a scripted fake model without touching the pipeline.
"""

import asyncio
import inspect
import os
import re

import openai

MODEL = os.environ.get("MODEL_NAME", "")
# Highest reasoning effort per model family: max for Claude, GLM, GPT-6 and
# DeepSeek-V4; high for the others (Gemini refuses max). Overridable.
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT = os.environ.get("SPARK_REASONING_EFFORT") or (
    "max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high"
)
MAX_OUTPUT_TOKENS = int(os.environ.get("SPARK_MAX_OUTPUT_TOKENS", "32000"))
# Seconds between retries once the SDK's own quick retries are exhausted.
RETRY_WAITS = (5, 15, 30, 60, 120)
# How endpoints word a 400 saying the conversation no longer fits the context
# window: Claude, OpenAI and vLLM, Gemini, xAI.
CONTEXT_FULL = re.compile(
    r"context.?(length|window)|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
CACHE_MARK = "claude" in MODEL.lower()


class ContextFullError(Exception):
  """The conversation no longer fits the model's context window."""


class EmptyReplyError(RuntimeError):
  """The model answered with no choices (a transient gateway fault)."""


class Reply:
  """One model response: text, tool calls, finish reason, and usage.

  ``turn`` is the raw assistant message dict (with fields such as Gemini
  thought signatures kept intact) ready to append to the conversation.
  """

  def __init__(self, text, tool_calls, finish_reason, usage, turn):
    self.text = text
    self.tool_calls = tool_calls  # list of raw tool-call dicts
    self.finish_reason = finish_reason  # may be None from some gateways
    self.usage = usage  # (input_tokens, output_tokens, cache_read_tokens)
    self.turn = turn  # raw assistant message dict


class ModelClient:
  """Chat Completions client with retries and usage reporting.

  Attributes:
    on_usage: optional async callable ``(model, input, output, cached)`` the
      pipeline sets to report token usage per call.
    on_error: optional sync or async callable taking one short string,
      invoked for every model call that is retried (transport log).
    time_left: optional callable returning the seconds left on the task
      clock (or ``None``); retry sleeps never outlast it.
  """

  def __init__(self, model=None, effort=None):
    self.model = model or MODEL
    self.effort = effort or EFFORT
    self.on_usage = None
    self.on_error = None
    self.time_left = None
    # Non-streaming: a max-effort response can take over 15 minutes before
    # any bytes arrive, so the timeout matches the egress idle limit.
    self._client = openai.AsyncOpenAI(max_retries=5, timeout=1800)

  async def _note(self, text):
    """Reports `text` to ``on_error`` when set (sync or async callable)."""
    if self.on_error:
      result = self.on_error(text)
      if inspect.isawaitable(result):
        await result

  async def chat(self, messages, tools=None, *, tool_choice="auto",
                 max_tokens=None):
    """Sends one chat completion request and returns a :class:`Reply`.

    Retries rate limits, server errors, dropped connections, and replies
    with an empty ``choices`` list, with backoff. Raises
    :class:`ContextFullError` on a 400 that says the conversation is too
    long (the caller should shorten it and retry), and re-raises any other
    error once the retries are exhausted.

    Args:
      messages: OpenAI chat messages (already cache-marked if needed).
      tools: OpenAI tool definitions, or ``None``/empty for a plain turn;
        a plain turn omits ``tools`` and ``tool_choice`` entirely, because
        several gateways reject a ``tools: null`` body with a 400.
      tool_choice: "auto", "none", or a named choice (sent only with tools).
      max_tokens: output cap; defaults to :data:`MAX_OUTPUT_TOKENS`.
    """
    request = {
        "model": self.model,
        "messages": messages,
        "reasoning_effort": self.effort,
        "max_completion_tokens": max_tokens or MAX_OUTPUT_TOKENS,
    }
    if tools:
      request["tools"] = tools
      if tool_choice is not None:
        request["tool_choice"] = tool_choice
    waits = iter(RETRY_WAITS)
    while True:
      try:
        response = await self._client.chat.completions.create(**request)
        choices = getattr(response, "choices", None) or []
        if not choices or getattr(choices[0], "message", None) is None:
          raise EmptyReplyError("the model returned no choices")
      except (openai.APIError, EmptyReplyError) as exc:
        status = getattr(exc, "status_code", None)
        if (isinstance(exc, openai.APIError) and status == 400
            and CONTEXT_FULL.search(str(exc))):
          raise ContextFullError(str(exc)) from exc
        wait = next(waits, None)
        if wait is None or not (
            status is None or status in (408, 409, 429) or status >= 500
        ):
          raise
        left = self.time_left() if self.time_left else None
        if left is not None:
          # Never sleep past the task deadline: wake just before it ends.
          wait = min(wait, max(0.1, left - 1))
        await self._note(
            f"model call failed ({str(exc)[:200]}); retrying in {wait:.0f} s"
        )
        await asyncio.sleep(wait)
        continue
      if response.usage and self.on_usage:
        details = getattr(response.usage, "prompt_tokens_details", None)
        await self.on_usage(
            self.model,
            response.usage.prompt_tokens,
            response.usage.completion_tokens,
            getattr(details, "cached_tokens", 0) or 0,
        )
      message = choices[0].message
      usage = None
      if response.usage:
        usage = (
            response.usage.prompt_tokens,
            response.usage.completion_tokens,
            (getattr(getattr(response.usage, "prompt_tokens_details", None),
                     "cached_tokens", 0) or 0),
        )
      # model_dump keeps fields such as Gemini thought signatures intact, so
      # the turn can be sent back verbatim in the conversation history.
      turn = message.model_dump(exclude_none=True)
      return Reply(
          text=message.content or "",
          tool_calls=turn.get("tool_calls") or [],
          finish_reason=getattr(choices[0], "finish_reason", None),
          usage=usage,
          turn=turn,
      )


def make_client():
  """Constructs the model client used by the pipeline (test seam)."""
  return ModelClient()
