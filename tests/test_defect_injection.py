"""Injected-defect verification suite (ROADMAP W2) and fix-round economics.

Measures two properties against real temp files and ``FakeSession``:
1. Defect catch rate on known-defective deliverables (acceptance >= 90%).
2. False-positive rate on clean control deliverables (target 0%).

Also verifies the validated XLSX/DOCX builder recipes in the worker prompt
and the fix-round deduplication and economics logging helpers in spark.agent.
"""

import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # pylint: disable=wrong-import-position

from conftest import FakeSession  # pylint: disable=wrong-import-position
from test_agent import FakeModel, FakeSession as AgentFakeSession, reply, tool_call  # pylint: disable=wrong-import-position
from spark import agent, prompts  # pylint: disable=wrong-import-position
from spark import llm as llm_mod  # pylint: disable=wrong-import-position
from spark.ledger import ConstraintLedger  # pylint: disable=wrong-import-position
from spark.verify import verify_deliverables  # pylint: disable=wrong-import-position


def _make_xlsx(cell_xml):
    """Builds a minimal valid XLSX ZIP archive with custom sheet1 XML."""
    buf = io.BytesIO()
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{cell_xml}</sheetData></worksheet>'
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml",
                    '<workbook xmlns="http://schemas.openxmlformats.org/'
                    'spreadsheetml/2006/main"/>')
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def _make_docx(body_text):
    """Builds a minimal valid DOCX ZIP archive containing body_text."""
    buf = io.BytesIO()
    doc = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body><w:p><w:r><w:t>{body_text}</w:t></w:r></w:p></w:body></w:document>'
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", doc)
    return buf.getvalue()


