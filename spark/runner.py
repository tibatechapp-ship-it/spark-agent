"""The SPARK model loop: one role's tool-calling conversation.

:func:`run_role` drives the conversation until the model answers without
tool calls, wrapping up on the time budget (:mod:`spark.budget`) so the
role always produces its answer before the deadline. Long conversations
compact in two tiers (:func:`_compact`); every degradation point logs a
one-line note, plus a full traceback when ``SPARK_DEBUG=1``.
"""

import asyncio
import inspect
import json
import os
import traceback

import taskbridge

from . import context, guards, llm
from .budget import WRAP_UP, WRAP_UP_SEC, TokenBudgetExhausted
from .tools import run_tool

# Development aid: log full tracebacks at every degradation point so a
# swallowed exception is never invisible while debugging. Production runs
# keep the one-line note (the traceback can be large next to the budget).
DEBUG = os.environ.get("SPARK_DEBUG", "") not in ("", "0", "false", "no")
# Prompt tokens at which the worker's conversation is compacted
# proactively (old results truncated, then the oldest exchanges
# summarized) instead of waiting for a context-overflow 400 to shred it.
# The Gemini 4 family shares a 1M-token window, so it compacts later.
# Unified with spark.context.COMPACT_AT_TOKENS so proactive and reactive
# compaction never disagree about the model's window threshold.
COMPACT_TOKENS = context.resolve_compact_threshold(llm.MODEL)
PARALLEL_SAFE_TOOLS = frozenset({
    "read_file", "read_document", "inspect_visual", "solve_engineering",
    "check_units", "list_engineering_tools", "sim_error_metrics",
    "check_aabb_clash", "record_fact", "check_constraint",
})
COMPACT_MIN_MESSAGES = 24  # a shorter conversation is never summarized
COMPACT_KEEP_RECENT = 12  # newest messages always kept verbatim
MAX_RECOVERIES = 2  # cleaned-up retries after a rejected model call


def _resolve_loop_limit():
    raw = os.environ.get("SPARK_LOOP_LIMIT", "")
    if not raw:
        return 3
    try:
        value = int(raw)
    except ValueError:
        return 3
    return max(2, value)


LOOP_LIMIT = _resolve_loop_limit()


def _loop_call_key(fn):
    """Canonicalizes a tool call into a stable key for loop detection."""
    name = str(fn.get("name") or "")
    raw = fn.get("arguments")
    if isinstance(raw, (dict, list)):
        return (name, json.dumps(raw, sort_keys=True, separators=(",", ":")))
    text = str(raw or "").strip()
    if text:
        try:
            parsed = json.loads(text)
            if isinstance(parsed, (dict, list)):
                return (name, json.dumps(parsed, sort_keys=True, separators=(",", ":")))
        except (TypeError, ValueError):
            pass
    return (name, text)


def _is_tool_failure(content):
    """Returns True when a tool result string indicates a tool failure."""
    text = str(content or "")
    if text.startswith("error:"):
        return True
    if text.startswith("exit code "):
        first = text.splitlines()[0].strip()
        return first != "exit code 0"
    return text.startswith((
        "check_aabb_clash error:",
        "sim_error_metrics error:",
        "inspect_visual failed",
        "inspect_visual error:",
    ))


async def _safe_log(session, text):
    """Logs `text`, ignoring transport failures so no stage is lost."""
    try:
        await session.log(text)
    except Exception:  # pylint: disable=broad-exception-caught
        return  # logging must never break a stage


def _exc_note(where, exc):
    """Renders `where` with the caught exception for the run log.

  Args:
    where: Short human-readable location, e.g. ``"plan: failed"``.
    exc: The exception (call from inside its ``except`` block).

  Returns:
    The log line: the location with the exception type and message,
    plus the full traceback when :data:`DEBUG` (``SPARK_DEBUG=1``) is
    enabled, so every degradation point can be diagnosed without
    guessing which ``except Exception`` swallowed the failure.
  """
    note = f"{where} ({type(exc).__name__}: {exc})"
    if DEBUG:
        note += "\n" + traceback.format_exc()
    return llm._redact_secrets(note)  # pylint: disable=protected-access


def _hidden_tokens(messages):
    """Estimated size of replayed reasoning the visible estimate misses."""
    return sum(context.reasoning_chars(m) for m in messages) // 4


