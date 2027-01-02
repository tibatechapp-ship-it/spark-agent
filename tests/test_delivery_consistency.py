"""Regression tests for the deliverable builders, the last-resort files,
and the cross-file consistency guidance."""

import io
import re
import xml.etree.ElementTree as ET
import zipfile

import pytest

from conftest import FakeSession
from spark import builders, pipeline, prompts, scaffold, verify
from spark.tools import TOOLS


def _book(**sheet):
    return builders.spreadsheet_bytes([{"name": "Loads", **sheet}])


def _parts(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {n: archive.read(n) for n in archive.namelist()}


def _drawn(pdf):
    return [(float(x), float(y)) for x, y in
            re.findall(rb" (-?[\d.]+) (-?[\d.]+) Td", pdf)]


def test_formula_without_a_result_is_refused():
    with pytest.raises(builders.BuilderError, match="computed result"):
        _book(rows=[[{"formula": "=1+1"}]])
    for text in ("=SUM(B2:B9)", "=B2*C2"):
        with pytest.raises(builders.BuilderError, match="literal text"):
            _book(rows=[[text]])
    assert _book(rows=[["= see note"], ["="]])


def test_quoted_formats_and_control_characters_keep_xml_valid():
    openpyxl = pytest.importorskip("openpyxl")
    data = builders.spreadsheet_bytes([{
        "name": '6" pipe', "columns": ["Load"], "rows": [[5], ["a\x0cb"]],
        "number_formats": {"A": '0.0 "kW"'}}])
    sheet = openpyxl.load_workbook(io.BytesIO(data))['6" pipe']
    assert sheet["A2"].number_format == '0.0 "kW"' and sheet["A3"].value == "ab"
    doc = builders.document_bytes("T", [{"type": "paragraph", "text": "a\x0cb"}])
    assert verify.scan_docx_placeholders(doc) == []


def test_workbook_links_its_styles_and_omits_empty_cols():
    parts = _parts(_book())
    assert b"/styles" in parts["xl/_rels/workbook.xml.rels"]
    assert b"<cols>" not in parts["xl/worksheets/sheet1.xml"]


def test_row_wider_than_the_header_is_kept():
    openpyxl = pytest.importorskip("openpyxl")
    data = _book(columns=["a"], rows=[[1, 2]])
    assert openpyxl.load_workbook(io.BytesIO(data)).active["B2"].value == 2
    with pytest.raises(builders.BuilderError, match="number_formats"):
        _book(rows=[[1]], number_formats=["0.00"])


def test_document_columns_follow_their_own_content_and_fit_the_page():
    docx = pytest.importorskip("docx")

    def widths(columns, rows):
        data = builders.document_bytes(
            "T", [{"type": "table", "columns": columns, "rows": rows}])
        return [c.width.twips for c in docx.Document(io.BytesIO(data)).tables[0].columns]

    wide, narrow = widths(["A much longer header name", "b"], [[1, 2]])
    assert wide > narrow
    assert sum(widths([f"c{i}" for i in range(12)], [])) <= 9360


def test_document_newlines_are_real_breaks():
    data = builders.document_bytes("T", [{"type": "paragraph", "text": "a\nb"}])
    root = ET.fromstring(_parts(data)["word/document.xml"])
    assert root.find(".//{*}br") is not None


def test_report_keeps_signs_and_engineering_symbols():
    pypdf = pytest.importorskip("pypdf")
    data = builders.report_bytes("T", [{"type": "paragraph", "text":
        "\u22125 \u00b0C, \u0394T \u2264 10, CO\u2082, 3\u00d710\u207b\u00b3"}])
    text = pypdf.PdfReader(io.BytesIO(data)).pages[0].extract_text()
    assert "?" not in text
    for piece in ("-5", "DeltaT <= 10", "CO2", "10^-3"):
        assert piece in text


def test_report_wraps_titles_and_long_words():
    lines = builders._wrap("see " + "x" * 100, 100, 10)
    assert all(builders._tw(line, 10) <= 100 for line in lines)
    assert "".join(lines[1:]) == "x" * 100
    title = "Structural assessment of the north pump station foundation slab"
    data = builders.report_bytes(title, [{"type": "paragraph", "text": "Body"}])
    assert f"19 Tf 72.0 719.0 Td ({title})".encode() not in data


def test_report_splits_a_row_taller_than_a_page():
    rows = [["1", "word " * 3000]]
    data = builders.report_bytes("T", [{"type": "table", "columns": ["a", "b"],
                                        "rows": rows}])
    assert min(y for _, y in _drawn(data)) >= 30
    assert data.count(b"(a) Tj") > 1


def test_every_array_in_the_tool_schemas_declares_items():
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "array":
                assert "items" in node
            for child in node.values():
                walk(child)
    walk([t["function"]["parameters"] for t in TOOLS])


async def test_scaffold_skips_members_of_a_delivered_zip(tmp_path):
    root = tmp_path / "proj"
    (root / "output").mkdir(parents=True)
    with zipfile.ZipFile(root / "output" / "submission.zip", "w") as archive:
        archive.writestr("counts.csv", "a,b\n1,2\n")
    task = (f"You are working in `{root}`. Write to `{root}/output/submission.zip`.\n\n"
            "Hand back `output/submission.zip` containing `counts.csv` and `basis.md`.")
    written = await _scaffold(FakeSession(str(tmp_path), task), task)
    assert written == [f"{root}/basis.md"]
    assert not (root / "counts.csv").exists()


async def test_scaffold_skips_a_bare_name_held_in_a_subfolder(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "spec.pdf").write_bytes(b"%PDF-1.4")
    task = "Check the design against spec.pdf and write outputs/report.md."
    written = await _scaffold(FakeSession(str(tmp_path), task), task)
    assert written == [f"{tmp_path}/outputs/report.md"]


async def _scaffold(session, task):
    return await pipeline._scaffold_missing(session, task, {"files": set()})


async def test_scaffold_still_fills_an_explicit_output_path(tmp_path):
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs" / "report.md").write_text("input")
    assert await scaffold.fill(FakeSession(str(tmp_path)), ["outputs/report.md"])


def test_prompts_agree_on_builders_and_ask_for_consistent_numbers():
    assert "build them with python3" not in prompts.WORKER
    assert "template or existing Office file" in prompts.WORKER
    for text in (prompts.WORKER, prompts.VERIFIER):
        assert "key numbers shared across deliverables" in text.lower()
        assert "rounding and unit conversion" in text
