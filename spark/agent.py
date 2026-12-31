"""The SPARK task pipeline: orient, plan, work, verify, fix, deliver.

One generic tool-calling runner (:func:`run_role`) drives every model role;
:func:`solve` wires the roles together with a time budget derived from the
task's ``agent_timeout_sec``:

===========  ==========================================================
stage        wraps up when
===========  ==========================================================
planner      15% of the task time is used (``SPARK_PLAN_SHARE``)
worker       25% of the task time remains (``SPARK_CHECK_SHARE``)
verifier     12.5% of the task time remains
fix rounds   4 minutes remain (``WRAP_UP_SEC``), at most 2 rounds
===========  ==========================================================

A step only starts if at least ``MIN_STEP_SEC`` seconds remain before its
wrap-up, so the harness never starts a turn it cannot finish. The orient
stage is programmatic (no model): a file inventory plus discipline
detection feed the planner's and worker's prompts, and a relevance
ranking (:mod:`spark.retrieval`) highlights the files most likely to
matter when the project is large.

Every stage degrades instead of raising, so :func:`solve` always returns
a summary for the grader: a failed planner leaves the worker the
instruction and the file list; a failed worker keeps its last recorded
``session.final_message`` and still gets verified and repaired; a
conversation that no longer fits the context window returns the best
answer so far; and a model client that cannot be built yields a
best-effort summary of the files in the container. The worker can pin
engineering values it takes from the project files in an evidence ledger
(:mod:`spark.ledger`) through the ``record_fact`` tool; the verifier
sees the recorded values with their sources, and disagreements between
records are flagged for it to check.
"""

import asyncio
import inspect
import json
import os

import taskbridge

from . import (
    context,
    discovery,
    disciplines,
    ledger,
    llm,
    mcp,
    prompts,
    retrieval,
    verify,
)

WRAP_UP_SEC = 240  # a fix round wraps up this long before the time limit
MIN_STEP_SEC = 120  # a step needs this much room before its wrap-up
WRAP_UP = {
    "role": "user",
    "content": "Time is up for this step. Stop and reply with your answer.",
}
PLAN_SHARE = float(os.environ.get("SPARK_PLAN_SHARE", "0.15"))
CHECK_SHARE = float(os.environ.get("SPARK_CHECK_SHARE", "0.25"))
MAX_FIX_ROUNDS = int(os.environ.get("SPARK_MAX_FIX_ROUNDS", "2"))


def _tool(name, description, *, required=None, **params):
  """Builds an OpenAI function-tool definition.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
    required: Parameter names the model must send (defaults to all of
      them).
    **params: Parameter names mapped to JSON Schema type strings.

  Returns:
    An OpenAI tool-definition dict.
  """
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": {k: {"type": v} for k, v in params.items()},
              "required": list(required) if required else list(params),
          },
      },
  }


TOOLS = [
    _tool(
        "bash",
        "Run a bash command (120 s limit) and return its exit code and"
        " output.",
        command="string",
    ),
    _tool("read_file", "Read a text file.", path="string"),
    _tool(
        "write_file",
        "Create or overwrite a file; parent folders are created.",
        path="string",
        content="string",
    ),
    _tool(
        "record_fact",
        "Record a key engineering value you took from a project file, so"
        " your numbers can be traced and checked. Use it for every number"
        " your deliverables rely on: the value, the source file path,"
        " where in the file it is (page, sheet, cell, revision), and its"
        " unit; optionally a short key naming the quantity, such as"
        " feeder_load_kw.",
        value="string",
        source="string",
        detail="string",
        unit="string",
        quantity="string",
        required=("value", "source"),
    ),
]
READ_ONLY = TOOLS[:2]


async def _safe_log(session, text):
  """Logs `text`, ignoring transport failures so no stage is lost."""
  try:
    await session.log(text)
  except Exception:  # pylint: disable=broad-exception-caught
    pass


def _ranked_files(index, queries, k=12):
  """Ranks indexed files against `queries`, fusing cues when supported.

  Args:
    index: A ``retrieval.ProjectIndex`` already loaded with file text.
    queries: Retrieval cues (task instruction, plan text, ...).
    k: Maximum number of files returned.

  Returns:
    Up to `k` file paths, best first; empty when ranking fails. Tolerates
    hits returned as ``(score, path)`` or ``(path, score)``.
  """
  queries = [q for q in queries if q and q.strip()]
  if not queries:
    return []
  try:
    if hasattr(index, "search_many"):
      hits = index.search_many(queries, k=k)
    else:
      hits = index.search(" ".join(queries), k=k)
  except Exception:  # pylint: disable=broad-exception-caught
    return []
  out = []
  for hit in hits or []:
    parts = hit if isinstance(hit, (tuple, list)) else (None, hit)
    path = next((p for p in reversed(parts) if isinstance(p, str)), None)
    if path and path not in out:
      out.append(path)
  return out


