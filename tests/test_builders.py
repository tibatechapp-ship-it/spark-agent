"""Deliverable builders: valid XLSX, DOCX, and PDF files from structured data
(``spark/builders.py``) and their ``write_spreadsheet``, ``write_document``,
and ``write_pdf`` tools."""

import io
import json

import pytest  # pylint: disable=wrong-import-position

from conftest import FakeSession  # pylint: disable=wrong-import-position
from spark import builders, guards, verify  # pylint: disable=wrong-import-position
from spark.tools import BUILDERS, TOOLS, run_tool  # pylint: disable=wrong-import-position

SHEETS = [
    {"name": "Loads", "columns": ["Item", "Qty", "Load (kW)", "Total (kW)"],
     "rows": [["L1", 4, 12.5, {"formula": "=B2*C2", "value": 50.0}],
              ["L2", 2, 30, {"formula": "B3*C3", "value": 60}],
              ["Sum", None, None, {"formula": "=SUM(D2:D3)", "value": 110}]],
     "number_formats": {"2": "0.00", "D": "#,##0.00"}},
    {"name": "Flags", "rows": [["checked", True, "note"]]},
]
INSTRUCTION = (
    "Size the feeder.\n\n## Deliverables\n"
    "- `outputs/book.xlsx`: the load table\n"
    "- `outputs/report.pdf`: the calculation note\n"
    "- `outputs/memo.docx`: the memo\n"
)
BLOCKS = [
    {"type": "heading", "text": "1. Scope"},
    {"type": "paragraph", "text": "The feeder carries the loads below."},
    {"type": "bullets", "items": ["Verify the strainer", "Record the volume"]},
    {"type": "numbered", "items": ["Start", "Stop"]},
    {"type": "table", "columns": ["Item", "Load (kW)"],
     "rows": [["L1", 50.0], ["L2", 60], ["short row"]]},
    {"type": "page_break"},
    {"type": "subheading", "text": "2. Conclusion"},
    {"type": "paragraph", "text": "Done."},
]


def _tool(name):
    return next(t for t in TOOLS if t["function"]["name"] == name)


# ------------------------------------------------------------ spreadsheets

def test_spreadsheet_opens_with_real_numbers_formulas_and_formats():
    openpyxl = pytest.importorskip("openpyxl")
    data = builders.spreadsheet_bytes(SHEETS)
    book = openpyxl.load_workbook(io.BytesIO(data))
    sheet = book["Loads"]

    assert book.sheetnames == ["Loads", "Flags"]
    assert [c.value for c in sheet[1]] == SHEETS[0]["columns"]
    assert sheet["B2"].value == 4 and isinstance(sheet["B2"].value, int)
    assert sheet["C2"].value == 12.5 and isinstance(sheet["C2"].value, float)
    assert sheet["D2"].value == "=B2*C2"
    assert sheet.freeze_panes == "A2"
    assert sheet["A1"].font.b is True
    assert sheet["C2"].number_format == "0.00"
    assert sheet["D2"].number_format == "#,##0.00"
    assert sheet.column_dimensions["A"].width >= 9
    assert book["Flags"]["B1"].value is True
    # Readers that never recalculate still see every formula's result.
    cached = openpyxl.load_workbook(io.BytesIO(data), data_only=True)["Loads"]
    assert cached["D2"].value == 50.0 and cached["D4"].value == 110
    assert verify.scan_xlsx_errors(data, "book.xlsx") == []


def test_spreadsheet_refuses_what_would_make_a_broken_or_wrong_book():
    with pytest.raises(builders.BuilderError, match="used twice"):
        builders.spreadsheet_bytes([{"name": "A"}, {"name": "a"}])
    with pytest.raises(builders.BuilderError, match="31"):
        builders.spreadsheet_bytes([{"name": "x" * 32}])
    with pytest.raises(builders.BuilderError, match="finite"):
        builders.spreadsheet_bytes([{"name": "A", "rows": [[float("nan")]]}])
    with pytest.raises(builders.BuilderError, match="outside 0..1"):
        builders.spreadsheet_bytes([{"name": "A", "columns": ["x", "y"],
                                     "rows": [[1, 2]], "number_formats": {"C": "0.00"}}])
    with pytest.raises(builders.BuilderError, match="non-empty"):
        builders.spreadsheet_bytes([])
    with pytest.raises(builders.BuilderError, match="a cell is"):
        builders.spreadsheet_bytes([{"name": "A", "rows": [[[1, 2]]]}])


# ---------------------------------------------------------------- documents

def test_document_has_real_headings_tables_and_bullets():
    docx = pytest.importorskip("docx")
    data = builders.document_bytes("Feeder Study", BLOCKS)
    document = docx.Document(io.BytesIO(data))
    styles = [p.style.name for p in document.paragraphs]

    assert document.paragraphs[0].text == "Feeder Study"
    assert styles[0] == "Title" and "Heading 1" in styles and "Heading 2" in styles
    assert len(document.tables) == 1
    table = document.tables[0]
    assert [c.text for c in table.rows[0].cells] == ["Item", "Load (kW)"]
    # A short row is padded, never dropped, and numbers read back as text.
    assert [c.text for c in table.rows[3].cells] == ["short row", ""]
    assert table.rows[1].cells[1].text == "50"
    bullets = [p.text for p in document.paragraphs if p.style.name == "List Bullet"]
    assert bullets == ["• Verify the strainer", "• Record the volume", "1. Start", "2. Stop"]
    assert verify.scan_docx_placeholders(data) == []


