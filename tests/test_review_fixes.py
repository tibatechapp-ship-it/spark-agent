"""Regression tests for the stage-by-stage review fixes."""

import asyncio
import json
import struct
import zlib

import pytest

from conftest import FakeModel, FakeSession, reply
from spark import (context, discovery, gates, ledger, llm, pipeline, runner,
                   tools, units, verify, vision)


def run(coro):
    return asyncio.run(coro)


def tool(session, name, **kw):
    state = kw.pop("state", None)
    return run(tools.run_tool(
        session, {"name": name, "arguments": json.dumps(kw)}, state=state))


def drive(session, model, paths=(), state=None):
    state = state if state is not None else {
        "files": set(), "solves": [], "last_gaps": []}
    out = run(pipeline._run_pipeline(
        session, model, session.instruction, list(paths), "", [], {}, [],
        None, None, state, lambda s: 0, lambda w: True))
    return out, state


def png(shade):
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body)))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes([0, shade])))
            + chunk(b"IEND", b""))


def test_bracketed_files_are_indexed(tmp_path):
    paths = [f"f{i}.txt" for i in range(16)] + ["data.json"]
    for p in paths[:-1]:
        (tmp_path / p).write_text("unrelated notes")
    (tmp_path / "data.json").write_text('[{"turbine": "gearbox"}]')
    session = FakeSession(workdir=tmp_path, instruction="Assess the gearbox.")
    model = FakeModel([reply("plan"), reply("Done."), reply("PASS")])
    drive(session, model, paths)
    assert "most relevant to this task\ndata.json" in model.messages_seen[1][1]["content"]
    assert discovery.is_placeholder(run(discovery.preview(session, "nope.txt")))


def test_named_json_answer_survives():
    assert gates.final_message_usable('{"name": "Pump A", "head_m": 12}')
    assert not gates.final_message_usable(
        '{"name": "bash", "arguments": {"command": "ls"}}')


def test_defect_before_trailing_pass_is_not_pass():
    assert not pipeline._is_pass("The load table is missing.\nPASS")
    assert pipeline._is_pass("All requirements checked.\nPASS")


def test_fallback_summary_has_no_diagnostics(tmp_path):
    session = FakeSession(workdir=tmp_path, instruction="Write report.md")
    model = FakeModel([reply("plan"), reply(calls=[
        ("write_file", {"path": "report.md", "content": "ok"}),
        ("solve_engineering", {"problem": "nope", "params": {}})])]
        + [reply("")] * 4 + [reply("PASS")])
    out, _ = drive(session, model)
    assert "report.md" in out and "do not trust" not in out


def test_scratch_files_do_not_count_as_delivery():
    assert pipeline._real_files({"files": {"/tmp/a.py", "out/r.md"}}) == {"out/r.md"}


def test_regenerated_image_is_reread(tmp_path):
    vision.clear_cache()
    session = FakeSession(workdir=tmp_path)
    state = {"files": set(), "solves": []}
    assert "failed" in tool(session, "inspect_visual", path="p.png", state=state)
    (tmp_path / "p.png").write_bytes(png(0))
    tool(session, "inspect_visual", path="p.png", state=state)
    (tmp_path / "q.png").write_bytes(png(255))
    tool(session, "bash", command="cp q.png p.png", state=state)
    tool(session, "inspect_visual", path="p.png", state=state)
    first, second = state["pending_images"]
    assert first["block"] != second["block"]


def test_string_timeout_is_honored(tmp_path):
    session = FakeSession(workdir=tmp_path)
    seen = []

    async def fake(command, timeout_sec=120):
        seen.append(timeout_sec)
        return {"exit_code": 0, "output": ""}

    session.exec = fake
    tool(session, "bash", command="ls", timeout_sec="300")
    session.time_left = lambda: 500
    tool(session, "bash", command="ls", timeout_sec=600, state={"wrap_at": 240})
    assert seen == [300, 260]


