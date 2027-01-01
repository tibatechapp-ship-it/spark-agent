"""Last-resort deliverables: files written when a run ends with an
instruction-named deliverable path empty (``spark/scaffold.py`` and its
pipeline hook)."""

import csv
import io
import json
import zipfile

import pytest  # pylint: disable=wrong-import-position
import taskbridge  # pylint: disable=wrong-import-position

from conftest import FakeModel, FakeSession, reply  # pylint: disable=wrong-import-position
from spark import agent, scaffold, verify  # pylint: disable=wrong-import-position
from spark import llm as llm_mod  # pylint: disable=wrong-import-position

INSTRUCTION = (
    "Size the feeder and report the results.\n\n"
    "## Deliverables\n"
    "- `outputs/report.md`: the design report\n"
    "- `outputs/book.xlsx`: the load table\n"
    "- `outputs/memo.docx`: the memo to the owner\n"
    "- `outputs/summary.pdf`: the calculation note\n"
)
NAMES = ("report.md", "book.xlsx", "memo.docx", "summary.pdf")


def _unreachable():
    raise RuntimeError("no endpoint configured")


def _out(tmp_path, name):
    return tmp_path / "outputs" / name


async def test_fill_writes_a_file_for_every_missing_buildable_path(tmp_path):
    session = FakeSession(str(tmp_path))
    asked = [f"outputs/{n}" for n in NAMES] + [
        "outputs/data.json", "outputs/table.csv", "outputs/model.dwg"]
    written = await scaffold.fill(session, asked, ["outputs/calc.md"])

    assert written == [p for p in asked if not p.endswith(".dwg")]
    for path in written:
        data = (tmp_path / path).read_bytes()
        assert data, f"{path} was left empty"
        if not path.endswith((".xlsx", ".docx", ".pdf")):
            # Office and PDF bytes are compressed; real readers cover those.
            assert b"did not complete this deliverable" in data
            assert b"outputs/calc.md" in data
    assert not (tmp_path / "outputs/model.dwg").exists()
    assert json.loads((tmp_path / "outputs/data.json").read_text())[
        "status"] == "incomplete"
    rows = list(csv.reader(io.StringIO(
        (tmp_path / "outputs/table.csv").read_text())))
    assert rows[0] == ["status", "deliverable", "notice"]
    assert rows[1][0] == "incomplete"
    for name in ("book.xlsx", "memo.docx"):
        with zipfile.ZipFile(tmp_path / "outputs" / name) as archive:
            assert archive.testzip() is None
            assert "[Content_Types].xml" in archive.namelist()
    pdf = (tmp_path / "outputs/summary.pdf").read_bytes()
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")


def test_built_files_open_in_real_readers(tmp_path):
    docx = pytest.importorskip("docx")
    openpyxl = pytest.importorskip("openpyxl")
    pypdf = pytest.importorskip("pypdf")

    document = docx.Document(io.BytesIO(scaffold.build("memo.docx", [])))
    assert document.paragraphs[0].text == "memo.docx: not completed"
    assert "did not complete this deliverable" in document.paragraphs[2].text

    book = openpyxl.load_workbook(io.BytesIO(scaffold.build("book.xlsx", [])))
    sheet = book.active
    assert sheet["A1"].value == "status" and sheet["B1"].value == "incomplete"

    reader = pypdf.PdfReader(io.BytesIO(scaffold.build("summary.pdf", [])))
    assert len(reader.pages) == 1
    assert "did not complete" in reader.pages[0].extract_text()


def test_built_files_carry_no_draft_markers_or_spreadsheet_errors():
    assert verify.scan_placeholders(
        scaffold.build("report.md", []).decode(), "report.md") == []
    assert verify.scan_docx_placeholders(scaffold.build("memo.docx", [])) == []
    assert verify.scan_xlsx_errors(scaffold.build("book.xlsx", [])) == []


def test_build_declines_formats_it_cannot_make_validly():
    for path in ("outputs/model.dwg", "outputs/model.rvt", "outputs/deck.pptx",
                 "outputs/", "outputs/script.py"):
        assert scaffold.build(path) is None
    assert scaffold.build("outputs/Notes.TXT").startswith(b"# Notes.TXT")


async def test_fill_never_touches_a_file_with_content(tmp_path):
    _out(tmp_path, "report.md").parent.mkdir(parents=True)
    _out(tmp_path, "report.md").write_text("Total load: 42 kW")
    session = FakeSession(str(tmp_path))

    assert await scaffold.fill(session, ["outputs/report.md"]) == []
    assert _out(tmp_path, "report.md").read_text() == "Total load: 42 kW"


