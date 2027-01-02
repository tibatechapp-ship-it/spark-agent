"""Regression tests for the fixes taken from the external review triage."""

import asyncio
import hashlib
import json
import zipfile

import pytest

from conftest import FakeModel, FakeSession, reply
from scripts.ple import download_ple_tasks
from spark import (checkpoint, context, documents, engineering, engverify,
                   ledger, pipeline, runner)
from test_download_ple_tasks import _files, _mock_hub

REL = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def run(coro):
    return asyncio.run(coro)


def drive(session, model, clg=None):
    state = {"files": set(), "solves": [], "last_gaps": []}
    out = run(pipeline._run_pipeline(
        session, model, session.instruction, [], "", [], {}, [],
        None, clg, state, lambda s: 0, lambda w: True))
    return out, state


def write(path, content):
    return reply(calls=[("write_file", {"path": path, "content": content})])


def workbook(path, cells, styles=None, pr=""):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {REL}>{pr}<sheets>'
                   '<sheet name="S" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship'
                   ' Id="rId1" Target="worksheets/s1.xml"/></Relationships>')
        z.writestr("xl/worksheets/s1.xml",
                   f"<worksheet><sheetData><row>{cells}</row></sheetData></worksheet>")
        if styles:
            z.writestr("xl/styles.xml", styles)


def extract(tmp_path, name):
    return run(documents.extract(FakeSession(workdir=tmp_path), name))


def test_last_fix_round_gets_a_structural_check(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "MAX_FIX_ROUNDS", 1)
    session = FakeSession(workdir=tmp_path, instruction="Write output/r.json")
    model = FakeModel([
        reply("plan"), write("output/r.json", '{"a": 1}'), reply("First summary."),
        reply("1. add a table"), write("output/t.json", "{oops"),
        reply("Second summary.")])
    out, state = drive(session, model)
    assert state["fix_rounds"][-1]["final_check_gaps"] == 1
    assert any(ln.startswith("final_check:") and "t.json" in ln for ln in session.logs)
    assert "final_check" not in out and model.exhausted == 0


def test_final_check_reports_only_required_missing_files(tmp_path):
    session = FakeSession(workdir=tmp_path)
    assert run(checkpoint.inspect(session, ["a.md", "b.md"], ["a.md"])) == ["missing: a.md"]


STYLES = ('<styleSheet><numFmts><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm"/>'
          '<numFmt numFmtId="165" formatCode="0.0 &quot;days&quot;"/></numFmts>'
          '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="10"/>'
          '<xf numFmtId="164"/><xf numFmtId="165"/><xf numFmtId="46"/></cellXfs></styleSheet>')


def test_xlsx_dates_and_percentages_are_annotated(tmp_path):
    cells = "".join(f'<c r="A{i}" s="{i}"><v>{v}</v></c>' for i, v in
                    enumerate([7, 45000, 0.25, 45000.5, 3, 1.5]))
    workbook(tmp_path / "b.xlsx", cells, STYLES)
    text = extract(tmp_path, "b.xlsx")
    for want in ("A0=7\t", "A1=45000 (2023-03-15)", "A2=0.25 (25%)",
                 "A3=45000.5 (2023-03-15 12:00:00)", "A4=3\t", "A5=1.5 (36:00:00)"):
        assert want in text
    workbook(tmp_path / "c.xlsx", '<c r="A1" s="1"><v>0</v></c>', STYLES,
             '<workbookPr date1904="1"/>')
    assert "A1=0 (1904-01-01)" in extract(tmp_path, "c.xlsx")
    workbook(tmp_path / "d.xlsx", '<c r="A1" s="1"><v>5</v></c>', "<broken")
    assert "A1=5" in extract(tmp_path, "d.xlsx")


def test_truncated_documents_say_so(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "_SCRIPT",
                        documents._SCRIPT.replace("8_000_000", "10"))
    workbook(tmp_path / "b.xlsx", '<c r="A1"><v>12345</v></c>')
    text = extract(tmp_path, "b.xlsx")
    assert text.startswith("[truncated: only the first 10 of")
    assert text.rstrip().endswith("characters were extracted]")