async def _notes_in_place(session, client, messages, tools):
    """Asks for notes inside the live conversation, reasoning included.

    The flattened transcript cannot carry Claude's thinking blocks, where a
    max-effort model often keeps the facts it gathered.
    """
    ask = list(messages) + [{"role": "user", "content": context.SUMMARY_PROMPT
                             + " Reply with the notes only; call no tool."}]
    try:
        reply = await asyncio.wait_for(
            context.quick_chat(client, ask, tools, tool_choice="none",
                               max_tokens=16000), 600)
    except (taskbridge.Cancelled, TokenBudgetExhausted):
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        await _safe_log(session, _exc_note("context: in-place notes failed", exc))
        return ""
    return (reply.text or "").strip()


async def _compact(session, client, ctx, tools=None, need=0):
    """Compacts a long conversation in two tiers, preserving pairing.

  Tier 1 truncates the older half of long tool results
  (:meth:`spark.context.Context.shorten`). Tier 2 replaces the oldest
  complete exchanges (everything between the initial user message and a
  user-message boundary that keeps :data:`COMPACT_KEEP_RECENT` newest
  messages) with a model-written summary, so assistant turns never lose
  their tool results and nothing the continuation needs is dropped
  silently.

  Args:
    session: Active ``taskbridge.Session`` (logging only).
    client: :class:`spark.llm.ModelClient` for the summary call.
    ctx: The :class:`spark.context.Context` to compact, in place.

  Returns:
    Whether any compaction happened.
  """
    before = ctx.estimate_prompt_tokens() if need else 0
    trimmed = False
    if ctx.shorten():  # tier 1: truncate old long tool results
        await _safe_log(session, "context: truncated old tool results")
        if not need:
            return True
        trimmed = True
        while before - ctx.estimate_prompt_tokens() < need:
            if not _has_old_results(ctx) or not ctx.shorten():
                break
        if before - ctx.estimate_prompt_tokens() >= need:
            return True
    done = await _summarize(session, client, ctx, tools)
    return done or trimmed


async def _bounded(coro, room):
    """Runs a compaction step within `room` seconds (None: unbounded)."""
    if room is None:
        return await coro
    try:
        return await asyncio.wait_for(coro, max(0.0, room))
    except asyncio.TimeoutError:
        return False


def _has_old_results(ctx):
    unread = {id(m) for m in ctx.unread()}
    return any(m.get("role") == "tool" and id(m) not in unread
               and len(m.get("content") or "") > 2 * context.CUT_KEEP
               for m in ctx.messages)


async def _summarize(session, client, ctx, tools=None):
    """Tier 2 of :func:`_compact`: replaces old exchanges with notes."""
    messages = ctx.messages
    if len(messages) < COMPACT_MIN_MESSAGES:
        return False
    # Tier 2: find the newest user-message boundary that still leaves the
    # recent tail verbatim; everything between the kept head (system prompt
    # and the original task instruction) and that boundary becomes the
    # summary. messages[:2] always survive verbatim so the instruction the
    # deliverable paths were copied from is never lost to compaction.
    cutoff = None
    for i in range(len(messages) - COMPACT_KEEP_RECENT, 2, -1):
        if messages[i].get("role") == "user":
            cutoff = i
            break
    if cutoff is None or cutoff - 2 < 8:
        # A plain tool loop has no user turns: cut before an assistant turn,
        # which keeps every tool call paired with its results.
        for i in range(len(messages) - COMPACT_KEEP_RECENT, 2, -1):
            if messages[i].get("role") == "assistant":
                cutoff = i
                break
    if cutoff is None:
        return False
    block = messages[2:cutoff]
    if len(block) < 8:
        return False
    summary = ""
    if tools and isinstance(client, llm.ModelClient):
        try:
            summary = await _notes_in_place(
                session, client, messages[:cutoff], tools)
        except TokenBudgetExhausted:
            return False
    if summary:
        _replace_with_notes(messages, cutoff, ctx.with_pinned(summary))
        await _safe_log(
            session, f"context: compacted {len(block)} messages into notes")
        return True
    lines = []
    for m in block:
        content = m.get("content")
        if isinstance(content, list):
            content = " ".join(
                str(p.get("text", "")) for p in content if isinstance(p, dict)
            )
        lines.append(f"{m.get('role', '?')}: {str(content)[:2000]}")
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            lines.append(f"call {fn.get('name')}: {str(fn.get('arguments'))[:400]}")
    history = "\n".join(lines)
    if len(history) > 60000:
        history = history[:15000] + "\n[...]\n" + history[-45000:]
    prompt = (
        "Summarize the engineering work so far for an engineer continuing"
        " the same task in the same container. Keep, as compact bullets:"
        " every deliverable path written and its current state; every key"
        " number with its unit and the file it came from; decisions taken"
        " and why; standards, revisions, and versions in play; open"
        " problems and what was being tried when the history was trimmed."
        " Lose no fact the continuation needs.\n\n"
        + history
    )
    try:
        reply = await asyncio.wait_for(
            context.quick_chat(client, [{"role": "user", "content": prompt}], None),
            300 if isinstance(client, llm.ModelClient) else 180,
        )
    except taskbridge.Cancelled:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        await _safe_log(
            session, _exc_note("context: summary failed", exc)
        )
        return False
    summary = (reply.text or "").strip()
    if not summary:
        return False
    _replace_with_notes(messages, cutoff, ctx.with_pinned(summary))
    await _safe_log(
        session, f"context: compacted {len(block)} messages into notes"
    )
    return True