def _make_zip(entries):
    """Builds a valid ZIP archive from a dict of filename -> bytes/str."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _make_corrupt_zip():
    """Builds a ZIP buffer with a flipped payload byte so CRC testzip fails."""
    raw = bytearray(_make_zip({"calc.txt": b"engineering calculation " * 20}))
    # Flip a byte inside the compressed stream without touching local header.
    raw[len(raw) // 2] ^= 0xFF
    return bytes(raw)


def _valid_ifc():
    return (
        "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
        "#1=IFCWALL('id',$,'W1',$,$,$,$,$);\n"
        "ENDSEC;\nEND-ISO-10303-21;\n"
    )


def _valid_pdf():
    return b"%PDF-1.4\n" + (b"1 0 obj\n<< /Type /Catalog >>\nendobj\n" * 40) + b"\n%%EOF\n"


def _defect_cases():
    """Returns list of (name, setup_fn, rel_path, instruction, use_bad_ledger)."""
    def _write_bytes(path, data):
        def _fn(tmp_path):
            (tmp_path / path).write_bytes(data)
        return _fn

    def _write_text(path, text):
        def _fn(tmp_path):
            (tmp_path / path).write_text(text, encoding="utf-8")
        return _fn

    def _noop(_tmp_path):
        return None

    return [
        ("missing_file", _noop, "missing_report.md", "Write missing_report.md", False),
        ("empty_file", _write_text("empty.md", ""), "empty.md", "Write empty.md", False),
        ("wrong_xlsx_magic", _write_text("calc.xlsx", "not a zip"), "calc.xlsx", "Write calc.xlsx", False),
        ("empty_zip", _write_bytes("bundle.zip", _make_zip({})), "bundle.zip", "Write bundle.zip", False),
        ("corrupt_zip_crc", _write_bytes("bad.zip", _make_corrupt_zip()), "bad.zip", "Write bad.zip", False),
        (
            "xlsx_ref_error",
            _write_bytes("ref.xlsx", _make_xlsx('<row r="1"><c r="A1" t="e"><v>#REF!</v></c></row>')),
            "ref.xlsx",
            "Write ref.xlsx",
            False,
        ),
        (
            "xlsx_div0_error",
            _write_bytes("div.xlsx", _make_xlsx('<row r="1"><c r="B2" t="e"><v>#DIV/0!</v></c></row>')),
            "div.xlsx",
            "Write div.xlsx",
            False,
        ),
        (
            "docx_placeholder_todo",
            _write_bytes("memo.docx", _make_docx("Final value is TODO insert load.")),
            "memo.docx",
            "Write memo.docx",
            False,
        ),
        (
            "docx_placeholder_insert",
            _write_bytes("memo2.docx", _make_docx("See [INSERT FIGURE 2] for details.")),
            "memo2.docx",
            "Write memo2.docx",
            False,
        ),
        (
            "docx_missing_document_xml",
            _write_bytes("broken.docx", _make_zip({"[Content_Types].xml": "<Types/>"})),
            "broken.docx",
            "Write broken.docx",
            False,
        ),
        ("corrupt_json", _write_text("out.json", '{"load": 12.5,'), "out.json", "Write out.json", False),
        (
            "truncated_pdf",
            _write_bytes("plan.pdf", b"%PDF-1.4\n" + b"0" * 1500),
            "plan.pdf",
            "Write plan.pdf",
            False,
        ),
        (
            "ifc_missing_header_and_entities",
            _write_text("site.ifc", "NOT_AN_IFC_FILE\n"),
            "site.ifc",
            "Write site.ifc",
            False,
        ),
        (
            "ifc_empty_entities",
            _write_text("empty_site.ifc", "ISO-10303-21;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"),
            "empty_site.ifc",
            "Write empty_site.ifc",
            False,
        ),
        (
            "markdown_tbd_placeholder",
            _write_text("notes.md", "# Summary\nDeflection check: TBD\n"),
            "notes.md",
            "Write notes.md",
            False,
        ),
        (
            "text_with_nul_bytes",
            _write_bytes("summary.txt", b"Header\x00binary"),
            "summary.txt",
            "Write summary.txt",
            False,
        ),
        (
            "hard_constraint_g0",
            _write_text("ok.md", "Beam check complete: 42 kN-m.\n"),
            "ok.md",
            "Write ok.md",
            True,
        ),
        (
            "instruction_only_missing_deliverable",
            _write_text("part1.md", "Part 1 done.\n"),
            "part1.md",
            "Write part1.md and required_schedule.xlsx",
            False,
        ),
    ]


@pytest.mark.asyncio
async def test_injected_defect_catch_rate_meets_threshold(tmp_path):
    """Verifier layer must catch >= 90% of injected known defects."""
    cases = _defect_cases()
    caught = []
    missed = []
    for name, setup_fn, rel_path, instruction, use_bad_ledger in cases:
        case_dir = tmp_path / name
        case_dir.mkdir()
        setup_fn(case_dir)
        session = FakeSession(workdir=case_dir)
        ledger = None
        if use_bad_ledger:
            ledger = ConstraintLedger()
            ledger.record(
                "C1", "Deflection <= L/360", kind="hard",
                status="fail", evidence="delta=18.2 mm > 13.9 mm",
            )
        plan = f"1. Write {rel_path}"
        probs = await verify_deliverables(
            session, plan, f"Wrote {rel_path}.",
            instruction=instruction, constraint_ledger=ledger,
        )
        if probs:
            caught.append(name)
        else:
            missed.append(name)
    rate = len(caught) / len(cases)
    assert rate >= 0.90, f"catch rate {rate:.1%} < 90%; missed={missed}"
    assert not missed, f"unexpected missed defects: {missed}"


@pytest.mark.asyncio
async def test_clean_controls_have_zero_false_positives(tmp_path):
    """Valid deliverables across all checked formats produce zero gaps."""
    files = {
        "report.md": ("# Design Report\nMax moment = 120.5 kN-m.\n", False),
        "values.json": (json.dumps({"M_max_kNm": 120.5, "ok": True}), False),
        "table.csv": ("member,M_kNm,status\nB1,120.5,PASS\n", False),
        "calc.xlsx": (_make_xlsx('<row r="1"><c r="A1"><v>120.5</v></c></row>'), True),
        "memo.docx": (_make_docx("All structural checks pass with margin."), True),
        "drawing.pdf": (_valid_pdf(), True),
        "site.ifc": (_valid_ifc(), False),
        "package.zip": (_make_zip({"report.md": b"Complete.", "table.csv": b"a,b\n1,2\n"}), True),
    }
    for name, (payload, is_bytes) in files.items():
        path = tmp_path / name
        if is_bytes:
            path.write_bytes(payload)
        else:
            path.write_text(payload, encoding="utf-8")
    session = FakeSession(workdir=tmp_path)
    ledger = ConstraintLedger()
    ledger.record("C1", "Deflection <= L/360", kind="hard", status="pass", evidence="10.2 mm")
    plan = "Deliver: " + ", ".join(files.keys())
    probs = await verify_deliverables(
        session, plan, "All deliverables written.",
        instruction=plan, constraint_ledger=ledger,
    )
    assert probs == [], f"unexpected false positives on clean files: {probs}"


def test_worker_prompt_includes_xlsx_and_docx_recipes():
    """W2: WORKER prompt documents validated XLSX and DOCX builder recipes."""
    text = prompts.WORKER
    assert "openpyxl" in text
    assert "#REF!" in text
    assert "#DIV/0!" in text
    assert "libreoffice" in text
    assert "python-docx" in text
    assert "add_table" in text
    assert "TODO" in text


def test_dedup_gaps_normalizes_bullets_numbers_and_case():
    raw = [
        "1. Missing calculation sheet in report.md",
        "- missing calculation sheet in   REPORT.md",
        "2) Check footing load unit (kN vs N)",
        "   ",
        "* Missing calculation sheet in report.md",
    ]
    unique, dropped = agent._dedup_gaps(raw)
    assert len(unique) == 2
    assert dropped == 2
    assert unique[0] == "1. Missing calculation sheet in report.md"
    assert unique[1] == "2) Check footing load unit (kN vs N)"


def test_fix_round_record_counts_and_flags():
    """Economics counts are defined from the raw inputs and flags."""
    rec = agent._fix_round_record(
        2, ["verifier gap"], ["file gap", "second file gap"],
        ["verifier gap", "file gap"], 1, "fix_dispatched",
        empty_verifier=True,
    )
    assert rec == {
        "round": 2,
        "verifier_gaps": 1,
        "programmatic_gaps": 2,
        "reported": 3,
        "deduped": 2,
        "duplicates_dropped": 1,
        "empty_verifier": True,
        "disposition": "fix_dispatched",
    }


@pytest.mark.asyncio
async def test_solve_logs_fix_round_economics(tmp_path, monkeypatch):
    """W2: solve() logs per-round gap counts, dispositions, and summary."""
    (tmp_path / "report.md").write_text("Complete engineering report.\n", encoding="utf-8")
    session = AgentFakeSession("Write report.md", workdir=str(tmp_path))
    model = FakeModel([
        reply("PLAN: 1. write report.md"),
        reply("summary 1"),
        reply("1. Add unit table\n- add unit table"),  # duplicate gap
        reply(calls=[tool_call("c1", "write_file", path="report.md",
                               content="Complete engineering report, revised.\n")]),
        reply("summary 2"),
        reply(calls=[tool_call("v1", "read_file", path="report.md")]),
        reply("PASS"),
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)
    summary = await agent.solve(session)
    assert summary.startswith("summary 2")
    round_logs = [
        json.loads(line.split("fix_round: ", 1)[1])
        for line in session.logs
        if line.startswith("fix_round: ")
    ]
    assert len(round_logs) == 2
    assert round_logs[0]["round"] == 1
    assert round_logs[0]["reported"] == 2
    assert round_logs[0]["reported"] == (
        round_logs[0]["verifier_gaps"] + round_logs[0]["programmatic_gaps"]
    )
    assert round_logs[0]["deduped"] == 1
    assert round_logs[0]["duplicates_dropped"] == 1
    assert round_logs[0]["empty_verifier"] is False
    assert round_logs[0]["disposition"] == "fix_dispatched"
    assert "delta_from_prev" not in round_logs[0]
    assert round_logs[1]["round"] == 2
    assert round_logs[1]["reported"] == 0
    assert round_logs[1]["deduped"] == 0
    assert round_logs[1]["delta_from_prev"] == -1
    assert round_logs[1]["disposition"] == "pass"
    econ_logs = [
        json.loads(line.split("fix_economics: ", 1)[1])
        for line in session.logs
        if line.startswith("fix_economics: ")
    ]
    assert len(econ_logs) == 1
    assert econ_logs[0] == {
        "rounds": 2,
        "peak_gaps": 1,
        "final_gaps": 0,
        "resolved": 1,
        "duplicates_dropped": 1,
        "total_reported": 2,
        "final_disposition": "pass",
    }


def test_worker_prompt_directs_mcp_first_for_covered_sources():
    """W3: WORKER prompt says to consult task MCP tools before raw reads."""
    text = prompts.WORKER
    assert "mcp_find" in text
    assert "before parsing those files raw" in text