@pytest.mark.parametrize("limit,message", [
    ("20_000", "too many members"), ("256_000_000", "too large in total")])
def test_archive_limits(tmp_path, monkeypatch, limit, message):
    monkeypatch.setattr(documents, "_SCRIPT",
                        documents._SCRIPT.replace(limit, "2"))
    workbook(tmp_path / "b.xlsx", '<c r="A1"><v>1</v></c>')
    with pytest.raises(ValueError, match=message):
        extract(tmp_path, "b.xlsx")


def test_docx_tables_headers_and_pptx_notes(tmp_path):
    def p(t):
        return f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>"
    with zipfile.ZipFile(tmp_path / "s.docx", "w") as z:
        z.writestr("word/header1.xml", f"<w:hdr {W}>{p('Rev C')}</w:hdr>")
        z.writestr("word/document.xml", f"<w:document {W}><w:body><w:tbl><w:tr>"
                   f"<w:tc>{p('Span')}</w:tc><w:tc>{p('6 m')}</w:tc></w:tr></w:tbl>"
                   "<w:p><w:del><w:r><w:delText>old</w:delText></w:r></w:del></w:p>"
                   "</w:body></w:document>")
    doc = extract(tmp_path, "s.docx")
    assert "[header1] Rev C" in doc and "Span | 6 m" in doc and "[deleted: old]" in doc
    with zipfile.ZipFile(tmp_path / "d.pptx", "w") as z:
        for n in (10, 2):
            z.writestr(f"ppt/slides/slide{n}.xml", f"<s><p><t>slide {n}</t></p></s>")
        z.writestr("ppt/notesSlides/notesSlide2.xml", "<s><p><t>aside</t></p></s>")
    deck = extract(tmp_path, "d.pptx")
    assert deck.index("slide 2") < deck.index("slide 10")
    assert "[notesSlide2] aside" in deck


def _plan_only(tmp_path, fix):
    session = FakeSession(workdir=tmp_path, instruction="Prepare the results.")
    model = FakeModel([
        reply("Deliverable: output/r.json"), write("output/r.json", '{"a": 1}'),
        reply("First summary."), reply("1. a should be 2"), fix,
        reply("Second summary."), reply("PASS")])
    return drive(session, model)


def test_plan_only_deliverable_is_restored_when_broken(tmp_path):
    _, state = _plan_only(tmp_path, write("output/r.json", "{oops"))
    assert (tmp_path / "output" / "r.json").read_text() == '{"a": 1}'
    assert state["fix_rounds"][0]["restored"] == 1


def test_plan_only_deliverable_may_be_deleted(tmp_path):
    _, state = _plan_only(tmp_path, reply(calls=[("bash", {"command": "rm output/r.json"})]))
    assert not (tmp_path / "output" / "r.json").exists()
    assert "restored" not in state["fix_rounds"][0]


def test_task_digest_is_enforced(tmp_path, monkeypatch):
    manifest, env_file = _files(tmp_path)
    _mock_hub(monkeypatch, "hf-test")
    inner = hashlib.sha256(b"version = 1\n").hexdigest()
    good = hashlib.sha256(f"{inner}  task.toml\n".encode()).hexdigest()
    data = json.loads(manifest.read_text())
    data["tasks"][0]["sha256"] = good
    manifest.write_text(json.dumps(data))
    download_ple_tasks.download(manifest, env_file, tmp_path / "ds")
    data["tasks"][0]["sha256"] = "0" * 64
    manifest.write_text(json.dumps(data))
    with pytest.raises(RuntimeError, match="sha256 expected"):
        download_ple_tasks.download(manifest, env_file, tmp_path / "ds")


def test_pinned_facts_survive_repeated_compactions(tmp_path):
    ctx = context.Context("s", "u")
    ctx.pinned = lambda: "Expected deliverables: out/x.md"
    session = FakeSession(workdir=tmp_path)
    for n in range(4):
        for i in range(20):
            ctx.add({"role": "assistant", "content": "a"})
            ctx.add_tool(str(i), "ok")
        model = FakeModel([reply("notes without facts")])
        assert run(runner._compact(session, model, ctx) if n % 2
                   else ctx.compact(model, force=True))
        assert ctx.messages[2]["content"].count("out/x.md") == 1


