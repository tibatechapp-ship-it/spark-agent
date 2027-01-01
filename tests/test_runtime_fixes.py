"""Regression tests for the runtime and verification fixes."""

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

from conftest import FakeModel, FakeSession, reply
from spark import (context, disciplines, discovery, engineering, ledger, llm,
                   mcp, pipeline, runner, tools, verify)


def tool(session, name, **kw):
    opts = {k: kw.pop(k) for k in ("state", "mcp_catalog", "ledger") if k in kw}
    return asyncio.run(tools.run_tool(
        session, {"name": name, "arguments": json.dumps(kw)}, **opts))


class _Script:
    def __init__(self, script):  # pylint: disable=super-init-not-called
        self.script, self.effort, self.seen = list(script), "max", []

    async def chat(self, messages, tools=None, **kw):
        self.seen.append((list(messages), tools, kw))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def Client(script):  # pylint: disable=invalid-name
    # Built late: other tests reload spark.llm.
    return type("Client", (_Script, llm.ModelClient), {})(script)


def test_compaction_waits_after_hidden_reasoning(monkeypatch, tmp_path):
    (tmp_path / "a.txt").write_text("x" * 5000)
    monkeypatch.setattr(runner, "COMPACT_TOKENS", 100000)
    calls = []

    async def fake(*_a, **_k):
        calls.append(1)
        return True

    monkeypatch.setattr(runner, "_compact", fake)
    script = [reply(calls=[("read_file", {"path": "a.txt"})], usage=(120000, 10, 0))
              for _ in range(8)] + [reply("done")]
    ctx = context.Context("s", "u")
    asyncio.run(runner.run_role(FakeSession(workdir=tmp_path), FakeModel(script),
                                ctx, tools.TOOLS, 0))
    assert len(calls) == 1


def test_notes_are_written_inside_the_conversation(tmp_path):
    ctx = context.Context("s", "u")
    for i in range(20):
        ctx.add({"role": "assistant", "content": "", "thinking_blocks": [{"signature": "s"}],
                 "tool_calls": [{"id": str(i), "function": {"name": "bash", "arguments": "{}"}}]})
        ctx.add_tool(str(i), "ok")
    client = Client([reply("kept notes")])
    assert asyncio.run(runner._compact(FakeSession(workdir=tmp_path), client, ctx,
                                       tools=tools.TOOLS, need=1000))
    sent, sent_tools, kw = client.seen[0]
    assert sent[2]["thinking_blocks"] and sent_tools and kw["tool_choice"] == "none"
    assert "kept notes" in ctx.messages[2]["content"]


def test_rejected_call_recovers_and_cutoff_calms(tmp_path):
    bad = RuntimeError("bad request")
    bad.status_code = 400
    client = Client([bad, reply("", finish_reason="length"), reply("done")])
    out = asyncio.run(runner.run_role(FakeSession(workdir=tmp_path), client,
                                      context.Context("s", "u"), tools.TOOLS, 0))
    assert out == "done" and client.seen[2][2]["effort"] == "medium"
    denied = RuntimeError("no key")
    denied.status_code = 401
    with pytest.raises(RuntimeError):
        asyncio.run(runner.run_role(FakeSession(workdir=tmp_path), Client([denied]),
                                    context.Context("s", "u"), tools.TOOLS, 0))


def test_cache_mark_survives_images():
    ctx = context.Context("s", "u")
    ctx.add({"role": "user", "content": [{"type": "text", "text": "look"},
                                         {"type": "image_url", "image_url": {}}]})
    assert "cache_control" in ctx.marked(claude=True)[-1]["content"][0]
    assert "cache_control" not in ctx.messages[-1]["content"][0]


def catalog():
    out = [("cad", {"name": f"create_feeder_{i}", "description": "feeder load study"})
           for i in range(40)]
    schema = {"type": "object", "properties": {"path": {"type": "string"}}}
    for server, name in (("pdfs", "read_pdf_pages"), ("excel", "read_tab"),
                         ("mail", "send_mail"), ("mail", "read_mail")):
        out.append((server, {"name": name, "description": "x", "inputSchema": schema}))
    return out


def test_mcp_selection_keeps_readers_and_schemas(tmp_path):
    chosen = {t["name"] for _, t in mcp.select(catalog(), "feeder load study", k=30)}
    assert {"read_pdf_pages", "read_tab", "read_mail"} <= chosen
    session = FakeSession(workdir=tmp_path)
    found = json.loads(tool(session, "mcp_find", query="read_tab", mcp_catalog=catalog()))
    assert found[0]["tool"] == "read_tab" and "path" in found[0]["parameters"]["properties"]
    _, mapping, readers = pipeline._reader_tools(session, catalog(), "feeder")
    assert len(mapping) == 3
    refused = tool(session, "mcp_call", server="mail", tool="send_mail",
                   state={"mcp_read_only": True}, mcp_catalog=readers)
    assert "read-only" in refused


