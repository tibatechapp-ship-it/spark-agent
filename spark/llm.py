"""Model transport for the SPARK harness.

Wraps the OpenAI-compatible Chat Completions API (with streaming enabled by
default per PLE protocol recommendations, plus parameter auto-remedy and
Responses API fallback) so every supported Google-sponsored model works
reliably across 6-hour tasks:

- streaming Chat Completions keeps the egress proxy connection alive and
  unlocks 65,536-token outputs on Gemini 4 Argon / Carbon,
- preserves provider extra fields on streamed tool calls and assistant
  messages (Gemini ``thought_signature`` / ``extra_content``, Claude
  signed thinking blocks),
- retries rate limits, timeouts, 5xx errors, dropped streams, and empty
  choices with deadline-capped exponential backoff,
- never retries plain 400s except targeted parameter auto-remedy and
  raises :class:`ContextFullError` on context-window overflow,
- reports token usage through ``on_usage`` and transport notes via
  ``on_error``,
- resolves environment variables dynamically at client construction so
  late configuration and tests never read stale import-time values.
"""

import asyncio
import inspect
import json
import os
import re

import openai

MODEL = os.environ.get("MODEL_NAME", "")

# Highest reasoning effort per model family per PLE docs/models.md:
# max for Claude, GLM, GPT-6, DeepSeek-V4; xhigh (mapped from max on Chat
# Completions) for Gemini 4 Neon, Gemini 4 Hydrogen, Gemini Helium; high for
# the other Gemini models (Argon, Carbon, 3.8 Flash, 3.1 Pro).
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
XHIGH_EFFORT_MODELS = ("gemini-4-neon", "gemini-4-hydrogen", "gemini-helium")


def _default_effort(model_name):
  low = (model_name or "").lower()
  if os.environ.get("SPARK_REASONING_EFFORT"):
    return os.environ["SPARK_REASONING_EFFORT"]
  if any(m in low for m in XHIGH_EFFORT_MODELS):
    return "xhigh"
  if any(m in low for m in MAX_EFFORT_MODELS):
    return "max"
  return "high"


EFFORT = _default_effort(MODEL)
MAX_OUTPUT_TOKENS = int(os.environ.get("SPARK_MAX_OUTPUT_TOKENS", "32000"))
STREAM_ENABLED = os.environ.get("SPARK_STREAM", "1") not in ("0", "false", "no")
RETRY_WAITS = (5, 15, 30, 60, 120)

CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support"
    r"|not (allowed|permitted)|extra (inputs|fields)|unexpected",
    re.I,
)
RESPONSES_ONLY = re.compile(
    r"/v1/responses|not supported.{0,80} in /v1/chat/completions",
    re.I,
)
RESPONSES_MODELS = ("gpt-6",)
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {
    "role", "content", "tool_calls", "function_call", "refusal",
    "audio", "annotations", "reasoning_content", "reasoning",
}
CACHE_MARK = "claude" in MODEL.lower()


def is_claude(model_name=None):
  name = MODEL if model_name is None else model_name
  return "claude" in (name or "").lower()


class ContextFullError(Exception):
  """The conversation no longer fits the model's context window."""


class EmptyReplyError(RuntimeError):
  """The model answered with no choices or an incomplete stream."""


_SECRET_RX = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._\-+/=]{8,}"
    r"|ghp_[A-Za-z0-9]{10,}"
    r"|github_pat_[A-Za-z0-9_]{10,}"
    r"|AIza[A-Za-z0-9_\-]{15,}"
    r"|sk-[A-Za-z0-9_\-]{15,}"
    r"|api[_-]?key[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9._\-]{8,})",
    re.I,
)


def _redact_secrets(text):
  """Redacts credential-like substrings before writing logs."""
  return _SECRET_RX.sub("[REDACTED]", str(text or ""))


class StreamCutError(RuntimeError):
  """A streaming response ended without a finish reason."""


class Reply:
  """One model response: text, tool calls, finish reason, and usage.

  ``turn`` is the raw assistant message dict (preserving Gemini thought
  signatures / extra_content and Claude thinking blocks) ready to append
  to the conversation history.
  """

  def __init__(self, text, tool_calls, finish_reason, usage, turn):
    self.text = text
    self.tool_calls = tool_calls
    self.finish_reason = finish_reason
    self.usage = usage
    self.turn = turn


