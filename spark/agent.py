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
stage is programmatic (no model): one file inventory plus discipline
detection feed the planner's and worker's prompts.
"""

import asyncio
import json
import os

import taskbridge

from . import context, discovery, disciplines, llm, mcp, prompts, verify

WRAP_UP_SEC = 240  # a fix round wraps up this long before the time limit
MIN_STEP_SEC = 120  # a step needs this much room before its wrap-up
WRAP_UP = {
    "role": "user",
    "content": "Time is up for this step. Stop and reply with your answer.",
}
PLAN_SHARE = float(os.environ.get("SPARK_PLAN_SHARE", "0.15"))
CHECK_SHARE = float(os.environ.get("SPARK_CHECK_SHARE", "0.25"))
MAX_FIX_ROUNDS = int(os.environ.get("SPARK_MAX_FIX_ROUNDS", "2"))


def _tool(name, description, **params):
  """Builds an OpenAI function-tool definition.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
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
              "required": list(params),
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
]
READ_ONLY = TOOLS[:2]


async def run_tool(session, fn, mcp_map=None):
  """Executes one tool call in the task container and returns its output.

  Rewrites ``fn["arguments"]`` as canonical JSON (or ``"{}"`` if invalid) so
  the conversation history stays valid for strict endpoints. Any tool
  failure is returned as an error string for the model, never raised.

  Args:
    session: Active ``taskbridge.Session``.
    fn: Function-call dict with ``name`` and ``arguments``.
    mcp_map: Optional mapping of exposed MCP tool name to ``(server,
      tool_dict)``.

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
    if mcp_map and name in mcp_map:
      server, _ = mcp_map[name]
      return context.clip(await mcp.call(session, server, name, args))
    return f"error: there is no tool named {name}"
  # ValueError also covers content with an unpaired surrogate.
  except (taskbridge.TaskError, KeyError, ValueError) as exc:
    return f"error: {type(exc).__name__}: {exc}"


async def run_role(session, client, ctx, tools, until, final=False):
  """Runs the tool-calling loop on `ctx` until the model answers.

  Prompts the model to wrap up once fewer than `until` seconds remain on
  the task clock; a wrap-up call gets at most :data:`WRAP_UP_SEC`. When
  `final` is True, records every non-empty response in
  ``session.final_message``.

  Args:
    session: Active ``taskbridge.Session``.
    client: :class:`spark.llm.ModelClient`.
    ctx: :class:`spark.context.Context` with the role's conversation.
    tools: OpenAI tool definitions for this role.
    until: Remaining-seconds threshold at which this step wraps up.
    final: Whether responses update ``session.final_message``.

  Returns:
    The role's final text response (possibly empty).
  """
  nudges, head = 0, ""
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
        return head
      continue
    except llm.ContextFullError:
      if ctx.shorten():
        continue
      raise
    text = head + reply.text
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
      await session.log(f"{fn['name']} {fn['arguments'][:200]}")
      content = await run_tool(session, fn)
      ctx.add_tool(call["id"], content)
    if left is not None:
      ctx.messages[-1]["content"] += (
          f"\n[{int((session.time_left() - until) // 60)} minutes left for"
          " this step]"
      )


async def solve(session):
  """Runs the SPARK pipeline for one task session.

  Args:
    session: Active ``taskbridge.Session``.

  Returns:
    The final summary message for the grader.
  """
  client = llm.make_client()

  async def report(model, input_tokens, output_tokens, cached):
    await session.usage(model, input_tokens, output_tokens, cached)

  client.on_usage = report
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
    await session.log(f"orient: inventory failed ({type(exc).__name__})")
  discipline = disciplines.detect(task, paths)
  await session.log(f"orient: {len(paths)} files, discipline {discipline}")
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
      await session.log(f"mcp: {len(pairs)} tools, {len(selected)} exposed")
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await session.log(f"mcp: unavailable ({type(exc).__name__}: {exc})")

  # Plan.
  plan_ctx = context.Context(
      prompts.PLANNER.format(workdir=session.workdir),
      task + files_note,
  )
  plan = await run_role(session, client, plan_ctx, READ_ONLY,
                        until(1 - PLAN_SHARE))
  await session.log(f"plan: {plan[:1000]}")

  # Work.
  guidance = disciplines.guidance_for(task, paths)
  work_ctx = context.Context(
      prompts.WORKER.format(workdir=session.workdir),
      task
      + ("\n\n## Discipline guidance\n" + guidance if guidance else "")
      + files_note
      + "\n\n## Plan\n"
      + plan,
  )
  summary = await run_role(session, client, work_ctx, TOOLS + extra_tools,
                           until(CHECK_SHARE), final=True)

  # Verify and fix.
  for _ in range(MAX_FIX_ROUNDS):
    try:
      if not time_for(until(CHECK_SHARE / 2)):
        break
      review = (
          f"## Task\n{task}\n\n## Plan\n{plan}\n\n## The engineer's"
          f" summary\n{summary}"
      )
      verdict_ctx = context.Context(
          prompts.VERIFIER.format(workdir=session.workdir), review
      )
      verdict = await run_role(session, client, verdict_ctx, READ_ONLY,
                               until(CHECK_SHARE / 2))
      await session.log(f"verifier: {verdict[:1000]}")
      problems = await verify.verify_deliverables(session, plan, summary)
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
                         WRAP_UP_SEC, final=True)
          or summary
      )
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await session.log(f"verify: skipped ({type(exc).__name__}: {exc})")
      break
  return summary or session.final_message
