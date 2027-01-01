"""Model transport for the SPARK harness.

Wraps the OpenAI-compatible Chat Completions API (the evaluator provides
``OPENAI_BASE_URL`` / ``OPENAI_API_KEY`` / ``MODEL_NAME`` for every supported
model) with the behavior the PLE protocol demands:

- **streaming by default** (``SPARK_STREAM=0`` disables): the egress proxy
  closes connections idle for 30 minutes, and a max-effort reasoning turn
  can think silently for a quarter hour before its first byte — a stream
  keeps bytes flowing and per-chunk reads well inside the client timeout.
  A stream that ends without a finish reason, or with nothing at all, is a
  transient fault and is retried from scratch (partial output discarded so
  the model never sees a truncated turn);
- **400 parameter remedies**: when an endpoint rejects a field this client
  sends (``stream_options``, ``max_completion_tokens``, or a
  ``reasoning_effort`` level it does not support), the field is dropped or
  downgraded once and the call retried, before the error is surfaced;
- retry with exponential backoff on rate limits, server errors, dropped
  connections, and empty replies; never on plain 400s except context
  overflow (raised as :class:`ContextFullError` for the caller to shorten
  the conversation);
- retry sleeps capped at the task deadline (``time_left`` hook) and a log
  hook (``on_error``) so the pipeline can trace transport problems;
- token usage reporting through a callback the pipeline wires to
  ``session.usage``.

The module exposes :func:`make_client` as the single construction point so
tests can substitute a scripted fake model without touching the pipeline.
"""

import asyncio
import inspect
import json
import os
import re

import openai

from . import backoff, context
from .budget import TokenBudgetExhausted

MODEL = os.environ.get("MODEL_NAME", "")
# Highest reasoning effort per model family: max for Claude, GLM, GPT-6 and
# DeepSeek-V4; xhigh for the Gemini models whose gateway tops out there
# (Neon, Hydrogen, Helium — sending their default "high" instead would
# silently downgrade them); high for the rest. Overridable.
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
XHIGH_EFFORT_MODELS = ("neon", "hydrogen", "helium")
def _default_effort(model_name):
    """Returns the highest supported reasoning effort for `model_name`."""
    low = (model_name or "").lower()
    if any(m in low for m in MAX_EFFORT_MODELS):
        return "max"
    if any(m in low for m in XHIGH_EFFORT_MODELS):
        return "xhigh"
    return "high"


def _resolve_max_output_tokens():
    raw = os.environ.get("SPARK_MAX_OUTPUT_TOKENS", "")
    if not raw:
        return 32000
    try:
        value = int(raw)
    except ValueError:
        return 32000
    return value if value > 0 else 32000


EFFORT = os.environ.get("SPARK_REASONING_EFFORT") or _default_effort(MODEL)
if EFFORT.lower() in ("off", "omit", "disabled"):
    EFFORT = ""  # send no reasoning_effort at all
MAX_OUTPUT_TOKENS = _resolve_max_output_tokens()
# Streaming keeps bytes flowing through the egress proxy; disable with
# SPARK_STREAM=0 (some proxies and fakes speak only request/response).
STREAM_ENABLED = os.environ.get("SPARK_STREAM", "1") not in (
    "0", "false", "no",
)
# Opt-in W3 stream resumption: keep partial text when a stream drops without a
# finish_reason and ask the model to continue instead of restarting from scratch.
# Kept default-off until measured on the 29-task Docker dev set.
STREAM_RESUME = os.environ.get("SPARK_STREAM_RESUME", "0") not in (
    "", "0", "false", "no",
)
MAX_STREAM_RESUMES = 2
# Seconds between retries once the SDK's own quick retries are exhausted.
RETRY_WAITS = (5, 15, 30, 60, 120)
# Further retries for rate limits and outages while the stage has time.
OUTAGE_WAIT = 120
OUTAGE_RETRIES = 12
MIN_OUTPUT_TOKENS = 1024
# How endpoints word a 400 saying the conversation no longer fits the context
# window: Claude, OpenAI and vLLM, Gemini, xAI.
CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many tokens"
    r"|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
# How endpoints word "this parameter/level is not supported".
UNSUPPORTED = re.compile(r"unsupported|not supported|unrecognized|invalid|unknown|not permitted"
    r"|not allowed|extra.?(inputs|fields|forbidden)|unexpected",
                         re.I)
