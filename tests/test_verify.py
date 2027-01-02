"""Tests for the programmatic deliverable checks in ``spark.verify``.

preflight/verify_deliverables run against a FakeSession backed by a
real temp directory, so presence, emptiness, size, and magic-byte
checks exercise real files and real bash listings. The evidence rule is
asserted directly: a listing that produces no evidence can never count
as a pass, and no broken plan input makes verify_deliverables raise.
"""

import io
import os
import zipfile

import pytest

import taskbridge
from conftest import FakeSession

from spark.verify import extract_paths, preflight, verify_deliverables


def test_extract_paths_relative_and_absolute():
    assert extract_paths("write report.md", "/app") == ["/app/report.md"]
    assert extract_paths("write /app/out/report.md", "/app") == [
        "/app/out/report.md"
    ]
    assert extract_paths("write report.md") == ["report.md"]
    assert extract_paths("write ./report.md", "/app") == ["/app/report.md"]


def test_extract_paths_duplicates_and_order():
    # Duplicates collapse to one entry; first-appearance order is kept.
    assert extract_paths("b.md then a.md then b.md", "/w") == [
        "/w/b.md",
        "/w/a.md",
    ]


def test_extract_paths_no_paths():
    assert extract_paths("no deliverables in here at all") == []
    assert extract_paths("", "/app") == []
    # URL-like text is not a container path.
    assert extract_paths("see https://example.com//a/report.md") == []


@pytest.mark.asyncio
async def test_preflight_missing_empty_oversize(tmp_path):
    session = FakeSession(workdir=tmp_path)
    (tmp_path / "ok.md").write_text("hello")
    (tmp_path / "empty.md").write_text("")
    (tmp_path / "dir.md").mkdir()
    big = tmp_path / "big.bin"
    big.write_bytes(b"")
    os.truncate(big, 96 * 1024 * 1024)  # sparse; over the 95 MB bound

    problems = await preflight(
        session, ["ok.md", "empty.md", "gone.md", "dir.md", "big.bin"]
    )
    assert "missing: gone.md" in problems
    assert "missing: dir.md" in problems  # a directory is not a deliverable
    assert any(p.startswith("empty: empty.md") for p in problems)
    assert any(p.startswith("oversize: big.bin") for p in problems)
    assert not any("ok.md" in p for p in problems)  # the good file passes
    assert await preflight(session, []) == []


@pytest.mark.asyncio
async def test_preflight_reports_listing_failure(tmp_path):
    class Boom(FakeSession):
        """A container whose listing always fails."""

        async def exec(self, command, timeout_sec=120):
            raise RuntimeError("the container is gone")

    problems = await preflight(Boom(workdir=tmp_path), ["report.md"])
    assert problems == ["preflight error: RuntimeError: the container is gone"]


@pytest.mark.asyncio
async def test_verify_happy_path_reads_files_back(tmp_path):
    session = FakeSession(workdir=tmp_path)
    (tmp_path / "report.md").write_text("# Report\nAll good.\n")
    assert await verify_deliverables(
        session, "Plan: write report.md", "Wrote report.md with the summary"
    ) == []


@pytest.mark.asyncio
async def test_verify_count_check(tmp_path):
    session = FakeSession(workdir=tmp_path)
    (tmp_path / "report.md").write_text("hello")
    problems = await verify_deliverables(
        session, "Plan: write report.md and table.csv", "Wrote report.md"
    )
    assert any(p.startswith("missing: ") and p.endswith("table.csv")
               for p in problems)
    assert "count: 1 of 2 promised deliverables exist" in problems