async def test_fill_replaces_only_an_empty_file(tmp_path):
    _out(tmp_path, "report.md").parent.mkdir(parents=True)
    _out(tmp_path, "report.md").write_bytes(b"")
    _out(tmp_path, "book.xlsx").write_bytes(b"partial")
    session = FakeSession(str(tmp_path))

    written = await scaffold.fill(
        session, ["outputs/report.md", "outputs/book.xlsx"])

    assert written == ["outputs/report.md"]
    assert _out(tmp_path, "report.md").stat().st_size > 0
    assert _out(tmp_path, "book.xlsx").read_bytes() == b"partial"


async def test_fill_leaves_paths_whose_status_is_unknown(monkeypatch, tmp_path):
    async def unknown(session, paths):
        return {path: ("unknown", 0) for path in paths}

    monkeypatch.setattr(verify, "_stat", unknown)
    session = FakeSession(str(tmp_path))

    assert await scaffold.fill(session, ["outputs/report.md"]) == []
    assert not _out(tmp_path, "report.md").exists()


async def test_fill_skips_a_write_the_container_rejects(tmp_path):
    class RejectingMarkdown(FakeSession):
        async def write_file(self, path, data, append=False):
            if str(path).endswith(".md"):
                raise taskbridge.TaskError("read-only file system")
            return await super().write_file(path, data, append)

    written = await scaffold.fill(
        RejectingMarkdown(str(tmp_path)), ["outputs/report.md", "outputs/notes.txt"])

    assert written == ["outputs/notes.txt"]
    assert _out(tmp_path, "notes.txt").is_file()


async def test_fill_propagates_cancellation(tmp_path):
    session = FakeSession(str(tmp_path))
    session.cancelled.set()

    with pytest.raises(taskbridge.Cancelled):
        await scaffold.fill(session, ["outputs/report.md"])


def test_note_names_the_paths_and_claims_no_results():
    empty = scaffold.note([])
    text = scaffold.note(["outputs/report.md", "outputs/book.xlsx"])

    assert empty == ""
    assert "Deliverables not completed: outputs/report.md, outputs/book.xlsx" in text
    assert "hold no results" in text


async def test_run_without_a_model_leaves_every_promised_file(tmp_path, monkeypatch):
    session = FakeSession(str(tmp_path), INSTRUCTION)
    monkeypatch.setattr(llm_mod, "make_client", _unreachable)

    summary = await agent.solve(session)

    for name in NAMES:
        assert _out(tmp_path, name).is_file(), f"outputs/{name} is missing"
        assert _out(tmp_path, name).stat().st_size > 0
    assert "Deliverables not completed: " in summary
    for name in NAMES:
        assert f"outputs/{name}" in summary
    assert "those files hold no results" in summary
    assert any("scaffold: wrote files for undelivered" in line
               for line in session.logs)


async def test_scaffold_can_be_switched_off(tmp_path, monkeypatch):
    monkeypatch.setenv("SPARK_NO_SCAFFOLD", "1")
    session = FakeSession(str(tmp_path), INSTRUCTION)
    monkeypatch.setattr(llm_mod, "make_client", _unreachable)

    summary = await agent.solve(session)

    assert not (tmp_path / "outputs").exists()
    assert "Deliverables not completed" not in summary


async def test_delivered_files_keep_the_engineers_content(tmp_path, monkeypatch):
    session = FakeSession(str(tmp_path), INSTRUCTION)
    model = FakeModel([
        reply("PLAN: 1. write outputs/report.md"),  # planner
        reply(calls=[("write_file", {"path": "outputs/report.md",
                                     "content": "Feeder: 125 A."})]),
        reply("Done: outputs/report.md holds the feeder size."),  # worker
        reply(calls=[("read_file", {"path": "outputs/report.md"})]),
        reply("PASS"),  # verifier
    ])
    monkeypatch.setattr(llm_mod, "make_client", lambda: model)

    summary = await agent.solve(session)

    assert _out(tmp_path, "report.md").read_text() == "Feeder: 125 A."
    for name in NAMES[1:]:
        assert _out(tmp_path, name).is_file()
    note = summary[summary.index("Deliverables not completed: "):]
    assert "outputs/report.md" not in note
    assert "outputs/book.xlsx" in note