IMAGE_REJECTED = re.compile(
    r"image_url|image input|multimodal|does not support image"
    r"|image.{0,20}not supported|mmproj|vision is not",
    re.I,
)
OUTPUT_LIMIT = re.compile(
    r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed )?"
    r"(?:number of )?(?:output|completion) tokens (?:is |of )?(\d+)",
    re.I,
)
CACHE_MARK = "claude" in MODEL.lower()


def is_claude(model_name=None):
    name = MODEL if model_name is None else model_name
    return "claude" in (name or "").lower()



_SECRET_RX = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._\-+/=]{8,}"
    r"|ghp_[A-Za-z0-9]{10,}"
    r"|github_pat_[A-Za-z0-9_]{10,}"
    r"|AIza[A-Za-z0-9_\-]{15,}"
    r"|sk-[A-Za-z0-9_\-]{12,}"
    r"|hf_[A-Za-z0-9]{12,}"
    r'|api[_-]?key["\']?\s*[:=]\s*["\']?[A-Za-z0-9._\-]{10,})',
    re.I,
)


def _redact_secrets(text):
    """Redacts credential-like substrings before writing logs."""
    return _SECRET_RX.sub("[REDACTED]", str(text or ""))


def _strip_images(messages):
    """Returns a copy of `messages` with image_url content blocks replaced by text."""
    changed = False
    out = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and item.get("type") in ("image_url", "input_image"):
                    changed = True
                    parts.append({"type": "text", "text": "[image omitted: gateway rejected multimodal input]"})
                else:
                    parts.append(item)
            out.append({**msg, "content": parts})
        else:
            out.append(msg)
    return out, changed


class ContextFullError(Exception):
    """The conversation no longer fits the model's context window."""


class EmptyReplyError(RuntimeError):
    """The model answered with nothing at all (a transient gateway fault)."""


class StreamCutError(RuntimeError):
    """A stream ended without a finish reason; the reply is incomplete."""

    def __init__(self, message="", partial_text=""):
        super().__init__(message)
        self.partial_text = partial_text or ""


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


def _usage_tuple(usage):
    """Extracts ``(input, output, cache_read)`` from a usage object or None."""
    if not usage:
        return None
    details = getattr(usage, "prompt_tokens_details", None)
    prompt = getattr(usage, "prompt_tokens", 0) or 0
    output = getattr(usage, "completion_tokens", 0) or 0
    total = getattr(usage, "total_tokens", 0) or 0
    if isinstance(total, int) and total > prompt + output:
        output = total - prompt  # reasoning tokens left out of completion
    return (
        prompt,
        output,
        getattr(details, "cached_tokens", 0) or 0,
    )


def _model_dump_safe(message):
    """Dumps a pydantic message/delta to a dict, tolerating plain dicts."""
    if isinstance(message, dict):
        return dict(message)
    dump = getattr(message, "model_dump", None)
    if dump is not None:
        try:
            return dump(exclude_none=True)
        except TypeError:
            return dump()
    return dict(vars(message))


def _merge_thinking(blocks, new):
    """Joins streamed thinking fragments until a signature closes a block."""
    out = [dict(b) for b in blocks if isinstance(b, dict)]
    for block in new:
        if not isinstance(block, dict):
            continue
        last = out[-1] if out else None
        if (last is None or last.get("signature") or last.get("data")
                or block.get("data") or last.get("type") != block.get("type")):
            out.append(dict(block))
            continue
        last["thinking"] = (last.get("thinking") or "") + (block.get("thinking") or "")
        if block.get("signature"):
            last["signature"] = block["signature"]
    return out


def _merge_value(old, new, key):
    if key == "thinking_blocks" and isinstance(new, list):
        return _merge_thinking(old if isinstance(old, list) else [], new)
    if isinstance(old, dict) and isinstance(new, dict):
        merged = dict(old)
        for k, v in new.items():
            if v is not None:
                merged[k] = _merge_value(old.get(k), v, k)
        return merged
    if isinstance(old, list) and isinstance(new, list):
        return old + [v for v in new if v not in old]
    return old if old not in (None, "", [], {}) else new


def _signed_only(blocks):
    return [b for b in blocks
            if isinstance(b, dict) and (b.get("signature") or b.get("data"))]


