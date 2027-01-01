"""Regression tests for transport, token budget, and loop robustness."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import httpx
except ImportError:
    import httpx2 as httpx
import openai
import pytest

from spark import budget, context, llm, pipeline, runner

MESSAGES = [{"role": "user", "content": "hello"}]
CALL = {"id": "c1", "type": "function",
        "function": {"name": "bash", "arguments": '{"command": "true"}'}}


def response(text="ok", usage=None):
    body = {"id": "r", "created": 0, "model": "m", "object": "chat.completion",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": text}}]}
    if usage:
        body["usage"] = usage
    return openai.types.chat.ChatCompletion.construct(**body)


def error(status, message):
    request = httpx.Request("POST", "http://test/v1/chat/completions")
    return openai.APIStatusError(
        message, response=httpx.Response(status, request=request), body=None)


def make_client(monkeypatch, outcomes, stream=False):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(llm, "RETRY_WAITS", (0,))
    client = llm.ModelClient(model="test-model", effort="high", stream=stream)
    calls, queue = [], list(outcomes)

    async def create(**kwargs):
        calls.append(kwargs)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(client._client.chat.completions, "create", create)
    return client, calls


async def chunks(*deltas):
    for i, delta in enumerate(deltas):
        finish = "stop" if i == len(deltas) - 1 else None
        yield {"choices": [{"delta": delta, "finish_reason": finish}]}


def test_streamed_thinking_keeps_text_and_signature(monkeypatch):
    def part(text, sig):
        block = [{"type": "thinking", "thinking": text, "signature": sig}]
        return {"thinking_blocks": block,
                "provider_specific_fields": {"thinking_blocks": block}}

    client, _ = make_client(monkeypatch, [chunks(
        part("Let me ", ""), part("think", ""), part("", "SIG"),
        {"content": "done"})], stream=True)
    turn = asyncio.run(client.chat(MESSAGES)).turn
    want = [{"type": "thinking", "thinking": "Let me think", "signature": "SIG"}]
    assert turn["thinking_blocks"] == want
    assert turn["provider_specific_fields"]["thinking_blocks"] == want


def test_unsigned_thinking_is_dropped(monkeypatch):
    client, _ = make_client(monkeypatch, [chunks(
        {"thinking_blocks": [{"type": "thinking", "thinking": "x"}]},
        {"content": "done"})], stream=True)
    assert asyncio.run(client.chat(MESSAGES)).turn["thinking_blocks"] == []


def test_token_budget_meters_clamps_and_stops(monkeypatch):
    usage = {"prompt_tokens": 6000, "completion_tokens": 1000,
             "total_tokens": 7000, "prompt_tokens_details": {"cached_tokens": 5000}}
    client, calls = make_client(monkeypatch, [response(usage=usage)] * 2)
    client.token_budget = budget.TokenBudget(10000)
    asyncio.run(client.chat(MESSAGES))
    assert client.token_budget.used == 7000
    assert client.token_budget.reserved == 0
    asyncio.run(client.chat(MESSAGES))
    assert calls[1]["max_completion_tokens"] < 3000
    with pytest.raises(budget.TokenBudgetExhausted):
        asyncio.run(client.chat(MESSAGES))
    assert len(calls) == 2


def test_image_rejection_with_500_falls_back(monkeypatch):
    client, calls = make_client(monkeypatch, [
        error(500, "image input is not supported - hint: provide the mmproj"),
        response()])
    msg = [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}]
    assert asyncio.run(client.chat(msg)).text == "ok"
    assert calls[1]["messages"][0]["content"][0]["type"] == "text"


def test_output_cap_shrinks_and_effort_drops(monkeypatch):
    client, calls = make_client(monkeypatch, [
        error(400, "max_tokens: 32000 > 16000, which is the maximum allowed"),
        error(400, "reasoning_effort: Extra inputs are not permitted"),
        response()])
    asyncio.run(client.chat(MESSAGES))
    assert calls[1]["max_completion_tokens"] == 16000
    assert "reasoning_effort" not in calls[2]


def test_context_size_is_overflow(monkeypatch):
    client, _ = make_client(monkeypatch, [error(400, "Context size has been exceeded.")])
    with pytest.raises(llm.ContextFullError):
        asyncio.run(client.chat(MESSAGES))


def test_patient_client_outlasts_outage(monkeypatch):
    monkeypatch.setattr(llm, "OUTAGE_WAIT", 0)
    client, calls = make_client(monkeypatch, [error(503, "down")] * 3 + [response()])
    client.patient = True
    client.time_left = lambda: 5000
    assert asyncio.run(client.chat(MESSAGES)).text == "ok"
    assert len(calls) == 4


class Session:
    def __init__(self, workdir="/tmp"):
        self.workdir, self.final_message, self.logs = workdir, "", []
        self.instruction, self.mcp_servers = "Write report.md.", []

    def time_left(self):
        return None

    async def log(self, text):
        self.logs.append(text)


class Model:
    def __init__(self, *items):
        self.items, self.calls = list(items), []

    async def chat(self, messages, tools=None, **kwargs):
        self.calls.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def say(text, tool=False):
    turn = {"role": "assistant", "content": text}
    if tool:
        turn["tool_calls"] = [dict(CALL)]
    return llm.Reply(text, turn.get("tool_calls", []), "stop", None, turn)


def test_plain_tool_loop_compacts():
    ctx = context.Context("sys", "task")
    for _ in range(20):
        ctx.add({"role": "assistant", "content": "", "tool_calls": [CALL]})
        ctx.add_tool("c1", "result")
    assert asyncio.run(runner._compact(Session(), Model(say("notes")), ctx))
    assert ctx.messages[3]["role"] == "assistant"


def test_tool_crash_becomes_result(monkeypatch):
    async def boom(*a, **k):
        raise AttributeError("bad")

    monkeypatch.setattr(runner, "run_tool", boom)
    ctx = context.Context("sys", "task")
    out = asyncio.run(runner.run_role(
        Session(), Model(say("", True), say("done")), ctx, [], 0))
    assert out == "done"
    assert ctx.messages[3]["content"].startswith("error:")


def test_spent_budget_wraps_up():
    model = Model(say("summary"))
    model.token_budget = budget.TokenBudget(10000)
    model.token_budget.charge(8000)
    ctx = context.Context("sys", "task")
    ctx.token_share = 0.25
    assert asyncio.run(runner.run_role(Session(), model, ctx, [], 0)) == "summary"
    assert model.calls[0]["tool_choice"] == "none"


def test_chatter_never_replaces_completed_summary(monkeypatch):
    async def fine(*a, **k):
        return "ok"

    monkeypatch.setattr(runner, "run_tool", fine)
    ctx = context.Context("sys", "task")
    ctx.completed = "full summary"
    session = Session()
    model = Model(say("Now checking.", True), llm.ContextFullError("x"))
    out = asyncio.run(runner.run_role(session, model, ctx, [], 0, final=True))
    assert out == "full summary" and session.final_message != "Now checking."

    model = Model(say("Let me look.", True), llm.ContextFullError("x"))
    out = asyncio.run(runner.run_role(
        session, model, context.Context("s", "t"), [], 0, state={"files": set()}))
    assert out == ""


def test_failed_verifier_still_runs_checks(monkeypatch, tmp_path):
    seen = []

    async def checks(*a, **k):
        seen.append(True)
        return []

    monkeypatch.setattr(pipeline.verify, "verify_deliverables", checks)
    state = {"files": set(), "solves": [], "last_gaps": []}
    model = Model(say("plan"), say("done"), RuntimeError("outage"))
    asyncio.run(pipeline._run_pipeline(
        Session(str(tmp_path)), model, "Write report.md.", [], "", [], {}, [],
        None, None, state, lambda s: 0, lambda w: True))
    assert seen


def test_untouched_starter_file_triggers_heartbeat(monkeypatch, tmp_path):
    import subprocess
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "solution.py").write_text("# starter\n")
    task = "## Expected output\nSubmit `output/solution.py`."
    assert pipeline.verify.instruction_paths(task, str(tmp_path))

    class Shell(Session):
        left = 4000.0

        def time_left(self):
            return self.left

        async def exec(self, command, timeout_sec=120):
            done = subprocess.run(["bash", "-c", command], cwd=self.workdir,
                                  capture_output=True, text=True)
            return {"exit_code": done.returncode, "output": done.stdout}

    session, notes = Shell(str(tmp_path)), []

    async def role(sess, client, ctx, tools, until, final=False, heartbeat=None, **k):
        if heartbeat:
            notes.append(ctx.messages[1]["content"])
            sess.left = 2000.0
            notes.append(await heartbeat())
        return "PASS"

    async def checks(*a, **k):
        return []

    monkeypatch.setattr(pipeline, "run_role", role)
    monkeypatch.setattr(pipeline.verify, "verify_deliverables", checks)
    state = {"files": set(), "solves": [], "last_gaps": []}
    asyncio.run(pipeline._run_pipeline(
        session, Model(), task, ["output/solution.py"], "", [], {}, [], None, None, state,
        lambda s: 4000 * s, lambda w: True))
    assert "Starter files" in notes[0]
    assert "NOW" in notes[1]


def test_dev_time_cap_only_shortens():
    session = Session()
    budget.cap_clock(session, 0)
    assert session.time_left() is None
    budget.cap_clock(session, 100)
    assert 0 < session.time_left() <= 100


def test_finish_guard_sends_worker_back_twice():
    async def guard(_):
        return "write the file"

    ctx = context.Context("sys", "task")
    ctx.finish_guard = guard
    model = Model(say("a"), say("b"), say("c"))
    assert asyncio.run(runner.run_role(Session(), model, ctx, [], 0)) == "c"


def test_guard_clears_once_file_changes(monkeypatch, tmp_path):
    import subprocess
    (tmp_path / "output").mkdir()
    target = tmp_path / "output" / "solution.py"
    target.write_text("# starter\n")
    task = "## Expected output\nSubmit `output/solution.py`."

    class Shell(Session):
        async def exec(self, command, timeout_sec=120):
            done = subprocess.run(["bash", "-c", command], cwd=self.workdir,
                                  capture_output=True, text=True)
            return {"exit_code": done.returncode, "output": done.stdout}

    seen = []

    async def role(sess, client, ctx, tools, until, final=False, **k):
        if final:
            seen.append(ctx.messages[1]["content"])
            seen.append(await ctx.finish_guard("x"))
            target.write_text("print('built')\n")
            seen.append(await ctx.finish_guard("x"))
            return "done"
        return "PASS" if seen else '<tool_call>{"name": "bash", "arguments": {}}</tool_call>'

    async def checks(*a, **k):
        return []

    monkeypatch.setattr(pipeline, "run_role", role)
    monkeypatch.setattr(pipeline.verify, "verify_deliverables", checks)
    state = {"files": set(), "solves": [], "last_gaps": []}
    asyncio.run(pipeline._run_pipeline(
        Shell(str(tmp_path)), Model(), task, ["output/solution.py"], "", [], {},
        [], None, None, state, lambda s: 0, lambda w: True))
    assert "## Plan" not in seen[0]
    assert "solution.py" in seen[1] and seen[2] is None
