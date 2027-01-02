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
from spark import pipeline as pipeline_mod  # pylint: disable=wrong-import-position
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
        reply(calls=[tool_call("v1", "read_file", path="report.md")]),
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
    # seven model calls: plan, four worker turns, two verification turns
    assert len(model.calls) == 7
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
async def test_worker_without_closing_text_gets_state_summary(
    tmp_path, monkeypatch
):
    # A worker that only emits tool calls (no closing text) and then fails
    # must not lose its final message: the run state (files written, solves)
    # becomes the summary the grader reads.
    session = FakeSession(
        "Write report.md with the load.", workdir=str(tmp_path)
    )
    model = FakeModel([
        reply("PLAN: 1. write report.md"),
        reply(calls=[
            tool_call("c1", "write_file", path="report.md", content="done")
        ]),
        RuntimeError("worker model failed"),  # no closing text ever
        reply("PASS"),
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    summary = await solve(session)

    assert "ended before the engineer wrote a closing summary" in summary
    assert "Deliverables written: report.md" in summary
    assert session.final_message == summary


@pytest.mark.usefixtures('strict_gates')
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
@pytest.mark.usefixtures('strict_gates')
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
        reply(calls=[tool_call("c2", "write_file", path="report.md",
                               content="complete")]),
        reply("Fixed: report.md complete"),  # fix round recovers
        reply(calls=[tool_call("v1", "read_file", path="report.md")]),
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
@pytest.mark.usefixtures('strict_gates')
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


# ---------------------------------------------------------------------------
# Deliverable heartbeat, compaction, bash timeout, MCP fallback, binary guard
# ---------------------------------------------------------------------------


def _shifting_clock(session, knobs):
    """Points session.time_left at a clock the fake model advances."""
    real = session.time_left

    def shifted():
        left = real()
        return None if left is None else left - knobs["shift"]

    session.time_left = shifted


class _AdvancingModel:
    """FakeModel whose every call advances the fake clock by `step`."""

    def __init__(self, script, step):
        self._inner = FakeModel(script)
        self.step = step
        self.messages_seen = []

    async def chat(self, messages, tools=None, *, tool_choice="auto",
                   max_tokens=None):
        self.messages_seen.append([dict(m) for m in messages])
        return await self._inner.chat(messages, tools, tool_choice=tool_choice,
                                      max_tokens=max_tokens)


async def test_heartbeat_nags_when_no_deliverable_late(tmp_path, monkeypatch):
    # Deep into the worker budget with nothing on disk and nothing tracked:
    # the heartbeat injects the write-now nudge into the conversation.
    session = FakeSession(
        "Write report.md with the load.", workdir=str(tmp_path), budget=1200.0
    )
    knobs = {"shift": 0.0}
    _shifting_clock(session, knobs)
    model = _AdvancingModel([
        reply("PLAN: 1. write report.md"),
        reply(calls=[tool_call("c1", "bash", command="ls -la")]),
        reply(calls=[tool_call("c2", "bash", command="ls -la")]),
        reply(calls=[tool_call("c3", "bash", command="ls -la")]),
        reply(text="Done: report.md written."),
        reply("PASS"),
    ], step=400.0)

    async def shift_then_chat(*a, **k):
        knobs["shift"] += model.step
        return await model.chat(*a, **k)

    monkeypatch.setattr(
        llm_mod, "make_client",
        lambda: type("M", (), {"chat": staticmethod(shift_then_chat)})(),
    )
    await solve(session)

    nudges = [
        m for m in model.messages_seen
        if "deliverable" in str(m[-1].get("content", "")).lower()
        and "NOW" in str(m[-1].get("content", ""))
    ]
    assert nudges, "the heartbeat nudge never reached the model"


async def test_heartbeat_silent_when_deliverable_written(tmp_path, monkeypatch):
    # A deliverable landed via bash before the trigger: no nudge.
    session = FakeSession(
        "Write report.md with the load.", workdir=str(tmp_path), budget=1200.0
    )
    knobs = {"shift": 0.0}
    _shifting_clock(session, knobs)
    model = _AdvancingModel([
        reply("PLAN: 1. write report.md"),
        reply(calls=[
            tool_call("c1", "bash",
                      command=f"echo done > {tmp_path}/report.md")
        ]),
        reply(calls=[tool_call("c2", "bash", command="ls")]),
        reply(calls=[tool_call("c3", "bash", command="ls")]),
        reply(text="Done: report.md written."),
        reply("PASS"),
    ], step=400.0)

    async def shift_then_chat(*a, **k):
        knobs["shift"] += model.step
        return await model.chat(*a, **k)

    monkeypatch.setattr(
        llm_mod, "make_client",
        lambda: type("M", (), {"chat": staticmethod(shift_then_chat)})(),
    )
    await solve(session)

    nudges = [
        m for m in model.messages_seen
        if "deliverable" in str(m[-1].get("content", "")).lower()
        and "NOW" in str(m[-1].get("content", ""))
    ]
    assert not nudges


class _OverflowClient:
    """Raises ContextFullError on long tool conversations, else answers."""

    def __init__(self):
        self.summaries = 0

    async def chat(self, messages, tools=None, *, tool_choice="auto",
                   max_tokens=None):
        compacted = any("NOTES:" in str(m.get("content", ""))
                        for m in messages)
        if tools and len(messages) > 6 and not compacted:
            raise llm_mod.ContextFullError(
                "prompt is too long: 999999 tokens exceeds the context window"
            )
        if not tools:
            self.summaries += 1
            return reply("NOTES: wrote draft.md; load 42 kW from loads.csv")
        return reply(text="Done after compaction.")


async def test_compaction_summarizes_old_exchanges(tmp_path):
    # Context overflow with nothing left to shorten: the oldest exchanges
    # become a model-written notes message and the run continues.
    session = FakeSession("Write report.md.", workdir=str(tmp_path))
    ctx = context_mod.Context("system", "task")
    ctx.add({"role": "assistant", "content": "",
             "tool_calls": [{"id": "t1", "type": "function",
                             "function": {"name": "bash",
                                          "arguments": "{}"}}]})
    ctx.add_tool("t1", "short result")
    ctx.add({"role": "user", "content": "continue"})
    for i in range(14):
        ctx.add({"role": "assistant", "content": f"step {i}",
                 "tool_calls": [{"id": f"c{i}", "type": "function",
                                 "function": {"name": "bash",
                                              "arguments": "{}"}}]})
        ctx.add_tool(f"c{i}", "ok")
        ctx.add({"role": "user", "content": "next"})
    assert len(ctx.messages) >= 24

    client = _OverflowClient()
    out = await run_role(session, client, ctx, TOOLS, 0)
    assert out == "Done after compaction."
    assert client.summaries == 1
    # The system prompt and the original task instruction survive verbatim;
    # the notes replace only the compacted middle of the conversation.
    assert ctx.messages[1]["content"] == "task"
    assert "NOTES:" in ctx.messages[2]["content"]
    # Every kept assistant turn still carries its tool results: no orphans.
    for i, m in enumerate(ctx.messages):
        if m.get("tool_calls"):
            following = ctx.messages[i + 1] if i + 1 < len(ctx.messages) else {}
            assert following.get("role") == "tool"


class _RecordingSession(FakeSession):
    """FakeSession that also records the exec timeout it was given."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timeout_calls = []

    async def exec(self, command, timeout_sec=120):
        self.timeout_calls.append(timeout_sec)
        return await super().exec(command, timeout_sec)


async def test_bash_timeout_param_passes_through(tmp_path):
    session = _RecordingSession("Anything.", workdir=str(tmp_path))
    fn = {"name": "bash",
          "arguments": json.dumps({"command": "echo hi",
                                   "timeout_sec": 300})}
    await run_tool(session, fn)
    assert session.timeout_calls[-1] == 300


async def test_bash_timeout_clamped_to_limit(tmp_path):
    session = _RecordingSession("Anything.", workdir=str(tmp_path))
    session.limits = {"exec_timeout_sec": 300}
    fn = {"name": "bash",
          "arguments": json.dumps({"command": "echo hi",
                                   "timeout_sec": 900})}
    await run_tool(session, fn)
    assert session.timeout_calls[-1] == 300


async def test_read_file_binary_guard(tmp_path):
    (tmp_path / "blob.docx").write_bytes(b"PK\x03\x04" + b"\x00" * 100)
    session = FakeSession("Anything.", workdir=str(tmp_path))
    fn = {"name": "read_file",
          "arguments": json.dumps({"path": "blob.docx"})}
    out = await run_tool(session, fn)
    assert out.startswith("[binary file")
    assert "bash" in out


async def test_mcp_find_and_call_fallback(tmp_path):
    from spark import mcp as mcp_mod

    catalog = [
        ("apps", {"name": "read_document",
                  "description": "read a project document by id"}),
        ("apps", {"name": "send_email",
                  "description": "send an email to a contact"}),
        ("cad", {"name": "export_dxf",
                 "description": "export a drawing to DXF"}),
    ]
    session = FakeSession("Anything.", workdir=str(tmp_path))

    fn = {"name": "mcp_find",
          "arguments": json.dumps({"query": "email a contact"})}
    out = await run_tool(session, fn, mcp_map={}, mcp_catalog=catalog)
    hits = json.loads(out)
    assert hits and hits[0]["tool"] == "send_email"
    assert hits[0]["server"] == "apps"

    async def fake_call(session_, server, tool, arguments):
        return f"called {server}/{tool} with {json.dumps(arguments)}"

    original_call = mcp_mod.call
    mcp_mod.call = fake_call
    try:
        fn = {"name": "mcp_call",
              "arguments": json.dumps({"server": "apps", "tool": "send_email",
                                       "arguments": {"to": "x@y.z"}})}
        out = await run_tool(session, fn, mcp_map={}, mcp_catalog=catalog)
        assert out == 'called apps/send_email with {"to": "x@y.z"}'
    finally:
        mcp_mod.call = original_call


async def test_spark_debug_logs_tracebacks(monkeypatch, tmp_path):
    session = FakeSession(workdir=tmp_path)

    def boom():
        raise RuntimeError("no endpoint configured")

    monkeypatch.setattr(llm_mod, "make_client", boom)
    monkeypatch.setattr("spark.runner.DEBUG", True)
    await agent.solve(session)
    joined = "\n".join(session.logs)
    assert "model: unavailable (RuntimeError" in joined
    assert "Traceback (most recent call last)" in joined


async def test_no_traceback_without_spark_debug(monkeypatch, tmp_path):
    session = FakeSession(workdir=tmp_path)

    def boom():
        raise RuntimeError("no endpoint configured")

    monkeypatch.setattr(llm_mod, "make_client", boom)
    monkeypatch.setattr("spark.runner.DEBUG", False)
    await agent.solve(session)
    joined = "\n".join(session.logs)
    assert "model: unavailable (RuntimeError" in joined
    assert "Traceback" not in joined


@pytest.mark.asyncio
async def test_verifier_context_keeps_pinned_contract_facts(
        tmp_path, monkeypatch):
    """The verifier's fresh context pins the harness-held contract facts.

    The worker records one hard constraint; the verifier's own context must
    carry the same pinned facts the worker's context does (expected
    deliverables and recorded constraints), so an accidental compaction of
    the verifier conversation cannot drop the contract.
    """
    (tmp_path / "loads.csv").write_text("load_kW\n42\n")
    session = FakeSession(
        "Write report.md with the total load in kW; keep utilization <= 1.0.",
        workdir=str(tmp_path),
    )
    model = FakeModel([
        reply("PLAN: 1. write report.md"),  # planner
        reply(calls=[tool_call("c1", "write_file", path="report.md",
                               content="Total load: 42 kW")]),
        reply(calls=[{
            "id": "c2", "type": "function",
            "function": {"name": "check_constraint",
                         "arguments": json.dumps({
                             "cid": "U1",
                             "description": "Utilization must stay at or"
                                            " below 1.0",
                             "kind": "hard", "status": "pass",
                             "evidence": "42/50 kW panel"})}}]),
        reply("Done: report.md holds the total load 42 kW."),  # worker final
        reply(calls=[tool_call("v1", "read_file", path="report.md")]),
        reply("PASS"),  # verifier
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    verdict_ctxs = []
    real_run_role = pipeline_mod.run_role

    async def spy_run_role(sess, client, ctx, tools, until, **kw):
        sysmsg = str(ctx.messages[0].get("content", "")) if ctx.messages else ""
        if sysmsg.startswith("You are an independent reviewer"):
            verdict_ctxs.append(ctx)
        return await real_run_role(sess, client, ctx, tools, until, **kw)

    monkeypatch.setattr(pipeline_mod, "run_role", spy_run_role)
    await solve(session)

    assert verdict_ctxs, "verifier context was never built"
    pinned = verdict_ctxs[0].pinned
    assert callable(pinned)
    facts = pinned()
    assert "Expected deliverables" in facts
    assert "report.md" in facts
    assert "Recorded constraints" in facts
    assert "U1" in facts
