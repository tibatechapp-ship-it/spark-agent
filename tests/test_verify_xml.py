"""Security regression tests for the hardened OOXML XML parsing gate.

A crafted deliverable can declare self-expanding XML entities (a
"billion laughs" bomb) inside a spreadsheet or document part; the
forensics scanner must refuse such parts before parsing instead of
stalling inside the verifier's time budget, while still scanning honest
files the same way it did before.
"""

import io
import zipfile

from spark import verify

BOMB_SHEET = (
    b'<?xml version="1.0"?>\n'
    b"<!DOCTYPE worksheet [\n"
    b'  <!ENTITY a "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa">\n'
    b'  <!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">\n'
    b"]>\n"
    b"<worksheet><row><c r=\"A1\" t=\"e\"><v>#REF!</v></c></row></worksheet>"
)
GOOD_SHEET = (
    b'<?xml version="1.0"?>\n'
    b"<worksheet><row><c r=\"A1\" t=\"e\"><v>#REF!</v></c></row></worksheet>"
)


def _zip_bytes(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members:
            zf.writestr(name, data)
    return buf.getvalue()


def test_xlsx_entity_declaration_is_refused():
    raw = _zip_bytes([("xl/worksheets/sheet1.xml", BOMB_SHEET)])
    problems = verify.scan_xlsx_errors(raw)
    assert problems, "the bomb part must be reported, not silently parsed"
    assert any("check failed" in p for p in problems), problems
    assert not any("formula error cells" in p for p in problems), (
        "entities were expanded instead of refused"
    )


def test_xlsx_error_cell_still_detected():
    raw = _zip_bytes([("xl/worksheets/sheet1.xml", GOOD_SHEET)])
    problems = verify.scan_xlsx_errors(raw)
    assert any("formula error cells" in p and "#REF!" in p for p in problems), (
        problems
    )


def test_docx_entity_declaration_is_refused():
    raw = _zip_bytes([
        ("word/document.xml", BOMB_SHEET.replace(b"worksheet", b"document"))
    ])
    problems = verify.scan_docx_placeholders(raw)
    assert problems, "the bomb part must be reported, not silently parsed"
    assert any("DOCX XML check failed" in p for p in problems), problems


def test_docx_placeholder_still_detected():
    doc = (
        b'<?xml version="1.0"?>'
        b'<w:document xmlns:w="urn"><w:body><w:p><w:r>'
        b"<w:t>TODO: fill in the section</w:t>"
        b"</w:r></w:p></w:body></w:document>"
    )
    raw = _zip_bytes([("word/document.xml", doc)])
    problems = verify.scan_docx_placeholders(raw)
    assert problems and "TODO" in "|".join(problems), problems


def test_docx_clean_document_yields_no_problems():
    doc = (
        b'<?xml version="1.0"?>'
        b'<w:document xmlns:w="urn"><w:body><w:p><w:r>'
        b"<w:t>All checks pass; the load is 25 kN.</w:t>"
        b"</w:r></w:p></w:body></w:document>"
    )
    raw = _zip_bytes([("word/document.xml", doc)])
    assert verify.scan_docx_placeholders(raw) == []