def _drop_unsigned_thinking(turn):
    """Removes thinking blocks Claude would reject on the next turn."""
    if isinstance(turn.get("thinking_blocks"), list):
        turn["thinking_blocks"] = _signed_only(turn["thinking_blocks"])
    fields = turn.get("provider_specific_fields")
    if isinstance(fields, dict) and isinstance(fields.get("thinking_blocks"), list):
        turn["provider_specific_fields"] = {
            **fields, "thinking_blocks": _signed_only(fields["thinking_blocks"])}
    return turn


def _estimate_tokens(messages, tools=None):
    chars = sum(context._message_chars(m) for m in messages if isinstance(m, dict))
    if tools:
        chars += len(json.dumps(tools, default=str))
    return chars // 4 + 1


def _merge_extra(target, source, skip):
    """Copies unknown `source` keys into `target` for round-trip safety.

  Some gateways attach fields the OpenAI schema does not name (Gemini
  thought signatures, provider routing hints); dropping them breaks
  endpoints that require them back verbatim, so anything not explicitly
  handled is carried onto the outgoing turn.

  Args:
    target: Dict receiving the extra keys (modified in place).
    source: Raw delta/tool-call dict.
    skip: Key names this caller already handles.
  """
    for key, value in source.items():
        if key in skip or value is None:
            continue
        if key not in target:
            target[key] = (_merge_thinking([], value)
                           if key == "thinking_blocks" and isinstance(value, list)
                           else value)
        else:
            target[key] = _merge_value(target[key], value, key)