def test_compaction_respects_the_stage_deadline(tmp_path, monkeypatch):
    async def slow(*_a, **_k):
        await asyncio.sleep(30)

    monkeypatch.setattr(runner, "_compact", slow)
    monkeypatch.setattr(runner, "COMPACT_TOKENS", 100)
    session = FakeSession(workdir=tmp_path, agent_timeout_sec=100.5)
    model = FakeModel([reply(calls=[("bash", {"command": "true"})]), reply("end")])
    out = run(asyncio.wait_for(runner.run_role(
        session, model, context.Context("s", "u"), tools.TOOLS, 100), 10))
    assert out == "end"


def test_more_overflow_wordings():
    assert llm.CONTEXT_FULL.search("Too many tokens in request")


def test_unsearched_names_are_not_missing(tmp_path):
    names = [f"f{i}.md" for i in range(25)]
    for n in names:
        (tmp_path / n).write_text("x")
    assert run(verify._missing_anywhere(FakeSession(workdir=tmp_path), names)) == []


def test_spaced_citation_and_pytest_suite(tmp_path):
    (tmp_path / "Site Plan.pdf").write_text("x")
    session = FakeSession(workdir=tmp_path)
    assert run(gates.citation_gaps(session, [], "Cite your sources.",
                                   "See Site Plan.pdf.")) == []
    (tmp_path / "test_a.py").write_text("def test_a():\n    assert True\n")
    assert run(gates.red_test_gaps(session, ["test_a.py"], "Add tests.")) == []


def test_soft_findings_are_hints(tmp_path):
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "r.md").write_text("Owner approval: TBD")
    (tmp_path / "output" / "d.json").write_text('{"len_m": "3"}')
    state = {"files": set(), "solves": []}
    task = "Write output/r.md and output/d.json"
    session = FakeSession(workdir=tmp_path)
    assert run(verify.verify_deliverables(
        session, task, task, instruction=task, state=state)) == []
    assert len(state["advisories"]) == 2
    (tmp_path / "output" / "d.json").write_text("{broken")
    assert run(verify.verify_deliverables(
        session, task, task, instruction=task, state=state))
    assert run(verify.verify_deliverables(
        session, "", "Answer: 42", instruction="What is it?", state=state)) == []


def test_common_units_count_in_prose():
    text = "The span is 12 m. " + "Plain narrative text. " * 120
    assert verify.content_gap_problems(text, "r.md", "design the span") == []


@pytest.mark.parametrize("value,src,dst,want", [
    (100, "degC", "°F", 212), (0, "C", "K", 273.15), (1, "kip-ft", "kN*m", 1.3558),
    (1, "acre", "ha", 0.4047), (10, "ft2", "in2", 1440)])
def test_more_units(tmp_path, value, src, dst, want):
    out = tool(FakeSession(workdir=tmp_path), "check_units", value=value,
               from_unit=src, to_unit=dst)
    assert json.loads(out)["value"] == pytest.approx(want, abs=1e-3)


def test_solver_accepts_thermal_units(tmp_path):
    session = FakeSession(workdir=tmp_path)

    def q(v, u):
        return {"value": v, "unit": u}

    tagged = json.loads(tool(session, "solve_engineering", problem="fds_mesh_ratio",
                             params={"Q_kW": q(1, "MW"), "dx": 0.1, "rho": 1.2,
                                     "cp": q(1.005, "kJ/(kg·K)"),
                                     "T_inf": q(20, "degC")}))
    bare = json.loads(tool(session, "solve_engineering", problem="fds_mesh_ratio",
                           params=json.dumps({"Q_kW": 1000, "dx": 0.1, "rho": 1.2,
                                              "cp": 1005, "T_inf": 293.15})))
    assert tagged["answer_si"]["D_star"] == pytest.approx(bare["answer_si"]["D_star"])
    with pytest.raises(units.UnitError):
        units.convert_temperature(1, "degC", "m")