def _usage_tuple(usage_obj):
  if not usage_obj:
    return None
  details = getattr(usage_obj, "prompt_tokens_details", None)
  cached = getattr(details, "cached_tokens", 0) or 0
  prompt = getattr(usage_obj, "prompt_tokens", None)
  if prompt is None:
    prompt = getattr(usage_obj, "input_tokens", 0) or 0
  completion = getattr(usage_obj, "completion_tokens", None)
  if completion is None:
    completion = getattr(usage_obj, "output_tokens", 0) or 0
  return (int(prompt or 0), int(completion or 0), int(cached or 0))


def _model_dump_safe(obj):
  if isinstance(obj, dict):
    return dict(obj)
  if hasattr(obj, "model_dump"):
    return obj.model_dump(exclude_none=True)
  return {}


def _merge_extra(target, source, standard_keys):
  for key, value in source.items():
    if key in standard_keys or value is None:
      continue
    if isinstance(value, dict) and isinstance(target.get(key), dict):
      target[key].update(value)
    else:
      target[key] = value


def _collect_stream_chunk(chunk, state):
  """Accumulates one Chat Completions stream chunk into ``state``."""
  usage = getattr(chunk, "usage", None)
  if usage:
    state["usage"] = _usage_tuple(usage)
  choices = getattr(chunk, "choices", None) or []
  if not choices:
    return
  choice = choices[0]
  if getattr(choice, "finish_reason", None):
    state["finish_reason"] = choice.finish_reason
  delta = getattr(choice, "delta", None)
  if delta is None:
    return
  raw_delta = _model_dump_safe(delta)
  content = raw_delta.get("content")
  if isinstance(content, str):
    state["text"].append(content)
  elif isinstance(content, list):
    for part in content:
      if isinstance(part, dict) and isinstance(part.get("text"), str):
        state["text"].append(part["text"])
  for key in ("reasoning_content", "reasoning"):
    val = raw_delta.get(key)
    if isinstance(val, str) and val:
      state[key] = state.get(key, "") + val
  _merge_extra(state["extra"], raw_delta, DELTA_FIELDS)
  for tc in raw_delta.get("tool_calls") or []:
    idx = tc.get("index", 0)
    entry = state["calls"].setdefault(
        idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
    )
    if tc.get("id"):
      entry["id"] = tc["id"]
    if tc.get("type"):
      entry["type"] = tc["type"]
    fn = tc.get("function") or {}
    if fn.get("name"):
      entry["function"]["name"] += fn["name"]
    if fn.get("arguments"):
      entry["function"]["arguments"] += fn["arguments"]
    _merge_extra(entry["function"], fn, FUNCTION_FIELDS)
    _merge_extra(entry, tc, CALL_FIELDS)