@pytest.mark.asyncio
async def test_verify_magic_bytes(tmp_path):
    session = FakeSession(workdir=tmp_path)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body/></w:document>',
        )
    (tmp_path / "good.docx").write_bytes(buf.getvalue())
    (tmp_path / "bad.docx").write_bytes(b"not a zip at all")
    (tmp_path / "good.pdf").write_bytes(b"%PDF-1.4\n%fake but right magic\n")
    (tmp_path / "bad.pdf").write_bytes(b"PK\x03\x04 not a pdf")
    (tmp_path / "good.json").write_text('{"ok": true}')
    (tmp_path / "bad.json").write_text("{not json")
    (tmp_path / "good.csv").write_text("a,b\n1,2\n")

    plan = ("Deliverables: good.docx bad.docx good.pdf bad.pdf good.json"
            " bad.json good.csv")
    problems = await verify_deliverables(session, plan, "")
    joined = "\n".join(problems)
    assert "bad.docx" in joined and "not a zip-based" in joined
    assert "bad.pdf" in joined and "not a PDF" in joined
    assert "bad.json" in joined and "not valid JSON" in joined
    for name in ("good.docx", "good.pdf", "good.json", "good.csv"):
        assert name not in joined


@pytest.mark.asyncio
async def test_verify_text_deliverables_hold_binary(tmp_path):
    session = FakeSession(workdir=tmp_path)
    (tmp_path / "fake.txt").write_bytes(b"PK\x03\x04 secretly a zip")
    (tmp_path / "nul.txt").write_bytes(b"ab\x00cd")
    (tmp_path / "utf.txt").write_bytes(b"\xff\xfe not utf8")
    problems = await verify_deliverables(
        session, "fake.txt nul.txt utf.txt", ""
    )
    joined = "\n".join(problems)
    assert "zip/pdf magic bytes" in joined
    assert "NUL bytes" in joined
    assert "not valid UTF-8" in joined


@pytest.mark.asyncio
async def test_verify_skips_format_for_unreadable_and_unknown(tmp_path):
    session = FakeSession(workdir=tmp_path)
    # Over the protocol's 10 MB read cap: presence and size only (a sparse
    # file makes this instant).
    large = tmp_path / "large.txt"
    large.write_bytes(b"")
    os.truncate(large, 11 * 1024 * 1024)
    # An extension with no known format family: presence and size only.
    (tmp_path / "model.dwg").write_bytes(b"\xd0\xcf binary blob")
    assert await verify_deliverables(session, "large.txt model.dwg", "") == []


@pytest.mark.asyncio
async def test_verify_never_raises_on_broken_plan(tmp_path):
    session = FakeSession(workdir=tmp_path)
    (tmp_path / "report.md").write_text("hello")
    # Non-string and None plan/summary inputs, empty texts, and paths that
    # do not exist all come back as problem lists, never exceptions.
    assert isinstance(await verify_deliverables(session, None, None), list)
    assert isinstance(await verify_deliverables(session, 123, object()), list)
    assert isinstance(await verify_deliverables(session, "", ""), list)
    problems = await verify_deliverables(session, "report.md missing.md", "")
    assert any(p.startswith("missing: ") for p in problems)


@pytest.mark.asyncio
async def test_verify_reports_unparseable_listing(tmp_path):
    class Garbage(FakeSession):
        """A container whose listing returns nothing usable."""

        async def exec(self, command, timeout_sec=120):
            return {
                "exit_code": 0,
                "output": "total nonsense\nnothing parseable",
                "truncated": False,
                "timed_out": False,
            }

    problems = await verify_deliverables(
        Garbage(workdir=tmp_path), "Plan: write report.md", "Wrote report.md"
    )
    # No evidence from the listing: reported unchecked, never a pass, and
    # the count check says nothing was confirmed to exist.
    assert any(p.startswith("unchecked: ") for p in problems)
    assert "count: 0 of 1 promised deliverables exist" in problems


@pytest.mark.asyncio
async def test_verify_lets_cancellation_through(tmp_path):
    class CancelledExec(FakeSession):
        """A container that reports the task was cancelled mid-listing."""

        async def exec(self, command, timeout_sec=120):
            raise taskbridge.Cancelled()

    with pytest.raises(taskbridge.Cancelled):
        await verify_deliverables(
            CancelledExec(workdir=tmp_path), "Plan: report.md", "report.md"
        )