def test_ledger_keys_and_aliases():
    lg = ledger.FactLedger()
    lg.add("100", "a", unit="degC", quantity="t_in")
    lg.add("212", "b", unit="degF", quantity="t_in")
    assert lg.keyed_conflicts() == [] and "t_in" in lg.render()
    assert ledger.ConstraintLedger().record("c", "d", status="Passed").status == "pass"


def test_broken_fix_is_rolled_back(tmp_path):
    task = "Write output/r.json"
    session = FakeSession(workdir=tmp_path, instruction=task)
    model = FakeModel([
        reply("plan"),
        reply(calls=[("write_file", {"path": "output/r.json", "content": '{"a": 1}'})]),
        reply("First summary for output/r.json"),
        reply("1. a should be 2"),
        reply(calls=[("write_file", {"path": "output/r.json", "content": "{oops"})]),
        reply("Second summary for output/r.json"),
        reply(calls=[("read_file", {"path": "output/r.json"})]),
        reply("PASS")])
    out, state = drive(session, model)
    assert (tmp_path / "output" / "r.json").read_text() == '{"a": 1}'
    assert out.startswith("First summary") and state["fix_rounds"][0]["restored"] == 1


def test_failed_worker_restarts_once(tmp_path):
    class Script:
        def __init__(self, script):  # pylint: disable=super-init-not-called
            self.inner, self.effort = FakeModel(script), "max"

        async def chat(self, messages, tools=None, **_kw):
            item = self.inner.script[self.inner.calls] if (
                self.inner.calls < len(self.inner.script)) else None
            if isinstance(item, Exception):
                self.inner.calls += 1
                raise item
            return await self.inner.chat(messages, tools)

    bad = RuntimeError("rejected")
    bad.status_code = 400
    model = type("C", (Script, llm.ModelClient), {})(
        [reply("plan"), *[bad] * (runner.MAX_RECOVERIES + 1), reply("Recovered answer."), reply("PASS")])
    session = FakeSession(workdir=tmp_path, instruction="Answer the question.")
    out, _ = drive(session, model)
    assert out == "Recovered answer."
    assert "## Resuming" in model.inner.messages_seen[1][1]["content"]


def test_pinned_state_survives_compaction(tmp_path):
    ctx = context.Context("s", "u")
    ctx.pinned = lambda: "Expected deliverables: out/x.md"
    for i in range(20):
        ctx.add({"role": "assistant", "content": "a"})
        ctx.add_tool(str(i), "ok")
    assert run(runner._compact(FakeSession(workdir=tmp_path),
                               FakeModel([reply("notes")]), ctx))
    assert "out/x.md" in ctx.messages[2]["content"]


def test_read_document_shows_hidden_content(tmp_path):
    import zipfile
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    with zipfile.ZipFile(tmp_path / "s.docx", "w") as z:
        z.writestr("word/document.xml", f"<w:document {w}><w:body><w:p><w:r><w:t>Load </w:t></w:r>"
                   "<w:ins><w:r><w:t>5 kPa</w:t></w:r></w:ins></w:p></w:body></w:document>")
        z.writestr("word/comments.xml", f"<w:comments {w}><w:comment><w:p><w:r><w:t>check</w:t>"
                   "</w:r></w:p></w:comment></w:comments>")
    r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    with zipfile.ZipFile(tmp_path / "b.xlsx", "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {r}><sheets><sheet name="Rates" '
                   'state="hidden" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships><Relationship Id="rId1" Target="worksheets/s1.xml"/></Relationships>')
        z.writestr("xl/worksheets/s1.xml", '<worksheet><sheetData><row><c r="A1"><f>1+1</f>'
                   "<v>2</v></c></row></sheetData></worksheet>")
    session = FakeSession(workdir=tmp_path)
    doc = tool(session, "read_document", path="s.docx")
    assert "[inserted: 5 kPa]" in doc and "check" in doc
    book = tool(session, "read_document", path="b.xlsx")
    assert "Rates (hidden)" in book and "A1=2 [=1+1]" in book
    assert tool(session, "read_document", path="none.docx").startswith("error:")