def test_planner_and_reviewer_get_readers(monkeypatch, tmp_path):
    async def fake_call(*_a):
        return "mail body"

    monkeypatch.setattr(mcp, "call", fake_call)
    pairs = [("mail", {"name": "read_mail"})]
    session = FakeSession(workdir=tmp_path, instruction="Reply to the mail.")
    defs = mcp.to_openai_tools(pairs, session=session)
    name = defs[0]["function"]["name"]
    offered = []
    model = FakeModel([reply(calls=[(name, {})]), reply("plan"), reply("Answer: no."),
                       reply(calls=[(name, {})]), reply("**Verdict:** PASS")])
    chat = model.chat

    async def spy(messages, tools=None, **kw):
        offered.append([t["function"]["name"] for t in tools])
        return await chat(messages, tools, **kw)

    model.chat = spy
    state = {"files": set(), "solves": [], "last_gaps": [], "mcp": True}
    out = asyncio.run(pipeline._run_pipeline(
        session, model, session.instruction, [], "", defs, {name: pairs[0]},
        [("mail", {"name": "read_mail"})], None, None, state,
        lambda s: 0, lambda w: True))
    assert "inspect_visual" in offered[0] and name in offered[0] and name in offered[-1]
    assert out == "Answer: no." and state["fix_rounds"][-1]["disposition"] == "pass"


def test_paged_reads_and_append(tmp_path):
    session = FakeSession(workdir=tmp_path)
    body = "".join(f"{i:07d}\n" for i in range(6000))
    tool(session, "write_file", path="big.txt", content=body[:30000])
    tool(session, "write_file", path="big.txt", content=body[30000:], append=True)
    assert "offset=0" in tool(session, "read_file", path="big.txt")
    got, offset = "", 0
    while True:
        head, page = tool(session, "read_file", path="big.txt", offset=offset).split("\n", 1)
        got += page
        if "end of file" in head:
            break
        offset = int(head.split("offset=")[1].rstrip("]"))
    assert got == body


def test_listing_covers_every_folder():
    paths = [f"a/{i:03}.txt" for i in range(200)] + ["z/spec.pdf"]
    text = discovery.listing(paths)
    assert "z/spec.pdf" in text and "of 201 files" in text


@pytest.mark.parametrize("text", ["`PASS`", "Verdict: PASS", "## PASS",
                                  "PASS\nAll deliverables are complete.",
                                  "PASS - no gaps found"])
def test_pass_variants(text):
    assert pipeline._is_pass(text)


@pytest.mark.parametrize("text", ["PASS\n1. totals differ", "PASS but totals differ",
                                  "Verdict: FAIL", "Passing grade unclear",
                                  "PASS\nThe load is missing."])
def test_non_pass(text):
    assert not pipeline._is_pass(text)


def test_heuristic_gaps_become_hints(tmp_path):
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "r.md").write_text("The result is complete and final.")
    clg = ledger.ConstraintLedger()
    clg.record("c1", "interlock", status="fail")
    clg.record("c2", "existing violation", kind="finding", status="fail")
    state = {"files": set(), "solves": []}
    gaps = asyncio.run(verify.verify_deliverables(
        FakeSession(workdir=tmp_path), "Write output/guess.md and output/r.md",
        "Wrote output/r.md", instruction="Write the report to output/r.md.",
        constraint_ledger=clg, state=state))
    assert gaps == []
    assert len(state["advisories"]) == 1 and "[c1]" in state["advisories"][0]


def test_ledger_conflicts(tmp_path):
    lg = ledger.FactLedger()
    lg.add("10", "a.pdf", "p1")
    lg.add("20", "a.pdf", "p1")
    lg.add("5", "a.pdf", quantity="load")
    lg.add("6", "b.pdf", quantity="load")
    assert len(lg.keyed_conflicts()) == 1
    tool(FakeSession(workdir=tmp_path), "record_fact", ledger=lg, value="6",
         source="b.pdf", quantity="load", resolves=True)
    assert lg.keyed_conflicts() == []


def test_clearance_modes():
    boxes = [dict(name="a", x0=0, y0=0, z0=0, x1=1, y1=1, z1=1),
             dict(name="b", x0=1.8, y0=1.8, z0=0, x1=3, y1=3, z1=1)]
    assert engineering.aabb_clash_check(boxes, 1.0)["ok"]
    assert not engineering.aabb_clash_check(boxes, 1.0, mode="axis")["ok"]
    assert engineering.aabb_clash_check(boxes, 1.0, mode="facing")["ok"]
    assert "override" in disciplines.multi_guidance_for("steel beam deflection")


def test_ablation_report(tmp_path):
    path = Path(__file__).resolve().parent.parent / "scripts" / "ablation.py"
    spec = importlib.util.spec_from_file_location("ablation", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cfg = mod.with_env('name: x\nenv:\n  A: "1"\n', "y", {"A": "2"})
    assert cfg == 'name: y\nenv:\n  A: "2"\n'
    for name, score in (("full", 0.6), ("no-plan", 0.4)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "results.json").write_text(json.dumps({"model": "m", "tasks": [
            {"id": "t", "measured": True, "score": score, "tokens": {"input": 10}}]}))
    assert "-0.200" in mod.report(tmp_path)
