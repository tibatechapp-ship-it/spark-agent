"""Conversation state for one model role.

Owns the message list and every transformation applied to it:

- middle-clipping of long tool results (``clip``),
- progressive shortening of older tool results when the context is full
  (``shorten``), which keeps Claude thinking blocks intact,
- Claude prompt-cache marks on the system prompt and newest message
  (``marked``); other providers cache prefixes automatically.

The pipeline appends raw turns from :class:`spark.llm.Reply` and tool
results, and reads ``messages`` (or ``marked()``) for each API call.
"""

RESULT_CHARS = 20_000  # a longer tool result loses its middle
CUT_KEEP = 1000  # characters a tool result keeps once the context is full
MAX_NUDGES = 3  # times in a row an empty or cut-off reply gets a "continue"


def clip(text):
    """Truncates `text` in the middle if it exceeds :data:`RESULT_CHARS`.

  Args:
    text: Tool output string to clip.

  Returns:
    The original string if within the limit, else head and tail joined by a
    note of how many characters were cut.
  """
    if len(text) <= RESULT_CHARS:
        return text
    half = RESULT_CHARS // 2
    return (
        f"{text[:half]}\n[... {len(text) - RESULT_CHARS} characters cut"
        f" ...]\n{text[-half:]}"
    )


class Context:
    """One role's conversation: a message list plus its transformations."""

    def __init__(self, system, user):
        self.messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    def add(self, message):
        """Appends a raw message dict (assistant turn or user nudge)."""
        self.messages.append(message)

    def add_tool(self, call_id, content):
        """Appends a tool result for the given tool-call id."""
        self.messages.append(
            {"role": "tool", "tool_call_id": call_id, "content": content}
        )

    def last_is(self, message):
        """Whether `message` is already the newest message (nudge guard)."""
        return self.messages[-1:] == [message]

    def marked(self, claude=None):
        """Returns the messages to send, cache-marked for Claude models.

    Marks the system prompt and the newest message with
    ``cache_control: ephemeral`` (2 of Claude's 4 breakpoints) so each turn
    reads the prior conversation from cache. Other models get the list as
    is. An empty conversation is returned unchanged (nothing to mark), and
    a single-message conversation marks that one message once.

    Args:
      claude: override for the Claude detection (defaults to the model name
        known at import time).
    """
        from . import llm  # late import: llm reads env at import time

        if not (llm.CACHE_MARK if claude is None else claude):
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
            else:
                out[i] = {**message, "cache_control": {"type": "ephemeral"}}
        return out

    def shorten(self):
        """Truncates the older half of long tool results to :data:`CUT_KEEP`.

    Repeated calls truncate progressively newer results. Assistant turns are
    never touched: Claude's thinking blocks are self-contained and Claude
    rejects tool loops if the latest assistant turn loses its thinking block.

    Returns:
      Whether any tool result was truncated (``False``: nothing left to cut).
    """
        long = [
            n
            for n, m in enumerate(self.messages)
            if m["role"] == "tool" and len(m["content"]) > 2 * CUT_KEEP
        ]
        if not long:
            return False
        cut = long[: max(1, len(long) // 2)]
        for n in cut:
            self.messages[n]["content"] = (
                self.messages[n]["content"][:CUT_KEEP]
                + "\n[... cut to save context; run the tool again if needed]"
            )
        return True