def _replace_with_notes(messages, cutoff, summary):
    messages[2:cutoff] = [{
        "role": "user",
        "content": (
            "## Notes from earlier work (the full history was compacted;"
            " these notes are authoritative for everything below)\n"
            + summary
        ),
    }]


def _recoverable(client, exc):
    """Whether a failed model call may succeed on a cleaned conversation."""
    if not isinstance(client, llm.ModelClient):
        return False
    status = getattr(exc, "status_code", None)
    if status in (401, 403, 404):
        return False
    if status is not None:
        return status in (400, 413, 422)
    # Connection outages already had their retries.
    return not isinstance(exc, llm.openai.APIConnectionError)


async def _safe_tool(session, fn, *args, **kwargs):
    """Runs one tool; an unexpected failure becomes that call's result."""
    try:
        return await run_tool(session, fn, *args, **kwargs)
    except taskbridge.Cancelled:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        await _safe_log(session, _exc_note(f"tool {fn.get('name')}: failed", exc))
        return f"error: {type(exc).__name__}: {exc}"


async def _role_tool(session, ctx, fn, *args, **kwargs):
    """Runs one tool under the role's write policy and reports the call."""
    observer = getattr(ctx, "on_tool", None)
    locked = getattr(ctx, "read_only", False)
    if not locked and observer is None:
        return await _safe_tool(session, fn, *args, **kwargs)
    name, call = fn.get("name"), guards.call_args(fn)
    refusal = guards.read_only_refusal(name, call) if locked else None
    if refusal:
        fn["arguments"] = json.dumps(call)
        await _safe_log(session, f"read-only: {refusal[:120]}")
        return refusal
    result = await _safe_tool(session, fn, *args, **kwargs)
    if observer is not None:
        try:
            observer(name, call, result)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            await _safe_log(session, _exc_note("guard: observer failed", exc))
    return result


def _fallback(ctx, best, head, final, chatter_ok):
    """Best answer available when a role ends without a closing reply."""
    done = head or getattr(ctx, "completed", "")
    if done:
        return done
    return best if chatter_ok or final else ""