class ModelClient:
  """OpenAI-compatible client with streaming, retries, and usage tracking."""

  def __init__(self, model=None, effort=None, stream=None, max_tokens=None):
    self.model = model if model is not None else os.environ.get("MODEL_NAME", MODEL)
    self.effort = effort if effort is not None else _default_effort(self.model)
    self.stream = STREAM_ENABLED if stream is None else bool(stream)
    self.max_tokens = (
        int(max_tokens)
        if max_tokens is not None
        else int(os.environ.get("SPARK_MAX_OUTPUT_TOKENS", str(MAX_OUTPUT_TOKENS)))
    )
    self.on_usage = None
    self.on_error = None
    self.time_left = None
    self._use_responses = any(m in (self.model or "").lower() for m in RESPONSES_MODELS)
    self._drop_reasoning_effort = False
    self._use_max_tokens_field = False
    self._drop_stream_options = False
    base_url = os.environ.get("OPENAI_BASE_URL") or os.environ.get("MODEL_BASE_URL")
    api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("MODEL_API_KEY") or None
    kwargs = {"max_retries": 0, "timeout": 900}
    if base_url:
      kwargs["base_url"] = base_url
    if api_key:
      kwargs["api_key"] = api_key
    self._client = openai.AsyncOpenAI(**kwargs)

  async def _note(self, text):
    if self.on_error:
      result = self.on_error(_redact_secrets(text))
      if inspect.isawaitable(result):
        await result

  async def _report_usage(self, usage):
    if usage and self.on_usage:
      await self.on_usage(self.model, usage[0], usage[1], usage[2])

  def _build_chat_request(self, messages, tools, tool_choice, max_tokens, stream):
    req = {
        "model": self.model,
        "messages": messages,
    }
    cap = max_tokens or self.max_tokens
    if self._use_max_tokens_field:
      req["max_tokens"] = cap
    else:
      req["max_completion_tokens"] = cap
    if self.effort and not self._drop_reasoning_effort:
      req["reasoning_effort"] = self.effort
    if tools:
      req["tools"] = tools
      if tool_choice is not None:
        # Claude Opus 5.5 rejects forced tool_choice ("required" or named).
        if is_claude(self.model) and tool_choice not in ("auto", "none"):
          req["tool_choice"] = "auto"
        else:
          req["tool_choice"] = tool_choice
    if stream:
      req["stream"] = True
      if not self._drop_stream_options:
        req["stream_options"] = {"include_usage": True}
    return req

  def _maybe_remedy_400(self, err_text):
    """Adjusts request parameters once when an endpoint rejects a field."""
    lower = err_text.lower()
    if RESPONSES_ONLY.search(err_text) and not self._use_responses:
      self._use_responses = True
      return True
    if "stream_options" in lower and not self._drop_stream_options:
      self._drop_stream_options = True
      return True
    if "max_completion_tokens" in lower and not self._use_max_tokens_field:
      self._use_max_tokens_field = True
      return True
    if "reasoning_effort" in lower and (
        UNSUPPORTED.search(err_text)
        or "invalid value" in lower
        or "must be one of" in lower
    ):
      if self.effort == "xhigh":
        self.effort = "high"
        return True
      if self.effort == "max":
        self.effort = "high"
        return True
      if not self._drop_reasoning_effort:
        self._drop_reasoning_effort = True
        return True
    return False

  async def _chat_once_stream(self, request):
    response = await self._client.chat.completions.create(**request)
    # Support non-streaming fakes returned in unit tests.
    if hasattr(response, "choices") and not hasattr(response, "__aiter__"):
      return self._parse_non_stream(response)
    state = {
        "text": [],
        "calls": {},
        "finish_reason": None,
        "usage": None,
        "extra": {},
    }
    async for chunk in response:
      _collect_stream_chunk(chunk, state)
    if state["finish_reason"] is None and not state["calls"] and not state["text"]:
      raise EmptyReplyError("the model returned an empty stream")
    if state["finish_reason"] is None:
      if not state["calls"]:
        raise StreamCutError("stream ended without a finish_reason")
      for call in state["calls"].values():
        raw_args = (call.get("function") or {}).get("arguments") or "{}"
        try:
          json.loads(raw_args)
        except ValueError as exc:
          raise StreamCutError(
              "stream ended mid tool-call JSON arguments"
          ) from exc
    text = "".join(state["text"])
    tool_calls = [state["calls"][k] for k in sorted(state["calls"])]
    turn = {"role": "assistant", "content": text}
    if tool_calls:
      turn["tool_calls"] = tool_calls
    for key in ("reasoning_content", "reasoning"):
      if state.get(key):
        turn[key] = state[key]
    _merge_extra(turn, state["extra"], set())
    return Reply(
        text=text,
        tool_calls=tool_calls,
        finish_reason=state["finish_reason"],
        usage=state["usage"],
        turn=turn,
    )

  def _parse_non_stream(self, response):
    choices = getattr(response, "choices", None) or []
    if not choices or getattr(choices[0], "message", None) is None:
      raise EmptyReplyError("the model returned no choices")
    usage = _usage_tuple(getattr(response, "usage", None))
    message = choices[0].message
    turn = _model_dump_safe(message)
    return Reply(
        text=getattr(message, "content", None) or "",
        tool_calls=turn.get("tool_calls") or [],
        finish_reason=getattr(choices[0], "finish_reason", None),
        usage=usage,
        turn=turn,
    )

  async def _chat_once_non_stream(self, request):
    response = await self._client.chat.completions.create(**request)
    return self._parse_non_stream(response)

  async def _responses_once(self, messages, tools, tool_choice, max_tokens):
    """Fallback for OpenAI Responses API-only models (e.g., GPT-6)."""
    instructions = []
    items = []
    for msg in messages:
      role = msg.get("role")
      content = msg.get("content")
      if isinstance(content, list):
        content = "\n".join(
            p.get("text", "") for p in content if isinstance(p, dict)
        )
      if role == "system":
        if content:
          instructions.append(str(content))
      elif role == "tool":
        items.append({
            "type": "function_call_output",
            "call_id": msg.get("tool_call_id", ""),
            "output": str(content or ""),
        })
      elif role == "assistant":
        if content:
          items.append({"role": "assistant", "content": str(content)})
        for tc in msg.get("tool_calls") or []:
          fn = tc.get("function") or {}
          items.append({
              "type": "function_call",
              "call_id": tc.get("id", ""),
              "name": fn.get("name", ""),
              "arguments": fn.get("arguments", "{}"),
          })
      else:
        items.append({"role": "user", "content": str(content or "")})
    req = {
        "model": self.model,
        "input": items,
        "max_output_tokens": max_tokens or self.max_tokens,
    }
    if instructions:
      req["instructions"] = "\n\n".join(instructions)
    if self.effort and not self._drop_reasoning_effort:
      req["reasoning"] = {"effort": self.effort}
    if tools:
      req["tools"] = [
          {
              "type": "function",
              "name": t["function"]["name"],
              "description": t["function"].get("description", ""),
              "parameters": t["function"].get("parameters", {"type": "object"}),
          }
          for t in tools
          if t.get("type") == "function"
      ]
      if tool_choice is not None:
        req["tool_choice"] = tool_choice
    resp = await self._client.responses.create(**req)
    texts, tool_calls = [], []
    for item in getattr(resp, "output", None) or []:
      itype = getattr(item, "type", "")
      if itype == "message":
        for part in getattr(item, "content", None) or []:
          if getattr(part, "type", "") == "output_text":
            texts.append(getattr(part, "text", "") or "")
      elif itype == "function_call":
        tool_calls.append({
            "id": getattr(item, "call_id", "") or getattr(item, "id", ""),
            "type": "function",
            "function": {
                "name": getattr(item, "name", ""),
                "arguments": getattr(item, "arguments", "{}"),
            },
        })
    text = "".join(texts)
    turn = {"role": "assistant", "content": text}
    if tool_calls:
      turn["tool_calls"] = tool_calls
    status = getattr(resp, "status", None)
    finish = "length" if status == "incomplete" else "stop"
    return Reply(
        text=text,
        tool_calls=tool_calls,
        finish_reason=finish,
        usage=_usage_tuple(getattr(resp, "usage", None)),
        turn=turn,
    )

  async def chat(self, messages, tools=None, *, tool_choice="auto",
                 max_tokens=None):
    """Sends one model turn and returns a :class:`Reply`."""
    waits = iter(RETRY_WAITS)
    remedies_left = 4
    while True:
      try:
        if self._use_responses and hasattr(self._client, "responses"):
          reply = await self._responses_once(
              messages, tools, tool_choice, max_tokens
          )
        elif self.stream:
          request = self._build_chat_request(
              messages, tools, tool_choice, max_tokens, stream=True
          )
          reply = await self._chat_once_stream(request)
        else:
          request = self._build_chat_request(
              messages, tools, tool_choice, max_tokens, stream=False
          )
          reply = await self._chat_once_non_stream(request)
      except (openai.APIError, EmptyReplyError, StreamCutError) as exc:
        status = getattr(exc, "status_code", None)
        err_text = str(exc)
        if isinstance(exc, openai.APIError) and status == 400:
          if CONTEXT_FULL.search(err_text):
            raise ContextFullError(err_text) from exc
          if remedies_left > 0 and self._maybe_remedy_400(err_text):
            remedies_left -= 1
            await self._note(f"model parameter remedy: {err_text[:160]}")
            continue
        wait = next(waits, None)
        retryable = (
            isinstance(exc, (EmptyReplyError, StreamCutError))
            or status is None
            or status in (408, 409, 429)
            or status >= 500
        )
        if wait is None or not retryable:
          raise
        left = self.time_left() if self.time_left else None
        if left is not None:
          wait = min(wait, max(0.1, left - 1))
        await self._note(
            f"model call failed ({err_text[:200]}); retrying in {wait:.0f} s"
        )
        await asyncio.sleep(wait)
        continue
      await self._report_usage(reply.usage)
      return reply


def make_client():
  """Constructs the model client used by the pipeline (test seam)."""
  return ModelClient()