# ---------------------------------------------------------------------------
# Instruction-named deliverables (the authoritative path source).
# ---------------------------------------------------------------------------


async def test_instruction_path_missing_everywhere_is_reported(tmp_path):
    # The plan promises one file (written), but the instruction also asks
    # for table.xlsx, which nobody wrote and no project file carries → the
    # gap is reported by name.
    (tmp_path / "report.md").write_text("done\n")
    session = FakeSession(workdir=str(tmp_path))
    problems = await verify_deliverables(
        session, "1. write report.md", "Wrote report.md.",
        instruction="Write report.md and attach table.xlsx with the loads.",
    )
    assert any("not found anywhere" in p and "table.xlsx" in p
               for p in problems)
    assert not any("report.md" in p for p in problems)


async def test_instruction_fallback_when_plan_names_nothing(tmp_path):
    # Planner failed and the worker wrote nothing: the instruction is the
    # only path source, and its missing deliverable is still caught.
    session = FakeSession(workdir=str(tmp_path))
    problems = await verify_deliverables(
        session, "", "",
        instruction="Write a file named report.docx with the summary.",
    )
    assert any("missing" in p and "report.docx" in p for p in problems)


async def test_instruction_path_in_subfolder_is_not_a_gap(tmp_path):
    # The instruction references an input file that lives in a subfolder at
    # a different resolved path; a file with that name exists → no gap.
    (tmp_path / "correspondence").mkdir()
    (tmp_path / "correspondence" / "memo.docx").write_bytes(b"PK\x03\x04rest")
    session = FakeSession(workdir=str(tmp_path))
    (tmp_path / "summary.md").write_text("ok\n")  # promised and written
    session = FakeSession(workdir=str(tmp_path))
    problems = await verify_deliverables(
        session, "1. write summary.md", "Wrote summary.md.",
        instruction="Review memo.docx and write summary.md.",
    )
    assert problems == []  # memo.docx lives in a subfolder: no false alarm


async def test_instruction_only_gaps_skip_promised_paths(tmp_path):
    # A path both promised and instruction-named is handled by the exact
    # presence check, never double-reported by the anywhere search.
    (tmp_path / "report.md").write_text("done\n")
    session = FakeSession(workdir=str(tmp_path))
    problems = await verify_deliverables(
        session, "1. write report.md", "Wrote report.md.",
        instruction="Write report.md.",
    )
    assert problems == []


def test_extract_paths_drops_input_context_mentions():
    # A file the project provides is not a promised deliverable: a false
    # "missing:" gap would burn one of the bounded fix rounds.
    assert extract_paths("Read the spec from docs/spec.md", "/w") == []
    assert extract_paths("Use the given file data/input.json", "/w") == []
    assert extract_paths("see e.g. samples/old.md for the format", "/w") == []


def test_extract_paths_keeps_paths_with_deliverable_verb():
    assert extract_paths("read the data and write report.md", "/w") == [
        "/w/report.md"
    ]
    assert extract_paths("read the form, then fill form.xlsx", "/w") == [
        "/w/form.xlsx"
    ]


def test_extract_paths_input_mention_survives_elsewhere():
    text = ("The input file params.json is given; write params.json back"
            " updated")
    assert extract_paths(text, "/w") == ["/w/params.json"]


@pytest.mark.asyncio
async def test_missing_anywhere_uses_or_for_multiple_names():
    from spark import verify
    seen = []

    class _FakeExec:
        async def exec(self, cmd):
            seen.append(cmd)
            return {"exit_code": 0, "output": "./a.md\n./b.xlsx\n"}

    missing = await verify._missing_anywhere(_FakeExec(), ["/app/a.md", "/app/b.xlsx"])
    assert missing == []
    assert seen and " -o " in seen[0]