def _collect_stream_chunk(chunk, state):
    """Accumulates one Chat Completions stream chunk into `state`.

  Args:
    chunk: One streamed chunk object (or dict) from the endpoint.
    state: Accumulator dict with ``text``, ``calls``, ``finish_reason``,
      ``usage``, ``reasoning``, and ``extra`` keys.
  """
    usage = getattr(chunk, "usage", None)
    if usage:
        state["usage"] = _usage_tuple(usage)
    if isinstance(chunk, dict):
        choices = chunk.get("choices") or []
        choice = choices[0] if choices else None
        delta = choice.get("delta") if isinstance(choice, dict) else None
        finish = choice.get("finish_reason") if isinstance(choice, dict) else None
        raw_delta = delta if isinstance(delta, dict) else {}
    else:
        choices = getattr(chunk, "choices", None) or []
        choice = choices[0] if choices else None
        delta = getattr(choice, "delta", None)
        finish = getattr(choice, "finish_reason", None)
        raw_delta = _model_dump_safe(delta) if delta is not None else {}
    if finish:
        state["finish_reason"] = finish
    content = raw_delta.get("content")
    if isinstance(content, str):
        state["text"].append(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                state["text"].append(part["text"])
    for key in ("reasoning_content", "reasoning"):
        value = raw_delta.get(key)
        if isinstance(value, str) and value:
            state["reasoning"] = state.get("reasoning", "") + value
    _merge_extra(state["extra"], raw_delta,
                 {"content", "tool_calls", "reasoning_content", "reasoning",
                  "role"})
    for call in raw_delta.get("tool_calls") or []:
        entry = state["calls"].setdefault(
            call.get("index", 0),
            {"id": "", "type": "function",
             "function": {"name": "", "arguments": ""}},
        )
        if call.get("id"):
            entry["id"] = call["id"]
        if call.get("type"):
            entry["type"] = call["type"]
        function = call.get("function") or {}
        if function.get("name"):
            entry["function"]["name"] += function["name"]
        if function.get("arguments"):
            entry["function"]["arguments"] += function["arguments"]
        _merge_extra(entry, call, {"index", "id", "type", "function"})
        _merge_extra(entry["function"], function, {"name", "arguments"})


class ModelClient:
    """Chat Completions client with streaming, retries, and usage reporting.

  Attributes:
    on_usage: optional async callable ``(model, input, output, cached)`` the
      pipeline sets to report token usage per call.
    on_error: optional sync or async callable taking one short string,
      invoked for every model call that is retried (transport log).
    time_left: optional callable returning the seconds left on the task
      clock (or ``None``); retry sleeps never outlast it.
    stream: whether requests stream (default :data:`STREAM_ENABLED`).
  """

    def __init__(self, model=None, effort=None, stream=None, stream_resume=None):
        self.model = model or MODEL
        self.effort = effort or EFFORT
        self.stream = STREAM_ENABLED if stream is None else bool(stream)
        self.stream_resume = (
            STREAM_RESUME if stream_resume is None else bool(stream_resume)
        )
        self.on_usage = None
        self.on_error = None
        self.time_left = None
        # Per-read timeout: with streaming this bounds the gap between chunks
        # (the egress proxy's own idle limit is 30 minutes); without streaming
        # it bounds the whole silent wait for a max-effort reply. 1800 s: a
        # max-effort turn can think silently for a quarter hour before its
        # first byte, and 900 s would cut exactly that boundary and force a
        # from-scratch retry on the task budget (deadline safety first).
        # SDK retries stay 0: our own backoff is time_left-aware.
        self._client = openai.AsyncOpenAI(max_retries=0, timeout=1800)
        # 400 remedies, each applied at most once per client:
        self._drop_stream_options = False
        self._use_max_tokens_field = False
        self._drop_reasoning_effort = False
        self._drop_images = False
        self._output_ceiling = None
        self.token_budget = None  # shared spark.budget.TokenBudget
        self.patient = False  # ride out longer outages (set by the pipeline)

    async def _note(self, text):
        """Reports `text` to ``on_error`` when set (sync or async callable)."""
        if self.on_error:
            result = self.on_error(_redact_secrets(text))
            if inspect.isawaitable(result):
                await result

    def _build_request(self, messages, tools, tool_choice, max_tokens):
        """Builds the Chat Completions request body for the current remedies.

    Args:
      messages: OpenAI chat messages (already cache-marked if needed).
      tools: OpenAI tool definitions, or ``None``/empty for a plain turn.
      tool_choice: "auto", "none", or a named choice (only sent with tools).
      max_tokens: Output cap; ``None`` uses :data:`MAX_OUTPUT_TOKENS`.

    Returns:
      The request kwargs dict for ``chat.completions.create``.
    """
        cap = max_tokens or MAX_OUTPUT_TOKENS
        if self._output_ceiling:
            cap = min(cap, self._output_ceiling)
        request = {
            "model": self.model,
            "messages": _strip_images(messages)[0] if self._drop_images else messages,
            "max_completion_tokens": cap,
        }
        if self._use_max_tokens_field:
            # An endpoint that rejected max_completion_tokens gets max_tokens.
            del request["max_completion_tokens"]
            request["max_tokens"] = cap
        if self.effort and not self._drop_reasoning_effort:
            request["reasoning_effort"] = self.effort
        if tools:
            # A plain turn omits tools and tool_choice entirely: several gateways
            # reject a "tools": null body with a 400.
            request["tools"] = tools
            if tool_choice is not None:
                is_claude_model = "claude" in (self.model or "").lower()
                if not (is_claude_model and tool_choice not in ("auto", "none")):
                    request["tool_choice"] = tool_choice
        if self.stream:
            request["stream"] = True
            if not self._drop_stream_options:
                request["stream_options"] = {"include_usage": True}
        return request

    def _maybe_remedy_400(self, err_text):
        """Adjusts one request parameter an endpoint rejected, once each.

    Args:
      err_text: The 400 error message text.

    Returns:
      True when a remedy was applied and the call should be retried.
    """
        lower = err_text.lower()
        if "stream_options" in lower and not self._drop_stream_options:
            self._drop_stream_options = True
            return True
        if not UNSUPPORTED.search(err_text) and self._shrink_output(err_text):
            return True
        if "max_completion_tokens" in lower and not self._use_max_tokens_field:
            self._use_max_tokens_field = True
            return True
        if ("reasoning_effort" in lower or ("reasoning" in lower and "effort" in lower)) and UNSUPPORTED.search(err_text):
            if self.effort in ("max", "xhigh"):
                self.effort = "high"  # the highest level the endpoint supports
                return True
            if not self._drop_reasoning_effort:
                self._drop_reasoning_effort = True
                return True
        if IMAGE_REJECTED.search(err_text) and not self._drop_images:
            self._drop_images = True
            return True
        return False

    def _shrink_output(self, err_text):
        """Lowers the output cap when an endpoint says it is too large."""
        current = self._output_ceiling or MAX_OUTPUT_TOKENS
        exclusive = re.search(r"(\d+)\s*\(exclusive\)", err_text)
        stated = OUTPUT_LIMIT.search(err_text)
        if exclusive:
            new = int(exclusive.group(1)) - 1
        elif stated:
            new = int(next(g for g in stated.groups() if g))
        elif re.search(r"max_?(completion_)?tokens|maxOutputTokens|output tokens",
                       err_text, re.I) and re.search(
                           r"too (large|big|high)|exceed|maximum|greater|less than|range",
                           err_text, re.I):
            new = current // 2
        else:
            return False
        if new >= current or new < MIN_OUTPUT_TOKENS:
            return False
        self._output_ceiling = new
        return True

    def _parse_non_stream(self, response):
        """Turns a non-streamed response object into a :class:`Reply`."""
        choices = getattr(response, "choices", None) or []
        if not choices or getattr(choices[0], "message", None) is None:
            raise EmptyReplyError("the model returned no choices")
        message = choices[0].message
        turn = _model_dump_safe(message)
        return Reply(
            text=getattr(message, "content", None) or "",
            tool_calls=turn.get("tool_calls") or [],
            finish_reason=getattr(choices[0], "finish_reason", None),
            usage=_usage_tuple(getattr(response, "usage", None)),
            turn=turn,
        )

    async def _consume_stream(self, response):
        """Accumulates a streamed response into a :class:`Reply`.

    Args:
      response: The async-iterable stream from ``create``; a non-iterable
        object with ``choices`` (a unit-test fake) is parsed directly.

    Returns:
      The assembled :class:`Reply`.

    Raises:
      EmptyReplyError: The stream carried nothing at all.
      StreamCutError: The stream ended without a finish reason and with no
        tool calls (the reply is incomplete; retry from scratch).
    """
        if hasattr(response, "choices") and not hasattr(response, "__aiter__"):
            return self._parse_non_stream(response)
        state = {"text": [], "calls": {}, "finish_reason": None, "usage": None,
                 "reasoning": "", "extra": {}}
        async for chunk in response:
            _collect_stream_chunk(chunk, state)
        if not state["finish_reason"] and not state["calls"] and not state["text"]:
            raise EmptyReplyError("the model returned an empty stream")
        if not state["finish_reason"] and not state["calls"]:
            raise StreamCutError(
                "stream ended without a finish_reason",
                partial_text="".join(state["text"]),
            )
        text = "".join(state["text"])
        tool_calls = [state["calls"][k] for k in sorted(state["calls"])]
        turn = {"role": "assistant", "content": text}
        if tool_calls:
            turn["tool_calls"] = tool_calls
        if state["reasoning"]:
            turn["reasoning_content"] = state["reasoning"]
        _merge_extra(turn, state["extra"], set())
        _drop_unsigned_thinking(turn)
        return Reply(
            text=text,
            tool_calls=tool_calls,
            finish_reason=state["finish_reason"],
            usage=state["usage"],
            turn=turn,
        )

    async def chat(self, messages, tools=None, *, tool_choice="auto",
                   max_tokens=None, effort=None):
        """Sends one chat completion request and returns a :class:`Reply`.

    Retries rate limits, server errors, dropped connections, empty replies,
    and cut-off streams with backoff; applies a one-time parameter remedy
    when an endpoint rejects a field this client sends. Raises
    :class:`ContextFullError` on a 400 that says the conversation is too
    long (the caller should shorten it and retry), and re-raises any other
    error once the retries are exhausted.

    Args:
      messages: OpenAI chat messages (already cache-marked if needed).
      tools: OpenAI tool definitions, or ``None``/empty for a plain turn.
      tool_choice: "auto", "none", or a named choice (sent only with tools).
      max_tokens: output cap; defaults to :data:`MAX_OUTPUT_TOKENS`.

    Returns:
      The assembled :class:`Reply`.
    """
        waits = iter(RETRY_WAITS)
        remedies_left = 4
        resumes_left = MAX_STREAM_RESUMES
        outage_left = OUTAGE_RETRIES if self.patient else 0
        resume_prefix = ""
        active_messages = messages
        budget = self.token_budget
        while True:
            request = self._build_request(
                active_messages, tools, tool_choice, max_tokens
            )
            if effort and "reasoning_effort" in request:
                request["reasoning_effort"] = effort
            estimate = held = 0
            if budget is not None:
                estimate = _estimate_tokens(request["messages"], tools)
                field = ("max_tokens" if "max_tokens" in request
                         else "max_completion_tokens")
                room = budget.remaining() - estimate
                if room < min(MIN_OUTPUT_TOKENS, request[field]):
                    raise TokenBudgetExhausted(
                        f"token budget spent ({budget.used}/{budget.limit})")
                request[field] = min(request[field], room)
                held = estimate + request[field]
                budget.reserved += held
            try:
                response = await self._client.chat.completions.create(**request)
                reply = (await self._consume_stream(response) if self.stream
                         else self._parse_non_stream(response))
            except asyncio.CancelledError:
                if budget is not None:
                    budget.charge(estimate)
                raise
            except (openai.APIError, EmptyReplyError, StreamCutError) as exc:
                if budget is not None and getattr(exc, "status_code", None) is None:
                    budget.charge(estimate)
                if (isinstance(exc, StreamCutError) and self.stream_resume
                    and resumes_left > 0 and exc.partial_text):
                    resumes_left -= 1
                    resume_prefix += exc.partial_text
                    active_messages = list(messages) + [
                        {"role": "assistant", "content": resume_prefix},
                        {
                            "role": "user",
                            "content": (
                                "Your previous response was cut off mid-stream."
                                " Continue strictly from where you stopped"
                                " without repeating anything above."
                            ),
                        },
                    ]
                    await self._note(
                        f"stream cut with {len(exc.partial_text)} chars; "
                        f"resuming ({MAX_STREAM_RESUMES - resumes_left}/"
                        f"{MAX_STREAM_RESUMES})"
                    )
                    continue
                status = getattr(exc, "status_code", None)
                is_api = isinstance(exc, openai.APIError)
                if (is_api and not self._drop_images
                        and (status == 413 or IMAGE_REJECTED.search(str(exc)))
                        and _strip_images(active_messages)[1]):
                    self._drop_images = True
                    await self._note("model rejected images; continuing text-only")
                    continue
                if (is_api and (status in (400, 413, 422) or (
                        status is None and not isinstance(exc, openai.APIConnectionError)))
                        and (CONTEXT_FULL.search(str(exc)) or status == 413)):
                    raise ContextFullError(str(exc)) from exc
                if (is_api and status in (400, 422)
                    and remedies_left > 0 and self._maybe_remedy_400(str(exc))):
                    remedies_left -= 1
                    await self._note(
                        f"model parameter remedy applied ({str(exc)[:160]})"
                    )
                    continue
                wait = next(waits, None)
                retryable = (
                    isinstance(exc, (EmptyReplyError, StreamCutError))
                    or status is None
                    or status in (408, 409, 429)
                    or status >= 500
                )
                if (wait is None and retryable and outage_left > 0
                        and (status == 429 or (status or 0) >= 500
                             or isinstance(exc, openai.APIConnectionError))):
                    left_now = self.time_left() if self.time_left else None
                    if left_now is not None and left_now > OUTAGE_WAIT * 3:
                        outage_left -= 1
                        wait = OUTAGE_WAIT
                if wait is None or not retryable:
                    raise
                if status == 429:
                    # Tell siblings (concurrent tasks on this host) so their
                    # retries do not pile onto the same storm; adopt theirs.
                    backoff.note_429()
                    wait = max(wait, backoff.suggested_wait())
                left = self.time_left() if self.time_left else None
                if left is not None:
                    # Never sleep past the task deadline: wake just before it ends.
                    wait = min(wait, max(0.1, left - 1))
                await self._note(
                    f"model call failed ({str(exc)[:200]}); retrying in {wait:.0f} s"
                )
                await asyncio.sleep(wait)
                continue
            finally:
                if budget is not None:
                    budget.reserved -= held
            if budget is not None:
                budget.charge(reply.usage[0] + reply.usage[1] if reply.usage
                              else estimate + _estimate_tokens([reply.turn]))
            if resume_prefix:
                combined = resume_prefix + (reply.text or "")
                reply.text = combined
                if isinstance(reply.turn, dict):
                    reply.turn["content"] = combined
            if reply.usage and self.on_usage:
                result = self.on_usage(self.model, *reply.usage)
                if inspect.isawaitable(result):
                    await result
            return reply


def make_client():
    """Constructs the model client used by the pipeline (test seam)."""
    return ModelClient()
