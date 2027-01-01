"""Conversation state for one model role.

Owns the message list and every transformation applied to it:
- middle-clipping of long tool results (``clip``),
- token estimation (``estimate_prompt_tokens``) for proactive compaction
  before hitting an HTTP 400 context overflow,
- two-stage ``compact()``: truncates older tool outputs while protecting
  unread tool results and the most recent ``KEEP_RECENT_RESULTS``, then
  optionally summarizes older turns into working notes (never modifying
  assistant thinking blocks),
- backward-compatible ``shorten()`` for synchronous fallback,
- Claude prompt-cache marks on the system prompt and newest message
  (``marked``); other providers cache prefixes automatically.
"""

import asyncio
import json
import os

import taskbridge

RESULT_CHARS = 20_000
CUT_KEEP = 1000
UNREAD_KEEP = 600
KEEP_RECENT_RESULTS = 12
def resolve_compact_threshold(model_name=None):
    """Single source of truth for proactive/reactive compaction threshold."""
    env_val = os.environ.get("SPARK_COMPACT_AT_TOKENS") or os.environ.get("SPARK_COMPACT_TOKENS")
    if env_val:
        try:
            return max(1, int(env_val))
        except ValueError:
            pass
    name = (model_name if model_name is not None else os.environ.get("MODEL_NAME", "")).lower()
    big = any(m in name for m in ("gemini-4", "helium", "argon", "carbon", "neon", "hydrogen"))
    if "gpt-oss" in name:
        return 80000  # 131,072-token window
    return 400000 if big else 150000


def quick_chat(client, messages, tools=None, **kwargs):
    """A bounded call (summary, wrap-up) at a moderate reasoning effort."""
    from . import llm  # late import: llm imports this module
    if (isinstance(client, llm.ModelClient)
            and client.effort in ("max", "xhigh", "high")):
        kwargs["effort"] = "medium"
    return client.chat(messages, tools, **kwargs)


COMPACT_AT_TOKENS = resolve_compact_threshold()
MAX_NUDGES = 3

SUMMARY_PROMPT = (
    "The conversation is getting long, so earlier turns will be removed. "
    "Write concise, exact engineering notes so you can continue without them: "
    "(1) required deliverable paths and formats, (2) verified project facts "
    "with units and drawing revisions, (3) every file you created or modified "
    "and its current state, (4) hard safety/code constraints passed or failed, "
    "and (5) remaining work. Never invent numbers."
)


def clip(text, limit=None):
    """Truncates ``text`` in the middle if it exceeds ``limit`` characters."""
    cap = RESULT_CHARS if limit is None else limit
    if len(text) <= cap:
        return text
    half = cap // 2
    return (
        f"{text[:half]}\n[... {len(text) - cap} characters cut"
        f" ...]\n{text[-half:]}"
    )


def _message_chars(message):
    content = message.get("content")
    total = 0
    if isinstance(content, str):
        total += len(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict):
                if part.get("type") in ("image_url", "input_image"):
                    total += 6400  # ~1,600 tokens per high-detail image block
                else:
                    total += len(str(part.get("text") or ""))
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str):
        total += len(reasoning)
    tool_calls = message.get("tool_calls")
    if tool_calls:
        try:
            total += len(json.dumps(tool_calls, default=str))
        except Exception:  # pylint: disable=broad-exception-caught
            total += 200
    return total


def reasoning_chars(message):
    """Size of provider reasoning blocks replayed with an assistant turn."""
    fields = message.get("provider_specific_fields")
    blocks = message.get("thinking_blocks") or (
        fields.get("thinking_blocks") if isinstance(fields, dict) else None)
    blocks = blocks or message.get("reasoning_details")
    if not blocks:
        return 0
    return len(json.dumps(blocks, default=str))