async def run_tool(session, fn, mcp_map=None, ledger=None):
  """Executes one tool call in the task container and returns its output.

  Rewrites ``fn["arguments"]`` as canonical JSON (or ``"{}"`` if invalid) so
  the conversation history stays valid for strict endpoints. A
  ``record_fact`` call appends to `ledger` when one is active. Any tool
  failure is returned as an error string for the model, never raised.

  Args:
    session: Active ``taskbridge.Session``.
    fn: Function-call dict with ``name`` and ``arguments``.
    mcp_map: Optional mapping of exposed MCP tool name to ``(server,
      tool_dict)``.
    ledger: Optional :class:`spark.ledger.FactLedger` that receives
      ``record_fact`` calls.

  Returns:
    The clipped tool output or an error string.
  """
  name = fn["name"]
  try:
    args = json.loads(fn["arguments"] or "{}")
    if not isinstance(args, dict):
      raise TypeError("not a JSON object")
    fn["arguments"] = json.dumps(args, allow_nan=False)
  except (TypeError, ValueError) as exc:
    fn["arguments"] = "{}"
    return (
        f"error: the arguments are not a JSON object ({exc}); send the call"
        " again"
    )
  try:
    if name == "bash":
      result = await session.exec(args["command"])
      return context.clip(f"exit code {result['exit_code']}\n{result['output']}")
    if name == "read_file":
      return context.clip(
          (await session.read_file(args["path"])).decode("utf-8", "replace")
      )
    if name == "write_file":
      return (
          f"wrote {await session.write_file(args['path'], args['content'])}"
          f" bytes to {args['path']}"
      )
    if name == "record_fact":
      if ledger is None:
        return "error: no fact ledger is active in this step"
      kwargs = {
          "detail": str(args.get("detail") or ""),
          "unit": str(args["unit"]) if args.get("unit") else None,
      }
      # `quantity` is an optional ledger extension: pass it only when the
      # active ledger implementation understands it.
      if args.get("quantity"):
        params = inspect.signature(ledger.add).parameters
        if "quantity" in params:
          kwargs["quantity"] = str(args["quantity"])
      item = ledger.add(str(args["value"]), str(args["source"]), **kwargs)
      note = f"recorded: {item.value}"
      if item.unit:
        note += f" {item.unit}"
      note += f" from {item.source_path}"
      return f"{note} ({item.detail})" if item.detail else note
    if mcp_map and name in mcp_map:
      server, _ = mcp_map[name]
      return context.clip(await mcp.call(session, server, name, args))
    return f"error: there is no tool named {name}"
  # ValueError also covers content with an unpaired surrogate.
  except (taskbridge.TaskError, KeyError, ValueError, TypeError) as exc:
    return f"error: {type(exc).__name__}: {exc}"


