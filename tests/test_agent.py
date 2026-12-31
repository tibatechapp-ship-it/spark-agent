"""Tests for spark.agent: the pipeline, degradation, wrap-up, and tools.

A ``FakeSession`` (a real directory plus real bash, so the programmatic
inventory and preflight run for real) and a ``FakeModel`` (scripted
:class:`spark.llm.Reply` objects) drive :func:`solve` and
:func:`run_role` end to end without a network.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # pylint: disable=wrong-import-position
import taskbridge  # pylint: disable=wrong-import-position

from spark import agent  # pylint: disable=wrong-import-position
from spark import (  # pylint: disable=wrong-import-position
    context as context_mod,
)
from spark import ledger as ledger_mod  # pylint: disable=wrong-import-position
from spark import llm as llm_mod  # pylint: disable=wrong-import-position
from spark.agent import (  # pylint: disable=wrong-import-position
    MAX_FIX_ROUNDS,
    TOOLS,
    WRAP_UP,
    _ranked_files,
    run_role,
    run_tool,
    solve,
)


def tool_call(cid, name, **args):
    """Builds one raw OpenAI tool-call dict."""
    return {
        "id": cid,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def reply(text="", calls=None, finish_reason="stop"):
    """Builds a spark.llm.Reply with a valid assistant message as `turn`."""
    turn = {"role": "assistant", "content": text if text else None}
    if calls:
        turn["tool_calls"] = calls
    return llm_mod.Reply(
        text=text,
        tool_calls=calls or [],
        finish_reason=finish_reason,
        usage=(1, 2, 0),
        turn=turn,
    )


class FakeSession:
    """A taskbridge.Session double backed by a real directory and bash."""

    def __init__(self, instruction="Do the task.", workdir=None, budget=None):
        self.instruction = instruction
        self.workdir = workdir or str(Path.cwd())
        self.mcp_servers = []
        self.limits = {} if budget is None else {"agent_timeout_sec": budget}
        self.deadline = None if budget is None else time.monotonic() + budget
        self.time_override = None
        self.final_message = ""
        self.cancelled = asyncio.Event()
        self.logs = []
        self.usage_reports = []
        self.commands = []
        self.files_read = []

    def time_left(self):
        if self.time_override is not None:
            return self.time_override
        return None if self.deadline is None else self.deadline - time.monotonic()

    # pylint: disable=redefined-builtin
    async def exec(self, command, timeout_sec=120):
        self.commands.append(command)
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=self.workdir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), timeout_sec)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return {
                "exit_code": 124,
                "output": "timed out",
                "truncated": False,
                "timed_out": True,
            }
        return {
            "exit_code": proc.returncode,
            "output": output.decode("utf-8", "replace"),
            "truncated": False,
            "timed_out": False,
        }

    def _resolve(self, path):
        p = Path(path)
        return p if p.is_absolute() else Path(self.workdir) / p

    async def read_file(self, path):
        self.files_read.append(path)
        p = self._resolve(path)
        if not p.is_file():
            raise taskbridge.TaskError(f"no such file: {path}")
        return p.read_bytes()

    async def write_file(self, path, content, append=False):
        p = self._resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode() if isinstance(content, str) else content
        if append and p.exists():
            data = p.read_bytes() + data
        p.write_bytes(data)
        return len(data)

    async def log(self, text):
        self.logs.append(text)

    async def usage(self, model, input_tokens, output_tokens, cached):
        self.usage_reports.append((model, input_tokens, output_tokens, cached))


class FakeModel:
    """Replaces llm.make_client with scripted Replies or exceptions.

  A scripted entry may be a callable (invoked before its reply is
  returned, so a test can move the clock between calls), a Reply, or an
  exception to raise.
  """

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.on_usage = None
        self.on_error = None
        self.time_left = None

    async def chat(self, messages, tools=None, *, tool_choice="auto",
                   max_tokens=None):
        self.calls.append(
            {"messages": messages, "tools": tools, "tool_choice": tool_choice}
        )
        if not self.script:
            raise AssertionError("unexpected model call")
        item = self.script.pop(0)
        if callable(item):
            item = item()
        if isinstance(item, BaseException):
            raise item
        return item


# ---------------------------------------------------------------------------
# solve: the full pipeline and its degradation paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_pipeline_completes(tmp_path, monkeypatch):
    (tmp_path / "loads.csv").write_text("load_kW\n42\n")
    session = FakeSession(
        "Write report.md with the total load in kW.", workdir=str(tmp_path)
    )
    ledgers = []

    class TrackingLedger(ledger_mod.FactLedger):
        def __init__(self):
            ledgers.append(self)
            super().__init__()

    monkeypatch.setattr(agent.ledger, "FactLedger", TrackingLedger)
    model = FakeModel([
        reply("PLAN: 1. write report.md"),  # planner
        reply(calls=[tool_call("c1", "bash", command="cat loads.csv")]),
        reply(calls=[
            tool_call("c2", "write_file", path="report.md",
                      content="Total load: 42 kW")
        ]),
        reply(calls=[
            tool_call("c3", "record_fact", value="42", source="loads.csv",
                      detail="row 2", unit="kW")
        ]),
        reply("Done: report.md holds the total load 42 kW."),  # worker final
        reply("PASS"),  # verifier
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    summary = await solve(session)

    assert summary.startswith("Done: report.md holds the total load 42 kW.")
    assert session.final_message == summary
    assert (tmp_path / "report.md").read_text() == "Total load: 42 kW"
    assert any("cat loads.csv" in c for c in session.commands)
    # the worker's record_fact landed in the pipeline's ledger
    assert len(ledgers) == 1
    fact = ledgers[0].all()[0]
    assert (fact.value, fact.source_path, fact.detail, fact.unit) == (
        "42", "loads.csv", "row 2", "kW"
    )
    # the verifier saw the recorded values with their sources
    review = model.calls[-1]["messages"][1]["content"]
    assert "## Recorded engineering values" in review
    assert "loads.csv" in review
    # six model calls: plan, four worker turns, one verification
    assert len(model.calls) == 6
    assert model.on_usage is not None  # usage reporting is wired
    assert any("ledger: 1 facts recorded" in line for line in session.logs)


@pytest.mark.asyncio
async def test_planner_failure_degrades_to_planless_work(tmp_path, monkeypatch):
    session = FakeSession(
        "Write notes.txt with the answer.", workdir=str(tmp_path)
    )
    model = FakeModel([
        RuntimeError("planner model unavailable"),  # planner raises
        reply(calls=[
            tool_call("c1", "write_file", path="notes.txt", content="answer")
        ]),
        reply("Done: notes.txt written."),  # worker answers
        reply("PASS"),  # verifier
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    summary = await solve(session)

    assert summary.startswith("Done: notes.txt written.")
    worker_user = model.calls[1]["messages"][1]["content"]
    assert "## Plan" not in worker_user  # instruction + files only
    assert "Write notes.txt" in worker_user
    assert "## Project files" in worker_user
    assert any("plan: failed" in line for line in session.logs)


@pytest.mark.asyncio
async def test_fix_rounds_bounded(tmp_path, monkeypatch):
    session = FakeSession("Do the thing.", workdir=str(tmp_path))
    script = [reply("PLAN"), reply("summary 1")]
    for i in range(MAX_FIX_ROUNDS):
        script += [
            reply(f"1. gap {i + 1}"),  # verifier finds a gap every round
            reply(f"summary {i + 2}"),  # worker fixes every round
        ]
    model = FakeModel(script)
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    summary = await solve(session)

    assert summary == f"summary {MAX_FIX_ROUNDS + 1}"
    assert session.final_message == f"summary {MAX_FIX_ROUNDS + 1}"
    # planner + worker + one verifier/fix pair per round, nothing more
    assert len(model.calls) == 2 + 2 * MAX_FIX_ROUNDS


@pytest.mark.asyncio
async def test_worker_failure_keeps_final_message_and_verifies(
    tmp_path, monkeypatch
):
    session = FakeSession(
        "Write report.md with the load.", workdir=str(tmp_path)
    )
    model = FakeModel([
        reply("PLAN: 1. write report.md"),
        reply(
            text="Drafting report.md now",
            calls=[
                tool_call("c1", "write_file", path="report.md", content="draft")
            ],
        ),
        RuntimeError("worker model failed"),  # worker dies mid-work
        reply("PASS"),
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    summary = await solve(session)

    # the last recorded summary survives and the partial work is kept; the
    # evidence footer names the file written before the failure
    assert summary.startswith("Drafting report.md now")
    assert "SPARK evidence" in summary
    assert "Deliverables written: report.md" in summary
    assert session.final_message == summary
    assert (tmp_path / "report.md").read_text() == "draft"
    # the programmatic verify still ran (the preflight checked report.md)
    assert any(c.startswith("for f in") for c in session.commands)
    assert any("work: failed" in line for line in session.logs)


@pytest.mark.asyncio
async def test_worker_failure_fix_round_recovers(tmp_path, monkeypatch):
    session = FakeSession(
        "Write report.md about the load.", workdir=str(tmp_path)
    )
    model = FakeModel([
        reply("PLAN: 1. write report.md"),
        reply(calls=[
            tool_call("c1", "write_file", path="report.md", content="draft")
        ]),
        RuntimeError("worker model failed"),
        reply("1. report.md is incomplete"),  # verifier gap
        reply("Fixed: report.md complete"),  # fix round recovers
        reply("PASS"),
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    summary = await solve(session)

    assert summary.startswith("Fixed: report.md complete")
    assert "SPARK evidence" in summary
    assert session.final_message == summary


@pytest.mark.asyncio
async def test_solve_never_raises_without_model(tmp_path, monkeypatch):
    (tmp_path / "existing.txt").write_text("data\n")
    session = FakeSession("Write report.md.", workdir=str(tmp_path))

    def broken_client():
        raise RuntimeError("no model configured")

    monkeypatch.setattr(llm_mod, "make_client", broken_client)

    summary = await solve(session)

    assert isinstance(summary, str) and summary
    assert "interrupted" in summary
    assert "existing.txt" in summary  # best-effort listing of the container


@pytest.mark.asyncio
async def test_solve_survives_inventory_failure(tmp_path, monkeypatch):
    session = FakeSession("Write report.md.", workdir=str(tmp_path))

    async def broken_exec(command, timeout_sec=120):
        raise taskbridge.TaskError("container gone")

    session.exec = broken_exec
    model = FakeModel([
        reply("PLAN: 1. write report.md"),
        reply(calls=[
            tool_call("c1", "write_file", path="report.md", content="x")
        ]),
        reply("Done: report.md written."),
        reply("PASS"),
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    summary = await solve(session)

    assert summary.startswith("Done: report.md written.")
    assert "Deliverables written: report.md" in summary
    # The failure is absorbed one way or another: either inventory raised and
    # solve caught it ("inventory failed"), or the discovery layer returned an
    # empty listing without raising ("orient: 0 files").
    assert any(
        "inventory failed" in line or "orient: 0 files" in line
        for line in session.logs
    )


@pytest.mark.asyncio
async def test_solve_ranks_relevant_files_for_large_projects(
    tmp_path, monkeypatch
):
    for i in range(16):
        (tmp_path / f"filler_{i}.txt").write_text(f"filler document {i}\n")
    (tmp_path / "cable_notes.txt").write_text(
        "cable ampacity voltage drop feeder\n"
    )
    session = FakeSession(
        "Check the feeder cable voltage drop.", workdir=str(tmp_path)
    )
    model = FakeModel([
        reply("PLAN: inspect cable_notes.txt"),
        reply("Done, checked the cable."),
        reply("PASS"),
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    await solve(session)

    worker_user = model.calls[1]["messages"][1]["content"]
    assert "## Files most relevant to this task" in worker_user
    ranked = worker_user.split("## Files most relevant to this task")[1]
    ranked = ranked.split("## Project files")[0]
    assert "cable_notes.txt" in ranked
    assert "filler_0.txt" not in ranked
    # the ranking previewed the files over the session protocol
    assert "cable_notes.txt" in session.files_read


# ---------------------------------------------------------------------------
# run_role: wrap-up, context overflow, and nudge handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wrap_up_triggers_below_threshold(tmp_path):
    session = FakeSession(workdir=str(tmp_path))
    ctx = context_mod.Context("sys", "do the work")
    session.time_override = 600.0
    model = FakeModel([
        # move the clock below the 100 s threshold during the first call,
        # so the next loop iteration sees the wrap-up condition
        lambda: (setattr(session, "time_override", 50.0),
                 reply(calls=[tool_call("c1", "bash", command="echo hi")]))[1],
        reply("wrapped up now"),
    ])

    result = await run_role(session, model, ctx, TOOLS, until=100.0,
                            final=True)

    assert result == "wrapped up now"
    assert session.final_message == "wrapped up now"
    assert model.calls[0]["tool_choice"] == "auto"
    assert model.calls[1]["tool_choice"] == "none"  # wrap-up disables tools
    assert ctx.messages.count(dict(WRAP_UP)) == 1  # asked exactly once
    # the minutes-left annotation never goes negative
    assert "[0 minutes left for this step]" in ctx.messages[3]["content"]


@pytest.mark.asyncio
async def test_wrap_up_tool_calls_dropped_without_loop(tmp_path):
    session = FakeSession(workdir=str(tmp_path))
    session.time_override = 50.0  # already below the 100 s threshold
    ctx = context_mod.Context("sys", "do the work")
    model = FakeModel([
        reply(calls=[tool_call("c1", "bash", command="echo hi")]),
    ])

    result = await run_role(session, model, ctx, TOOLS, until=100.0)

    assert result == ""
    assert len(model.calls) == 1  # returned instead of looping
    assert session.commands == []  # the wrap-up tool call was not run
    assert ctx.messages[-1] == dict(WRAP_UP)


@pytest.mark.asyncio
async def test_wrap_up_asked_once_across_context_full_retry(tmp_path):
    session = FakeSession(workdir=str(tmp_path))
    session.time_override = 50.0
    ctx = context_mod.Context("sys", "do the work")
    ctx.add({
        "role": "assistant",
        "content": None,
        "tool_calls": [tool_call("c0", "bash", command="true")],
    })
    ctx.add_tool("c0", "x" * (4 * context_mod.CUT_KEEP))
    model = FakeModel([
        llm_mod.ContextFullError("context window exceeded"),
        reply("recovered answer"),
    ])

    result = await run_role(session, model, ctx, TOOLS, until=100.0)

    assert result == "recovered answer"
    assert ctx.messages.count(dict(WRAP_UP)) == 1  # not re-asked on retry
    tool = [m for m in ctx.messages if m["role"] == "tool"][0]
    assert len(tool["content"]) <= 2 * context_mod.CUT_KEEP
    assert "cut to save context" in tool["content"]


@pytest.mark.asyncio
async def test_context_full_shortens_then_succeeds(tmp_path):
    session = FakeSession(workdir=str(tmp_path))  # untimed: no wrap-up
    ctx = context_mod.Context("sys", "do the work")
    ctx.add({
        "role": "assistant",
        "content": None,
        "tool_calls": [tool_call("c0", "bash", command="true")],
    })
    ctx.add_tool("c0", "y" * (4 * context_mod.CUT_KEEP))
    model = FakeModel([
        llm_mod.ContextFullError("prompt is too long"),
        reply("answer after shortening"),
    ])

    result = await run_role(session, model, ctx, TOOLS, until=0)

    assert result == "answer after shortening"
    assert len(model.calls) == 2
    tool = [m for m in ctx.messages if m["role"] == "tool"][0]
    assert len(tool["content"]) <= 2 * context_mod.CUT_KEEP


@pytest.mark.asyncio
async def test_context_full_unshortenable_returns_best_so_far(tmp_path):
    session = FakeSession(workdir=str(tmp_path))
    ctx = context_mod.Context("sys", "do the work")
    model = FakeModel([
        reply("partial answer text", finish_reason="length"),  # cut off
        llm_mod.ContextFullError("context length exceeded"),
    ])

    result = await run_role(session, model, ctx, TOOLS, until=0)

    assert result == "partial answer text"  # best-so-far, not an error


@pytest.mark.asyncio
async def test_nudges_reset_after_a_tool_round(tmp_path):
    session = FakeSession(workdir=str(tmp_path))
    ctx = context_mod.Context("sys", "do the work")
    model = FakeModel([
        reply(""),  # empty: nudge
        reply(calls=[tool_call("c1", "bash", command="echo hi")]),  # resets
        reply(""),  # empty again: the counter started over
        reply(""),
        reply(""),
        reply(""),  # fourth consecutive empty reply: give up
    ])

    result = await run_role(session, model, ctx, TOOLS, until=0)

    assert result == ""
    # without the reset the loop would have given up one call earlier
    assert len(model.calls) == 6
    assert any("echo hi" in c for c in session.commands)


# ---------------------------------------------------------------------------
# run_tool: dispatch, the fact ledger, and error strings
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_record_fact_writes_to_ledger(tmp_path):
    session = FakeSession(workdir=str(tmp_path))
    lg = ledger_mod.FactLedger()
    fn = {
        "name": "record_fact",
        "arguments": json.dumps({
            "value": "42",
            "source": "loads.csv",
            "detail": "B7",
            "unit": "kW",
            "quantity": "feeder_load_kw",
        }),
    }

    out = await run_tool(session, fn, ledger=lg)

    assert out.startswith("recorded:")
    assert "42" in out and "loads.csv" in out
    fact = lg.all()[0]
    assert (fact.value, fact.source_path, fact.detail, fact.unit) == (
        "42", "loads.csv", "B7", "kW"
    )

    # a ledger that supports the `quantity` key records it
    class QuantityLedger(ledger_mod.FactLedger):

        def add(self, value, source_path, detail="", unit=None, discipline=None,
                quantity=None):
            item = super().add(value, source_path, detail=detail, unit=unit,
                               discipline=discipline)
            item.quantity = quantity
            return item

    lg2 = QuantityLedger()
    fn2 = {
        "name": "record_fact",
        "arguments": json.dumps({
            "value": "45",
            "source": "loads.csv",
            "quantity": "feeder_load_kw",
        }),
    }
    out2 = await run_tool(session, fn2, ledger=lg2)
    assert out2.startswith("recorded:")
    assert getattr(lg2.all()[0], "quantity", None) == "feeder_load_kw"


@pytest.mark.asyncio
async def test_record_fact_without_ledger_or_source(tmp_path):
    session = FakeSession(workdir=str(tmp_path))
    fn = {
        "name": "record_fact",
        "arguments": json.dumps({"value": "1", "source": "x.txt"}),
    }
    out = await run_tool(session, fn)  # no ledger: backwards-compatible call
    assert out.startswith("error:") and "ledger" in out

    lg = ledger_mod.FactLedger()
    fn = {
        "name": "record_fact",
        "arguments": json.dumps({"value": "1", "source": ""}),
    }
    out = await run_tool(session, fn, ledger=lg)
    assert out.startswith("error:") and "source" in out
    assert lg.all() == []


@pytest.mark.asyncio
async def test_run_tool_error_strings(tmp_path):
    session = FakeSession(workdir=str(tmp_path))
    assert await run_tool(
        session, {"name": "no_such_tool", "arguments": "{}"}
    ) == "error: there is no tool named no_such_tool"

    fn = {"name": "bash", "arguments": "not json at all"}
    out = await run_tool(session, fn)
    assert out.startswith("error: the arguments are not a JSON object")
    assert fn["arguments"] == "{}"  # rewritten so the history stays valid

    fn = {"name": "bash", "arguments": "[1, 2]"}  # valid JSON, not an object
    assert (await run_tool(session, fn)).startswith(
        "error: the arguments are not a JSON object"
    )

    fn = {"name": "bash", "arguments": "{}"}  # missing command
    assert (await run_tool(session, fn)).startswith("error: KeyError")

    fn = {"name": "read_file",
          "arguments": json.dumps({"path": "missing.txt"})}
    assert (await run_tool(session, fn)).startswith("error:")

    # a valid call still works
    fn = {"name": "bash", "arguments": json.dumps({"command": "echo ok"})}
    out = await run_tool(session, fn)
    assert out.startswith("exit code 0") and "ok" in out


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def test_ranked_files_fuses_queries_and_tolerates_failures():
    from spark import retrieval

    index = retrieval.ProjectIndex()
    index.add_doc("a.md", "cable ampacity and voltage drop for feeders")
    index.add_doc("b.md", "site grading and storm drainage notes")
    assert _ranked_files(index, ["cable voltage drop", "feeder cable"]) == [
        "a.md"
    ]
    assert _ranked_files(index, ["   "]) == []

    class Failing:

        def search(self, query, k=8):
            raise RuntimeError("boom")

    assert _ranked_files(Failing(), ["anything"]) == []

    class Fusion:

        def search_many(self, queries, k=8):
            return [(3.0, "x.md"), (1.0, "y.md"), (0.5, "x.md")]

    assert _ranked_files(Fusion(), ["q1", "q2"]) == ["x.md", "y.md"]


async def test_spark_debug_logs_tracebacks(monkeypatch, tmp_path):
    session = FakeSession(workdir=tmp_path)

    def boom():
        raise RuntimeError("no endpoint configured")

    monkeypatch.setattr(llm_mod, "make_client", boom)
    monkeypatch.setattr(agent, "DEBUG", True)
    await agent.solve(session)
    joined = "\n".join(session.logs)
    assert "model: unavailable (RuntimeError" in joined
    assert "Traceback (most recent call last)" in joined


async def test_no_traceback_without_spark_debug(monkeypatch, tmp_path):
    session = FakeSession(workdir=tmp_path)

    def boom():
        raise RuntimeError("no endpoint configured")

    monkeypatch.setattr(llm_mod, "make_client", boom)
    monkeypatch.setattr(agent, "DEBUG", False)
    await agent.solve(session)
    joined = "\n".join(session.logs)
    assert "model: unavailable (RuntimeError" in joined
    assert "Traceback" not in joined