def test_document_refuses_unknown_blocks_and_lost_cells():
    with pytest.raises(builders.BuilderError, match="unknown"):
        builders.document_bytes("T", [{"type": "picture"}])
    with pytest.raises(builders.BuilderError, match="extra cells|more cells|columns"):
        builders.document_bytes("T", [{"type": "table", "columns": ["a"],
                                       "rows": [[1, 2]]}])
    with pytest.raises(builders.BuilderError, match="title"):
        builders.document_bytes("", BLOCKS)
    with pytest.raises(builders.BuilderError, match="items"):
        builders.document_bytes("T", [{"type": "bullets", "items": []}])


# ------------------------------------------------------------------- reports

def test_report_paginates_repeats_table_headers_and_keeps_its_text():
    pypdf = pytest.importorskip("pypdf")
    rows = [[f"Row {i}", round(i * 1.5, 2), "open"] for i in range(60)]
    data = builders.report_bytes("Flush Plan", BLOCKS[:1] + [
        {"type": "table", "columns": ["Row", "Value (kW)", "Status"], "rows": rows},
        {"type": "heading", "text": "End"}, {"type": "paragraph", "text": "Done — 42 kW"}])
    reader = pypdf.PdfReader(io.BytesIO(data))
    pages = [page.extract_text() for page in reader.pages]

    assert reader.metadata.title == "Flush Plan"
    assert len(pages) >= 3
    assert "Value (kW)" in pages[0] and "Value (kW)" in pages[1]  # header repeats
    assert "Row 0" in pages[0] and "Row 59" in pages[-1]
    assert "Done" in pages[-1] and "—" in pages[-1]
    assert "Page 1 of" in pages[0]


def test_report_replaces_text_its_font_cannot_show():
    pypdf = pytest.importorskip("pypdf")
    reader = pypdf.PdfReader(io.BytesIO(builders.report_bytes(
        "T", [{"type": "paragraph", "text": "حساب 42 kW"}])))
    assert "42 kW" in reader.pages[0].extract_text()


# -------------------------------------------------------------------- tools

def test_builder_tools_are_offered_to_the_worker_only():
    names = {t["function"]["name"] for t in TOOLS}
    assert set(BUILDERS) <= names
    assert not set(BUILDERS) & {t["function"]["name"] for t in TOOLS[:2]}
    assert _tool("write_spreadsheet")["function"]["parameters"]["required"] == [
        "path", "sheets"]
    assert guards.read_only_refusal("write_pdf", {}) is not None


async def test_tools_write_files_that_record_as_delivered(tmp_path):
    session = FakeSession(str(tmp_path))
    state = {"files": set()}
    calls = [
        ("write_spreadsheet", {"path": "outputs/loads.xlsx", "sheets": SHEETS}),
        ("write_document", {"path": "outputs/memo.docx", "title": "Memo", "blocks": BLOCKS}),
        ("write_pdf", {"path": "outputs/report.pdf", "title": "Report", "blocks": BLOCKS}),
    ]
    for name, args in calls:
        out = await run_tool(session, {"name": name, "arguments": json.dumps(args)},
                             state=state)
        assert out.startswith("wrote outputs/") and "error" not in out, out
    assert state["files"] == {"outputs/loads.xlsx", "outputs/memo.docx",
                              "outputs/report.pdf"}
    for name in ("loads.xlsx", "memo.docx"):
        with __import__("zipfile").ZipFile(tmp_path / "outputs" / name) as archive:
            assert archive.testzip() is None
    assert (tmp_path / "outputs/report.pdf").read_bytes().startswith(b"%PDF-")


async def test_tool_errors_come_back_as_text_and_write_nothing(tmp_path):
    session = FakeSession(str(tmp_path))
    state = {"files": set()}
    bad = [
        ("write_spreadsheet", {"path": "outputs/loads.csv", "sheets": SHEETS}, ".xlsx"),
        ("write_document", {"path": "outputs/memo.docx", "blocks": BLOCKS}, "title"),
        ("write_pdf", {"path": "outputs/report.pdf", "title": "T", "blocks": [
            {"type": "table", "columns": ["a"], "rows": [[1, 2]]}]}, "columns"),
        ("write_spreadsheet", {"path": "outputs/loads.xlsx"}, "sheets"),
    ]
    for name, args, needle in bad:
        out = await run_tool(session, {"name": name, "arguments": json.dumps(args)},
                             state=state)
        assert out.startswith("error:") and needle in out, out
    assert not (tmp_path / "outputs").exists()
    assert state["files"] == set()


async def test_pipeline_delivers_structured_files_from_tool_calls(tmp_path, monkeypatch):
    from conftest import FakeModel, reply
    from spark import agent
    from spark import llm as llm_mod

    session = FakeSession(str(tmp_path), INSTRUCTION)
    model = FakeModel([
        reply("PLAN: 1. write the workbook and the report"),  # planner
        reply(calls=[("write_spreadsheet", {"path": "outputs/book.xlsx", "sheets": SHEETS})]),
        reply(calls=[("write_pdf", {"path": "outputs/report.pdf", "title": "Loads",
                                    "blocks": BLOCKS})]),
        reply("Done: outputs/book.xlsx and outputs/report.pdf are written."),  # worker
        reply(calls=[("read_document", {"path": "outputs/book.xlsx"})]),
        reply("PASS"),  # verifier
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    summary = await agent.solve(session)

    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.load_workbook(tmp_path / "outputs/book.xlsx")
    assert book.sheetnames == ["Loads", "Flags"]
    assert (tmp_path / "outputs/report.pdf").read_bytes().startswith(b"%PDF-")
    # Both files the worker built are listed as written, and only the memo
    # the worker skipped is reported as not completed (the scaffold filled it).
    assert "Files written: outputs/book.xlsx, outputs/report.pdf" in summary
    note = summary[summary.index("Deliverables not completed: "):].split(" The run ended")[0]
    assert note.endswith("outputs/memo.docx.") and "book.xlsx" not in note