def test_hidden_pinned_constraints_are_counted(tmp_path, monkeypatch):
    clg = ledger.ConstraintLedger()
    for i in range(42):
        clg.record(f"c{i}", "limit", status="pass")
    seen = []

    async def role(_s, _c, ctx, *_a, **_k):
        seen.append(ctx.pinned() if ctx.pinned else "")
        return "PASS"

    monkeypatch.setattr(pipeline, "run_role", role)
    drive(FakeSession(workdir=tmp_path, instruction="Answer."), FakeModel([]), clg)
    assert any("2 more constraint(s) not shown" in s for s in seen)


SOIL = {"c": 1e4, "q_sur": 2e4, "gamma": 18000.0, "B": 2.0, "phi_deg": 30.0,
        "q_applied": 1.5e5}
HX = {"m_dot": 2.0, "cp": 4180.0, "T_h_in": 360.0, "T_h_out": 330.0,
      "T_c_in": 290.0, "T_c_out": 310.0, "U": 500.0, "counterflow": 1.0}


def _scaled(problem, inp, **scale):
    out = engineering.TOOLS[problem]["fn"](**inp)
    assert engverify.verify(problem, inp, out)[1]
    for key, k in scale.items():
        out[key] *= k
    return out


def test_consistent_but_wrong_results_are_caught():
    out = _scaled("orifice_flow", {"Cd": 0.62, "D": 0.05, "H": 2.0}, Q=0.8, v_jet=0.8)
    assert not engverify.verify("orifice_flow", {"Cd": 0.62, "D": 0.05, "H": 2.0}, out)[1]
    assert not engverify.verify("lmtd_heat_exchanger", HX, _scaled(
        "lmtd_heat_exchanger", HX, Q=2, UA=2, A_req=2))[1]
    assert not engverify.verify("lmtd_heat_exchanger", HX, _scaled(
        "lmtd_heat_exchanger", HX, LMTD=0.8, UA=1.25, A_req=1.25))[1]
    pipe = {"D": 0.1, "L": 100.0, "Q": 0.02, "rho": 1000.0, "mu": 0.001, "eps": 4.5e-5}
    assert not engverify.verify("pipe_headloss", pipe, _scaled("pipe_headloss", pipe, Re=1.01))[1]
    out = _scaled("terzaghi_bearing", SOIL, N_gamma=0.5)
    out["q_ult"] = (SOIL["c"] * out["N_c"] + SOIL["q_sur"] * out["N_q"]
                    + 0.5 * SOIL["gamma"] * SOIL["B"] * out["N_gamma"])
    out["q_net"], out["FS"] = out["q_ult"] - SOIL["q_sur"], out["q_ult"] / SOIL["q_applied"]
    assert not engverify.verify("terzaghi_bearing", SOIL, out)[1]


def test_new_checks_accept_edge_inputs():
    _scaled("lmtd_heat_exchanger", {**HX, "T_c_out": 320.0})
    _scaled("lmtd_heat_exchanger", {**HX, "counterflow": 0.0})
    _scaled("terzaghi_bearing", {**SOIL, "c": 0.0, "phi_deg": 0.0})
    _scaled("terzaghi_bearing", {**SOIL, "phi_deg": 1e-6})


@pytest.mark.parametrize("decl", [
    b"<!DOCTYPE foo>",
    b"<!doctype foo>",
    b"<!  ENTITY x \"1\">",
    b"<!\tentity x \"1\">",
])
def test_documents_refuse_dtd_case_and_whitespace(tmp_path, decl):
    with zipfile.ZipFile(tmp_path / "dtd.docx", "w") as z:
        z.writestr("word/document.xml", decl + f"<w:document {W}/>".encode())
    with pytest.raises(ValueError, match="refusing XML with a DTD"):
        extract(tmp_path, "dtd.docx")