class Context:
    """One role's conversation: a message list plus its transformations."""

    def __init__(self, system, user):
        self.messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        self.last_prompt_tokens = 0
        self.token_share = 0.0  # share of the token budget left at wrap-up
        self.completed = ""  # last answer given without tool calls
        self._retry_summary_at = 0
        self.finish_guard = None  # async () -> text that sends the role back
        self.guard_left = 2
        self.read_only = False  # refuse tool calls that change files
        self.on_tool = None  # (name, args, result) observer for each call
        self.pinned = None  # () -> harness-held facts kept through compaction

    def with_pinned(self, notes):
        """Appends the harness-held facts to model-written notes."""
        try:
            extra = self.pinned() if self.pinned else ""
        except Exception:  # pylint: disable=broad-exception-caught
            extra = ""
        return (notes + "\n\n## State held by the harness\n" + clip(extra, 8000)
                if extra else notes)

    def add(self, message):
        """Appends a raw message dict (assistant turn or user nudge)."""
        self.messages.append(message)

    def limit_images(self, keep=8, limit=16):
        """Drops the oldest images once more than ``limit`` are in context.

        Trimming in batches keeps the prompt prefix stable between trims.
        """
        def is_image(part):
            return isinstance(part, dict) and part.get("type") in ("image_url", "input_image")

        total = sum(is_image(p) for m in self.messages
                    if isinstance(m.get("content"), list) for p in m["content"])
        if total <= limit:
            return 0
        drop = remaining = total - keep
        note = {"type": "text", "text": "[older image removed; inspect it again if needed]"}
        for idx, message in enumerate(self.messages):
            content = message.get("content")
            if remaining <= 0:
                break
            if not isinstance(content, list):
                continue
            parts = []
            for part in content:
                if remaining > 0 and is_image(part):
                    parts.append(dict(note))
                    remaining -= 1
                else:
                    parts.append(part)
            self.messages[idx] = {**message, "content": parts}
        return drop

    def add_tool(self, call_id, content):
        """Appends a tool result for the given tool-call id."""
        self.messages.append(
            {"role": "tool", "tool_call_id": call_id, "content": content}
        )

    def last_is(self, message):
        """Whether ``message`` is already the newest message (nudge guard)."""
        return self.messages[-1:] == [message]

    def estimate_prompt_tokens(self):
        """UTF-8-aware token estimate (~4 ASCII chars/tok, ~2 non-ASCII chars/tok)."""
        total = 0
        for m in self.messages:
            chars = _message_chars(m)
            content = m.get("content")
            non_ascii = 0
            if isinstance(content, str):
                non_ascii = sum(1 for ch in content if ord(ch) > 127)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") not in ("image_url", "input_image"):
                        txt = str(part.get("text") or "")
                        non_ascii += sum(1 for ch in txt if ord(ch) > 127)
            total += chars + non_ascii  # non-ASCII/Arabic counts ~2x ASCII weight
        return total // 4

    def unread(self):
        """Returns tool result messages appended after the last assistant turn."""
        last = max(
            (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
            default=0,
        )
        return [m for m in self.messages[last:] if m["role"] == "tool"]

    def marked(self, claude=None):
        """Returns the messages to send, cache-marked for Claude models."""
        from . import llm  # late import: keeps model lookup dynamic
        use_cache = llm.is_claude() if claude is None else claude
        if not use_cache:
            return self.messages
        out = list(self.messages)
        for i in {i for i in (0, len(out) - 1) if 0 <= i < len(out)}:
            message, content = out[i], out[i].get("content")
            if isinstance(content, str) and content:
                out[i] = {
                    **message,
                    "content": [{
                        "type": "text",
                        "text": content,
                        "cache_control": {"type": "ephemeral"},
                    }],
                }
            elif isinstance(content, list) and any(
                    isinstance(p, dict) and p.get("type") == "text"
                    for p in content):
                # Gateways honor the mark on a content block, not on the
                # message that holds an image.
                at = max(n for n, p in enumerate(content)
                         if isinstance(p, dict) and p.get("type") == "text")
                parts = list(content)
                parts[at] = {**parts[at], "cache_control": {"type": "ephemeral"}}
                out[i] = {**message, "content": parts}
            else:
                out[i] = {**message, "cache_control": {"type": "ephemeral"}}
        return out

    def sanitize(self, deep=False):
        """Removes what endpoints most often reject in a long conversation."""
        self.limit_images(keep=0, limit=0)
        for idx, message in enumerate(self.messages):
            content = message.get("content")
            if isinstance(content, list):
                text = "\n".join(str(p.get("text") or "") for p in content
                                 if isinstance(p, dict))
                self.messages[idx] = {**message, "content": text or "(empty)"}
            elif message.get("role") == "tool" and not content:
                self.messages[idx] = {**message, "content": "(no output)"}
        if deep:
            # Keep only plain turns; a malformed provider field cannot survive.
            last = max((n for n, m in enumerate(self.messages)
                        if m.get("role") == "assistant"), default=-1)
            for idx, message in enumerate(self.messages):
                if message.get("role") == "assistant" and idx != last:
                    self.messages[idx] = {
                        k: v for k, v in message.items()
                        if k in ("role", "content", "tool_calls")}
            self.shorten()

    def shorten(self, keep_recent=0):
        """Truncates older long tool results to ``CUT_KEEP``.

    Assistant turns are never touched so Claude thinking blocks stay valid.
    Unread tool results (after the last assistant turn) are protected unless
    no older tool results remain.
    """
        unread_ids = {id(m) for m in self.unread()}
        all_long = [
            n
            for n, m in enumerate(self.messages)
            if m["role"] == "tool" and len(m["content"]) > 2 * CUT_KEEP
        ]
        candidates = [n for n in all_long if id(self.messages[n]) not in unread_ids]
        if keep_recent > 0 and len(candidates) > keep_recent:
            candidates = candidates[:-keep_recent]
        if not candidates:
            # Last resort: shorten unread tool results to keep making progress.
            candidates = all_long
        if not candidates:
            # Strip older multimodal image blocks to free context before failing.
            stripped = False
            cutoff = max(0, len(self.messages) - max(2, keep_recent))
            for idx in range(cutoff):
                content = self.messages[idx].get("content")
                if isinstance(content, list):
                    new_parts = []
                    changed = False
                    for part in content:
                        if isinstance(part, dict) and part.get("type") in ("image_url", "input_image"):
                            new_parts.append({"type": "text", "text": "[older image removed during context trimming]"})
                            changed = True
                        else:
                            new_parts.append(part)
                    if changed:
                        self.messages[idx] = {**self.messages[idx], "content": new_parts}
                        stripped = True
            return stripped
        cut = candidates[: max(1, len(candidates) // 2)]
        for n in cut:
            self.messages[n]["content"] = (
                self.messages[n]["content"][:CUT_KEEP]
                + "\n[... cut to save context; run the tool again if needed]"
            )
        return True

    async def compact(self, client=None, force=False, threshold=None,
                      log=None):
        """Proactively or reactively compacts the conversation.

    Stage 1: trims old tool outputs outside ``KEEP_RECENT_RESULTS`` and
    outside unread tool results. Stage 2 (when ``client`` is supplied and
    still over threshold): asks the model to write working notes and replaces
    older turns cleanly without breaking tool-call/result pairing.
    """
        limit = COMPACT_AT_TOKENS if threshold is None else threshold
        est = max(self.estimate_prompt_tokens(),
                  self.last_prompt_tokens if force else 0)
        if not force and est < max(limit, self._retry_summary_at):
            return False
        unread_ids = {id(m) for m in self.unread()}
        tool_rows = [
            (n, m) for n, m in enumerate(self.messages) if m["role"] == "tool"
        ]
        pool = tool_rows if force else tool_rows[:-KEEP_RECENT_RESULTS]
        cuts = 0
        for _, msg in pool:
            if id(msg) in unread_ids:
                continue
            content = msg.get("content") or ""
            if len(content) > 600:
                msg["content"] = (
                    content[:400]
                    + "\n[... cut to save context; run the tool again if needed]"
                )
                cuts += 1
        if cuts and log:
            await log(f"context: trimmed {cuts} old tool result(s)")
        est = self.estimate_prompt_tokens()
        if cuts and (not force or est < limit):
            self.last_prompt_tokens = est
            return True
        if client is not None and len(self.messages) >= 12:
            cut = len(self.messages) - 6
            # Never leave orphaned tool results at the start of the kept suffix.
            while cut > 3 and self.messages[cut]["role"] == "tool":
                cut -= 1
            if cut >= 10:
                try:
                    notes = await asyncio.wait_for(
                        quick_chat(
                            client,
                            self.messages[:cut] + [{"role": "user", "content": SUMMARY_PROMPT}],
                            None,
                            max_tokens=8000,
                        ),
                        300,
                    )
                    summary_text = (notes.text or "").strip()
                    if summary_text:
                        self.messages = (
                            self.messages[:2]
                            + [{
                                "role": "user",
                                "content": (
                                    "Working notes from earlier turns (summarized to "
                                    "save context):\n" + self.with_pinned(summary_text)
                                ),
                            }]
                            + self.messages[cut:]
                        )
                        self.last_prompt_tokens = self.estimate_prompt_tokens()
                        if log:
                            await log(f"context: summarized {cut - 2} earlier message(s)")
                        return True
                except taskbridge.Cancelled:
                    raise
                except Exception as exc:  # pylint: disable=broad-exception-caught
                    if log:
                        await log(f"context: summary skipped ({type(exc).__name__})")
                # Back off so a failing summary is not paid for every turn.
                self._retry_summary_at = est + max(1, limit // 5)
        if force:
            return self.shorten(keep_recent=0)
        return bool(cuts)