async def run_role(session, client, ctx, tools, until, final=False,
                   mcp_map=None, ledger=None, state=None, mcp_catalog=None,
                   constraint_ledger=None, heartbeat=None):
    """Runs the tool-calling loop on `ctx` until the model answers.

  Prompts the model to wrap up once fewer than `until` seconds remain on
  the task clock; a wrap-up call gets at most :data:`WRAP_UP_SEC`. When
  `final` is True, records every non-empty response in
  ``session.final_message``. When the context window overflows and
  nothing can be shortened anymore, returns the best answer so far
  instead of raising.

  Args:
    session: Active ``taskbridge.Session``.
    client: :class:`spark.llm.ModelClient`.
    ctx: :class:`spark.context.Context` with the role's conversation.
    tools: OpenAI tool definitions for this role.
    until: Remaining-seconds threshold at which this step wraps up.
    final: Whether responses update ``session.final_message``.
    mcp_map: Optional mapping of exposed MCP tool name to ``(server,
      tool_dict)``; passed through to :func:`run_tool`.
    ledger: Optional :class:`spark.ledger.FactLedger` that receives
      ``record_fact`` calls; passed through to :func:`run_tool`.
    state: Optional run-state dict receiving evidence (files written,
      computations solved); passed through to :func:`run_tool`.
    mcp_catalog: Optional full MCP catalog; passed through to
      :func:`run_tool` for the ``mcp_find`` fallback.
    heartbeat: Optional zero-arg callable checked after each tool batch;
      when it returns text, that text is injected as a user message so
      the model sees it before its next turn (used to keep deliverables
      landing on disk).

  Returns:
    The role's final text response (possibly empty; a best-effort answer
    rather than an error when the context cannot be shortened).
  """
    nudges, head, best, compacted_at = 0, "", "", 0
    held = ""  # the answer an advisory reminder interrupted
    fail_streaks = {}
    recoveries, calm = 0, False
    budget = getattr(client, "token_budget", None)
    if not hasattr(budget, "reached"):
        budget = None
    # Only the verifier (state without a final message) discards chatter:
    # a remark made beside a tool call is no review finding.
    chatter_ok = final or state is None
    if isinstance(state, dict):
        state["wrap_at"] = until

    def fallback():
        return _fallback(ctx, best, head, final, chatter_ok)

    while True:
        left = session.time_left()  # None when the task has no time limit
        wrap_up = left is not None and left < until
        if budget is not None and budget.reached(getattr(ctx, "token_share", 0.0)):
            if not wrap_up and not ctx.last_is(WRAP_UP):
                await _safe_log(session, f"budget: {budget.used} tokens used; wrapping up")
            wrap_up = True
        if wrap_up and not ctx.last_is(WRAP_UP):  # asked once, also on a retry
            ctx.add(dict(WRAP_UP))
        # A call still running when the wrap-up starts is stopped; the wrap-up
        # call itself gets at most WRAP_UP_SEC and stops at the time limit.
        if left is None:
            timeout = WRAP_UP_SEC if wrap_up else None
        elif wrap_up:
            timeout = min(WRAP_UP_SEC, left)
        else:
            timeout = max(1.0, left - until)
        if not wrap_up and hasattr(ctx, "compact"):
            try:
                async def _ctx_log(msg):
                    await _safe_log(session, msg)
                if await _bounded(
                        ctx.compact(client=client, force=False, log=_ctx_log),
                        timeout):
                    compacted_at = ctx.estimate_prompt_tokens()
            except taskbridge.Cancelled:
                raise
            except Exception as exc:  # pylint: disable=broad-exception-caught
                await _safe_log(session, _exc_note("context: compact failed", exc))
                now = session.time_left()
                if now is not None:
                    if now < until:
                        continue  # compaction used the rest of the step
                    timeout = max(1.0, now - until)
        try:
            sent_estimate = ctx.estimate_prompt_tokens()
            call = (context.quick_chat(client, ctx.marked(), tools, tool_choice="none")
                    if wrap_up else
                    context.quick_chat(client, ctx.marked(), tools, tool_choice="auto")
                    if calm else
                    client.chat(ctx.marked(), tools, tool_choice="auto"))
            reply = await asyncio.wait_for(call, timeout)
        except asyncio.TimeoutError:
            if wrap_up:
                return fallback()
            continue
        except TokenBudgetExhausted as exc:
            await _safe_log(session, f"budget: {exc}")
            return fallback()
        except llm.ContextFullError:
            if ctx.shorten():
                continue
            now = session.time_left()
            room = None if now is None else now - (0 if wrap_up else until)
            if await _bounded(_compact(session, client, ctx), room):
                compacted_at = ctx.estimate_prompt_tokens()
                continue
            return fallback()  # nothing left to shorten: answer so far
        except taskbridge.Cancelled:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            if recoveries >= MAX_RECOVERIES or not _recoverable(client, exc):
                raise
            recoveries += 1
            await _safe_log(session, _exc_note(
                f"model: recovering ({recoveries}/{MAX_RECOVERIES})", exc))
            ctx.sanitize(deep=recoveries > 1)
            calm = True
            continue
        text = head + reply.text
        if text:
            best = text
        if final and text and not (
                reply.tool_calls and getattr(ctx, "completed", "")):
            session.final_message = text
        turn = reply.turn
        cut = reply.finish_reason == "length"
        if wrap_up or not reply.tool_calls:
            turn.pop("tool_calls", None)  # calls made at the wrap-up are not run
            if reply.text:
                ctx.add(turn)  # a fix round continues from this answer
            guard = getattr(ctx, "finish_guard", None)
            if (guard is not None and not wrap_up and not cut and reply.text
                    and ctx.guard_left > 0):
                try:
                    objection = await guard(text)
                except taskbridge.Cancelled:
                    raise
                except Exception:  # pylint: disable=broad-exception-caught
                    objection = None
                if objection:
                    if isinstance(objection, guards.Reminder):
                        held = held or text
                        ctx.completed = held
                    ctx.guard_left -= 1
                    await _safe_log(session, f"guard: {objection[:120]}")
                    ctx.add({"role": "user", "content": objection})
                    nudges, head = 0, ""
                    continue
            if wrap_up or (reply.text and not cut) or nudges == context.MAX_NUDGES:
                if held and text and len(text) < len(held) / 2:
                    # A one-line answer to the reminder must not replace
                    # the summary the judge reads.
                    text = held + "\n\n" + text
                elif held and not text:
                    return held
                if text:
                    ctx.completed = text
                    if final:
                        session.final_message = text
                    return text
                if wrap_up or (final and getattr(ctx, "completed", "")):
                    return fallback()
                return text
            nudges, head = nudges + 1, text
            note = ("Your reply was cut off; continue where it stopped."
                    if cut else "Continue, and finish with your answer.")
            if cut and not reply.text and isinstance(client, llm.ModelClient):
                # All output went to reasoning: repeating the same request
                # would burn the same budget again.
                calm = True
                note = ("You ran out of output before acting. Take the next"
                        " concrete step now with a tool call, in smaller"
                        " pieces, and keep intermediate work in files.")
            ctx.add({"role": "user", "content": note})
            continue
        nudges, head, calm = 0, "", False
        ctx.add(turn)
        calls = turn["tool_calls"]
        for call in calls:
            fn = call["function"]
            await _safe_log(
                session, f"{fn['name']} {str(fn['arguments'] or '')[:200]}"
            )
        if len(calls) > 1 and all(
            c["function"]["name"] in PARALLEL_SAFE_TOOLS for c in calls
        ):
            results = await asyncio.gather(*[
                _role_tool(
                    session, ctx, c["function"], mcp_map, ledger, state, mcp_catalog,
                    constraint_ledger=constraint_ledger,
                )
                for c in calls
            ])
        else:
            results = []
            for call in calls:
                results.append(await _role_tool(
                    session, ctx, call["function"], mcp_map, ledger, state, mcp_catalog,
                    constraint_ledger=constraint_ledger,
                ))
        stuck_call = None
        for call, content in zip(calls, results):
            ctx.add_tool(call["id"], content)
            fn = call["function"]
            key = _loop_call_key(fn)
            if _is_tool_failure(content):
                count = fail_streaks.get(key, 0) + 1
                fail_streaks[key] = count
                if count >= LOOP_LIMIT and stuck_call is None:
                    stuck_call = key
                    fail_streaks[key] = 0
            else:
                fail_streaks.pop(key, None)
        if left is not None:
            ctx.messages[-1]["content"] += (
                f"\n[{int(max(0.0, session.time_left() - until) // 60)} minutes"
                " left for this step]"
            )
        if stuck_call is not None and not wrap_up:
            name, raw_args = stuck_call
            await _safe_log(session, f"loop: pivot nudge for {name}")
            ctx.add({
                "role": "user",
                "content": (
                    f"You repeated the exact same failing call `{name}` "
                    f"({raw_args[:120]}) {LOOP_LIMIT} times. "
                    "Do not retry it unchanged — inspect the error output, "
                    "check inputs/paths, or switch to a different approach."
                ),
            })
        if state is not None and state.get("pending_images"):
            pending = state.pop("pending_images")
            labels = ", ".join(p["label"] for p in pending)
            parts = [{"type": "text", "text": f"Attached visual inspection image(s): {labels}. Inspect dimensions, callouts, schedules, and clashes directly."}]
            parts.extend(p["block"] for p in pending)
            ctx.add({"role": "user", "content": parts})
            ctx.limit_images()
        if heartbeat is not None and not wrap_up:
            try:
                note = heartbeat()
                if inspect.isawaitable(note):
                    note = await note
            except Exception:  # pylint: disable=broad-exception-caught
                note = None
            if note:
                await _safe_log(session, f"heartbeat: {note[:120]}")
                ctx.add({"role": "user", "content": note})
        if (reply.usage and reply.usage[0] >= COMPACT_TOKENS
            and reply.usage[0] >= compacted_at + min(
                max(20000, COMPACT_TOKENS // 4), max(1, COMPACT_TOKENS // 2))):
            # Proactive compaction: keep the worker's own findings alive on
            # long runs instead of shredding them on the next overflow 400.
            # The endpoint also counts reasoning and tool schemas the
            # estimate misses; measure that gap so the next compaction waits
            # for real growth.
            hidden = max(0, reply.usage[0] - sent_estimate)
            reasoning = _hidden_tokens(ctx.messages)
            need = COMPACT_TOKENS // 4 if hidden else 0
            now = session.time_left()
            room = None if now is None else now - until
            if await _bounded(
                    _compact(session, client, ctx, tools=tools, need=need), room):
                left_reasoning = _hidden_tokens(ctx.messages)
                if reasoning:
                    hidden = int(hidden * (0.2 + 0.8 * left_reasoning / reasoning))
                compacted_at = ctx.estimate_prompt_tokens() + hidden
            else:
                compacted_at = reply.usage[0]
