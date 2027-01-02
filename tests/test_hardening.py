"""Regression tests for bounded parsing and redacted error logs."""

import asyncio
import io
import time
import zipfile

from conftest import FakeSession
from spark import runner, verify


def _zip(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in members.items():
            zf.writestr(name, body)
    return buf.getvalue()


def test_long_numeric_run_is_scanned_in_linear_time():
    text = ",".join(["1234567890"] * 15000)
    start = time.monotonic()
    assert verify.content_gap_problems(text, "r.txt", "design the span")
    assert time.monotonic() - start < 5
    for tail in (" 25 kPa", " 1,200.5mm", " .5 m", " 12:30 95%"):
        assert verify.content_gap_problems(text + tail, "r.txt", "design") == []


def test_nested_archives_share_the_size_cap(tmp_path, monkeypatch):
    sheet = '<w><c r="A1" t="e"><v>#REF!</v></c></w>' + " " * 1000
    book = _zip({"xl/worksheets/sheet1.xml": sheet})
    (tmp_path / "a.zip").write_bytes(_zip({"1.xlsx": book, "2.xlsx": book}))
    session = FakeSession(workdir=tmp_path)
    assert len(asyncio.run(verify._check_format(session, "a.zip"))) == 2
    monkeypatch.setattr(verify, "MAX_ZIP_UNCOMPRESSED_BYTES", 1500)
    gaps = asyncio.run(verify._check_format(session, "a.zip"))
    assert gaps[0].startswith("xlsx_errors:")
    assert len(gaps) == 2 and verify._soft_format(gaps[1])


def test_error_notes_redact_credentials(monkeypatch):
    secret = "sk-" + "x" * 20
    for debug in (False, True):
        monkeypatch.setattr(runner, "DEBUG", debug)
        try:
            raise RuntimeError(f"rejected key {secret}")
        except RuntimeError as exc:
            note = runner._exc_note("work: failed", exc)
        assert secret not in note and "[REDACTED]" in note