async def run_role(session, client, ctx, tools, until, final=False,
                   mcp_map=None, ledger=None):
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

  Returns:
    The role's final text response (possibly empty; a best-effort answer
    rather than an error when the context cannot be shortened).
  """
  nudges, head, best = 0, "", ""
  while True:
    left = session.time_left()  # None when the task has no time limit
    wrap_up = left is not None and left < until
    if wrap_up and not ctx.last_is(WRAP_UP):  # asked once, also on a retry
      ctx.add(dict(WRAP_UP))
    # A call still running when the wrap-up starts is stopped; the wrap-up
    # call itself gets at most WRAP_UP_SEC and stops at the time limit.
    if left is None:
      timeout = None
    elif wrap_up:
      timeout = min(WRAP_UP_SEC, left)
    else:
      timeout = max(1.0, left - until)
    try:
      reply = await asyncio.wait_for(
          client.chat(
              ctx.marked(), tools,
              tool_choice="none" if wrap_up else "auto",
          ),
          timeout,
      )
    except asyncio.TimeoutError:
      if wrap_up:
        return best or head
      continue
    except llm.ContextFullError:
      if ctx.shorten():
        continue
      return best or head  # nothing left to shorten: answer so far
    text = head + reply.text
    if text:
      best = text
    if final and text:
      session.final_message = text
    turn = reply.turn
    cut = reply.finish_reason == "length"
    if wrap_up or not reply.tool_calls:
      turn.pop("tool_calls", None)  # calls made at the wrap-up are not run
      if reply.text:
        ctx.add(turn)  # a fix round continues from this answer
      if wrap_up or (reply.text and not cut) or nudges == context.MAX_NUDGES:
        return text
      nudges, head = nudges + 1, text
      ctx.add({
          "role": "user",
          "content": (
              "Your reply was cut off; continue where it stopped."
              if cut
              else "Continue, and finish with your answer."
          ),
      })
      continue
    nudges, head = 0, ""
    ctx.add(turn)
    for call in turn["tool_calls"]:
      fn = call["function"]
      await _safe_log(
          session, f"{fn['name']} {str(fn['arguments'] or '')[:200]}"
      )
      content = await run_tool(session, fn, mcp_map, ledger)
      ctx.add_tool(call["id"], content)
    if left is not None:
      ctx.messages[-1]["content"] += (
          f"\n[{int(max(0.0, session.time_left() - until) // 60)} minutes"
          " left for this step]"
      )


async def _best_effort(session, reason):
  """Builds a fallback summary when no stage produced an answer.

  Args:
    session: Active ``taskbridge.Session``.
    reason: Short human-readable cause of the fallback.

  Returns:
    A summary naming `reason` and listing the files currently in the work
    directory, so the grader can find deliverables written before the
    failure.
  """
  try:
    paths = await discovery.inventory(session)
  except Exception:  # pylint: disable=broad-exception-caught
    paths = []
  listing = "\n".join(f"- {p}" for p in paths[:50]) or "- (no files found)"
  return (
      f"The run was interrupted before a final summary was written"
      f" ({reason}). Any deliverables written so far are in the task"
      f" container; the files now present are:\n{listing}"
  )


async def solve(session):
  """Runs the SPARK pipeline for one task session.

  Every stage degrades instead of raising, so the grader always gets a
  final message: a planner failure proceeds without a plan, a worker
  failure keeps its last recorded summary and still runs the programmatic
  checks (and fix rounds), and a model client that cannot be built
  returns a best-effort listing of the container's files.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    The final summary message for the grader.
  """
  client = None
  try:
    client = llm.make_client()
  except Exception as exc:  # pylint: disable=broad-exception-caught
    await _safe_log(
        session, f"model: unavailable ({type(exc).__name__}: {exc})"
    )

  async def report(model, input_tokens, output_tokens, cached):
    await session.usage(model, input_tokens, output_tokens, cached)

  async def note_error(text):
    await _safe_log(session, text)

  if client is not None:
    client.on_usage = report
    client.on_error = note_error  # transport problems reach the run log
    client.time_left = session.time_left  # retry sleeps stop at the deadline

  total = session.time_left()

  def until(share):
    """Remaining-seconds threshold when `share` of the time is left."""
    return 0 if total is None else total * share

  def time_for(wrap_up):
    """Whether at least MIN_STEP_SEC remains before the `wrap_up` mark."""
    left = session.time_left()
    return left is None or left - wrap_up >= MIN_STEP_SEC

  task = session.instruction

  # Orient: programmatic inventory, discipline detection, MCP discovery.
  try:
    paths = await discovery.inventory(session)
  except Exception as exc:  # pylint: disable=broad-exception-caught
    paths = []
    await _safe_log(session, f"orient: inventory failed ({type(exc).__name__})")
  discipline = disciplines.detect(task, paths)
  await _safe_log(
      session, f"orient: {len(paths)} files, discipline {discipline}"
  )
  files_note = (
      "\n\n## Project files\n" + "\n".join(paths[:80])
      if paths
      else "\n\n## Project files\n(none found; list with bash)"
  )

  extra_tools, mcp_map = [], {}
  if mcp.available(session):
    try:
      pairs = await mcp.list_tools(session)
      selected = mcp.select(pairs, task)
      extra_tools = mcp.to_openai_tools(selected)
      mcp_map = {t["name"]: (server, t) for server, t in selected}
      await _safe_log(
          session, f"mcp: {len(pairs)} tools, {len(selected)} exposed"
      )
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await _safe_log(
          session, f"mcp: unavailable ({type(exc).__name__}: {exc})"
      )

  # The evidence ledger receives the worker's record_fact calls.
  lg = None
  try:
    lg = ledger.FactLedger()
  except Exception as exc:  # pylint: disable=broad-exception-caught
    await _safe_log(session, f"ledger: unavailable ({type(exc).__name__})")

  # Plan (a failed planner degrades to planless work).
  plan = ""
  if client is not None:
    try:
      plan_ctx = context.Context(
          prompts.PLANNER.format(workdir=session.workdir),
          task + files_note,
      )
      plan = await run_role(session, client, plan_ctx, READ_ONLY,
                            until(1 - PLAN_SHARE))
    except Exception as exc:  # pylint: disable=broad-exception-caught
      plan = ""
      await _safe_log(session, f"plan: failed ({type(exc).__name__}: {exc})")
  await _safe_log(session, f"plan: {plan[:1000] or '(none)'}")

  # Rank the project files for the worker when the project is large.
  relevant = []
  try:
    text_paths = [
        p for p in paths
        if p.lower().endswith(tuple(discovery.TEXT_EXT))
    ]
    if len(paths) > 15 and text_paths:
      index = retrieval.ProjectIndex()
      for p in text_paths[:40]:
        index.add_doc(p, await discovery.preview(session, p, limit=1500))
      relevant = _ranked_files(index, [task, plan[:1500]], k=12)
  except Exception as exc:  # pylint: disable=broad-exception-caught
    relevant = []
    await _safe_log(session, f"retrieval: skipped ({type(exc).__name__})")

  # Work (a failed worker keeps its last summary; verification still runs).
  guidance = disciplines.guidance_for(task, paths)
  work_prompt = task
  if guidance:
    work_prompt += "\n\n## Discipline guidance\n" + guidance
  if relevant:
    work_prompt += "\n\n## Files most relevant to this task\n" + "\n".join(
        relevant
    )
  work_prompt += files_note
  if plan:
    work_prompt += "\n\n## Plan\n" + plan
  summary = ""
  work_ctx = context.Context(
      prompts.WORKER.format(workdir=session.workdir), work_prompt
  )
  if client is not None:
    try:
      summary = await run_role(
          session, client, work_ctx, TOOLS + extra_tools,
          until(CHECK_SHARE), final=True, mcp_map=mcp_map, ledger=lg,
      )
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await _safe_log(
          session,
          f"work: failed after partial work ({type(exc).__name__}: {exc})",
      )
  if lg is not None and lg.all():
    line = f"ledger: {len(lg.all())} facts recorded"
    try:
      conflicts = lg.conflicts()
    except Exception:  # pylint: disable=broad-exception-caught
      conflicts = []
    if conflicts:
      line += f", {len(conflicts)} disagreements"
    await _safe_log(session, line)
    if callable(getattr(lg, "to_dict", None)):
      try:
        await _safe_log(
            session, "ledger: " + json.dumps(lg.to_dict())[:2000]
        )
      except Exception:  # pylint: disable=broad-exception-caught
        pass

  # Verify and fix.
  for _ in range(MAX_FIX_ROUNDS):
    try:
      if client is None or not time_for(until(CHECK_SHARE / 2)):
        break
      review = (
          f"## Task\n{task}\n\n## Plan\n{plan or '(no plan)'}\n\n"
          f"## The engineer's summary\n"
          f"{summary or session.final_message or '(none)'}"
      )
      if lg is not None:
        rendered = lg.render()
        if rendered:
          review += "\n\n## Recorded engineering values\n" + rendered
        try:
          lines = [
              f"- {a.value} vs {b.value} {a.unit or ''}"
              f" ({a.source_path} {a.detail or ''})".rstrip()
              for a, b in lg.conflicts()
          ]
        except Exception:  # pylint: disable=broad-exception-caught
          lines = []
        if lines:
          review += (
              "\n\nRecorded values disagree, check the sources:\n"
              + "\n".join(lines)
          )
      verdict_ctx = context.Context(
          prompts.VERIFIER.format(workdir=session.workdir), review
      )
      verdict = await run_role(session, client, verdict_ctx, READ_ONLY,
                               until(CHECK_SHARE / 2))
      await _safe_log(session, f"verifier: {verdict[:1000]}")
      problems = await verify.verify_deliverables(
          session, plan, summary or session.final_message
      )
      # PASS alone in any letter case (emphasis marks and spaces aside),
      # or an empty reply, names no gaps.
      gaps = []
      if verdict.strip("*_. \r\n\t").upper() not in ("", "PASS"):
        gaps += [line for line in verdict.splitlines() if line.strip()]
      gaps += problems
      if not gaps or not time_for(WRAP_UP_SEC):
        break
      work_ctx.add({
          "role": "user",
          "content": (
              "A reviewer checked your files and found these"
              f" gaps:\n"
              + "\n".join(f"- {g}" for g in gaps)
              + "\n\nFix them, then reply with your updated summary."
          ),
      })
      summary = (
          await run_role(session, client, work_ctx, TOOLS + extra_tools,
                         WRAP_UP_SEC, final=True, mcp_map=mcp_map, ledger=lg)
          or summary
      )
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await _safe_log(session, f"verify: skipped ({type(exc).__name__}: {exc})")
      break
  if summary or session.final_message:
    return summary or session.final_message
  reason = (
      "the model could not be reached" if client is None
      else "no stage produced a summary"
  )
  return await _best_effort(session, reason)
