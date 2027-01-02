"""Tests for the Office-package structure gate and format messages.

A deliverable's extension must match its bytes: plain text renamed
``.docx``, a bare zip renamed ``.xlsx``, and a truncated zip all fail
the programmatic format check with a message naming the detected
format, and the finding is a fix-round gap rather than an advisory
hint. The structured builders' own output and unknown extensions pass
untouched, and ``SPARK_FORMAT_GATE=0`` restores the earlier
structure-agnostic behavior for before/after comparisons.
"""

import io
import zipfile

import pytest

from conftest import FakeSession
from spark import builders, verify

SHEETS = [
    {"name": "Loads", "columns": ["Item", "Load (kW)"],
     "rows": [["L1", 50.0], ["L2", 60]]},
]
BLOCKS = [
    {"type": "heading", "text": "1. Scope"},
    {"type": "paragraph", "text": "The feeder carries the loads below."},
]


def _bare_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


async def _gaps(tmp_path, name, data):
    (tmp_path / name).write_bytes(data)
    session = FakeSession(workdir=tmp_path)
    return await verify.audit_formats(session, [name])


@pytest.mark.asyncio
async def test_plain_text_as_docx_is_rejected_with_the_real_format(tmp_path):
    gaps = await _gaps(tmp_path, "memo.docx", b"Load 5 kPa at the support.")
    joined = "\n".join(gaps)
    assert "not a zip-based .docx" in joined
    assert "looks like plain UTF-8 text" in joined


@pytest.mark.asyncio
async def test_bare_zip_as_docx_rejected_as_missing_content_types(tmp_path):
    gaps = await _gaps(tmp_path, "notes.docx",
                       _bare_zip({"notes.txt": "see the memo"}))
    joined = "\n".join(gaps)
    assert "valid zip but not a .docx Office package" in joined
    assert "missing [Content_Types].xml" in joined


@pytest.mark.asyncio
async def test_bare_zip_as_xlsx_rejected_as_missing_package_parts(tmp_path):
    gaps = await _gaps(tmp_path, "rates.xlsx",
                       _bare_zip({"data.csv": "a,b\n1,2\n"}))
    joined = "\n".join(gaps)
    assert "valid zip but not a .xlsx Office package" in joined
    assert "missing [Content_Types].xml, xl/workbook.xml" in joined


@pytest.mark.asyncio
async def test_xlsx_without_workbook_xml_rejected(tmp_path):
    gaps = await _gaps(
        tmp_path, "book.xlsx",
        _bare_zip({"[Content_Types].xml": "<Types/>",
                   "xl/worksheets/sheet1.xml": "<worksheet/>"}))
    joined = "\n".join(gaps)
    assert "missing xl/workbook.xml" in joined


@pytest.mark.asyncio
async def test_truncated_zip_rejected(tmp_path):
    gaps = await _gaps(tmp_path, "out.docx", b"PK\x03\x04 truncated garbage")
    assert any("not a valid zip archive" in g for g in gaps)


@pytest.mark.asyncio
async def test_builder_docx_and_xlsx_pass(tmp_path):
    (tmp_path / "memo.docx").write_bytes(
        builders.document_bytes("Feeder Memo", BLOCKS))
    (tmp_path / "book.xlsx").write_bytes(builders.spreadsheet_bytes(SHEETS))
    session = FakeSession(workdir=tmp_path)
    gaps = await verify.audit_formats(session, ["memo.docx", "book.xlsx"])
    assert gaps == [], f"builder output must pass the format gate: {gaps}"


@pytest.mark.asyncio
async def test_unknown_extension_is_not_judged(tmp_path):
    (tmp_path / "blob.blorb").write_bytes(b"PK\x03\x04 whatever")
    session = FakeSession(workdir=tmp_path)
    assert await verify.audit_formats(session, ["blob.blorb"]) == []


@pytest.mark.asyncio
async def test_pdf_wrong_magic_names_the_real_format(tmp_path):
    gaps = await _gaps(tmp_path, "plot.pdf", b"Load chart as text only.")
    joined = "\n".join(gaps)
    assert "not a PDF" in joined
    assert "looks like plain UTF-8 text" in joined


@pytest.mark.asyncio
async def test_structure_gap_is_hard_not_advisory(tmp_path):
    gaps = await _gaps(tmp_path, "notes.docx",
                       _bare_zip({"notes.txt": "see the memo"}))
    structure = [g for g in gaps if "Office package" in g]
    assert structure
    assert all(not verify._soft_format(g) for g in structure)


@pytest.mark.asyncio
async def test_format_gate_off_restores_structure_agnostic_checks(
        tmp_path, monkeypatch):
    monkeypatch.setenv("SPARK_FORMAT_GATE", "0")
    # The xlsx hole the gate closes: a bare zip as .xlsx was silent before.
    assert await _gaps(tmp_path, "rates.xlsx",
                       _bare_zip({"data.csv": "a,b\n1,2\n"})) == []
    # The docx scanner still requires word/document.xml, gate or no gate.
    gaps = await _gaps(tmp_path, "notes.docx",
                       _bare_zip({"notes.txt": "see the memo"}))
    assert any("missing word/document.xml" in g for g in gaps)
