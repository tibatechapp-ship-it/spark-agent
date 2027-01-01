"""End-to-end protocol tests: the full harness against a mock evaluator.

Each test runs ``spark.agent.solve`` behind a real
``taskbridge.serve_forever`` listener on a free localhost port, with
``spark.llm.make_client`` monkeypatched to a scripted FakeModel *before*
the server starts, and a MockEvaluator playing the competition
evaluator against a temp directory that stands in for the task
container. These are the proofs that the whole stack — WebSocket
protocol, session plumbing, pipeline, tool execution, and final
delivery — works together:

- deliverable: the worker's write_file lands in the container, the run
  ends with ``done`` carrying the model's final text, and usage was
  reported;
- cancel: a cancel frame mid-run still ends with a prompt ``done``
  holding the best summary so far;
- tool failure: a read_file of a missing path returns an error string
  to the model without derailing the run;
- time budget: a small ``agent_timeout_sec`` makes the harness wrap up
  and send ``done`` before the deadline.
"""

import asyncio

import pytest

import spark.agent
import spark.llm
from conftest import (MockEvaluator, make_fake_client, reply, start_server,
                      stop_server, task_message)

pytestmark = pytest.mark.asyncio

REPORT = "LOAD SUMMARY 42 kW\n"
FINAL = "Wrote report.md with the load summary (42 kW, three phases)."
INSTRUCTION = ("Write a file named report.md containing exactly the line"
               " LOAD SUMMARY 42 kW.")


async def drive(monkeypatch, script, workdir, *, instruction=INSTRUCTION,
                agent_timeout_sec=None, cancel_after=None, timeout=30.0):
    """Runs one harness session end-to-end and returns the results.

  Patches the model client, starts the server, and lets a MockEvaluator
  drive one task to completion, always stopping the server afterwards.

  Args:
    monkeypatch: pytest monkeypatch fixture.
    script: Reply list the fake model returns, in order.
    workdir: Temp directory standing in for the task container.
    instruction: Task instruction text.
    agent_timeout_sec: Optional time budget for the task message.
    cancel_after: Optionally cancel after this many answered requests.
    timeout: Overall wall-clock budget for the exchange.

  Returns:
    ``(evaluator, model)`` — the MockEvaluator that ran the exchange and
    the FakeModel the harness used.
  """
    made = []
    monkeypatch.setattr(spark.llm, "make_client", make_fake_client(script, made))
    server = None
    try:
        server, port = await start_server(spark.agent.solve)
        evaluator = MockEvaluator(port, workdir, cancel_after=cancel_after)
        await asyncio.wait_for(
            evaluator.run(
                task_message(instruction, workdir,
                             agent_timeout_sec=agent_timeout_sec)
            ),
            timeout=timeout,
        )
    finally:
        if server is not None:
            await stop_server(server)
    return evaluator, made[0]


@pytest.mark.usefixtures('strict_gates')
async def test_deliverable(tmp_path, monkeypatch):
    """A full run writes the deliverable and finishes with done."""
    workdir = tmp_path / "container"
    workdir.mkdir()
    script = [
        reply(text="Plan: inspect the directory, then write report.md."),
        reply(calls=[("bash", {"command": "ls -la"})]),
        reply(calls=[("write_file",
                      {"path": "report.md", "content": REPORT})]),
        reply(text=FINAL),
        reply(calls=[("read_file", {"path": "report.md"})]),
        reply(text="PASS"),
    ]
    evaluator, model = await drive(monkeypatch, script, workdir)

    assert evaluator.error is None
    assert evaluator.done is not None, "the harness must finish with done"
    # The final message is the model's summary followed by the evidence
    # footer naming the deliverable (visible to rubric judges).
    final = evaluator.done["final_message"]
    assert final.startswith(FINAL)
    assert "SPARK evidence" in final
    assert "Deliverables written: report.md" in final
    assert (workdir / "report.md").read_text() == REPORT
    assert evaluator.usages, "token usage was never reported"
    assert model.exhausted == 0, "the pipeline made more model calls than scripted"
    # The whole exchange went over the protocol, not around it.
    kinds = [r["type"] for r in evaluator.requests]
    assert "exec" in kinds and "write_file" in kinds and "read_file" in kinds


async def test_cancel_mid_run(tmp_path, monkeypatch):
    """A cancel after the first tool call still ends with a prompt done."""
    workdir = tmp_path / "container"
    workdir.mkdir()
    partial = "Partial: listed the directory; report.md is not written yet."
    script = [
        reply(text="Plan: inspect the files, then write report.md."),
        reply(calls=[("bash", {"command": "echo working"})]),
        reply(text=partial),
        reply(text="PASS"),
    ]
    evaluator, _ = await drive(
        monkeypatch, script, workdir,
        instruction="Write report.md with the results.",
        cancel_after=2,  # request 1 is the orient listing, 2 the bash call
    )

    assert evaluator.cancel_sent
    assert evaluator.error is None
    assert evaluator.done is not None, "the harness must still send done"
    assert evaluator.done["final_message"] == partial
    # Promptly: not stuck until the evaluator's post-cancel socket limit.
    assert evaluator.finished_at - evaluator.cancel_sent_at < 10


async def test_tool_failure_recovers(tmp_path, monkeypatch):
    """A failed read_file returns an error string; the run still finishes."""
    workdir = tmp_path / "container"
    workdir.mkdir()
    script = [
        reply(text="Plan: read the inputs, then write report.md."),
        reply(calls=[("read_file", {"path": "missing.txt"})]),
        reply(calls=[("write_file",
                      {"path": "report.md", "content": REPORT})]),
        reply(text=FINAL),
        reply(text="PASS"),
    ]
    evaluator, model = await drive(monkeypatch, script, workdir)

    assert evaluator.error is None
    assert evaluator.done is not None, "a tool failure must not end the task"
    assert (workdir / "report.md").read_text() == REPORT
    tool_results = [
        m["content"]
        for messages in model.messages_seen
        for m in messages
        if m.get("role") == "tool"
    ]
    errors = [c for c in tool_results if "error" in c]
    assert errors and "missing.txt" in errors[0], (
        "the model must see an error string naming the failed path"
    )


async def test_time_budget(tmp_path, monkeypatch):
    """A small agent_timeout_sec wraps the run up before the deadline."""
    workdir = tmp_path / "container"
    workdir.mkdir()
    budget = 6.0
    script = (
        [reply(text="Plan: run the checks, then write report.md.")]
        + [
            # Each reply also carries text, so a wrap-up at any point
            # still leaves a best-so-far summary for the final message.
            reply(text="Checks running.", calls=[("bash",
                                                  {"command": "sleep 0.4"})])
            for _ in range(9)
        ]
        + [reply(text=FINAL), reply(text="PASS")]
    )
    evaluator, _ = await drive(
        monkeypatch, script, workdir,
        instruction="Write report.md with the results.",
        agent_timeout_sec=budget,
        timeout=40,
    )

    assert evaluator.error is None
    assert evaluator.done is not None, "the harness must wrap up with done"
    elapsed = evaluator.finished_at - evaluator.started_at
    assert elapsed < budget, (
        f"done arrived {elapsed:.1f}s after start, past the {budget:.0f}s"
        " deadline"
    )
    assert evaluator.done["final_message"], "no best-so-far summary was sent"
    # The model really made several tool calls before the wrap-up.
    execs = [r for r in evaluator.requests if r["type"] == "exec"]
    assert len(execs) >= 4
