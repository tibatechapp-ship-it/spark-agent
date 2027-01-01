"""Regression tests for PR #21 (parallel pre-pass, W4 sheet retrieval, unified compaction)."""

import asyncio
import inspect
from types import SimpleNamespace

from spark import context, discovery, pipeline, prompts, retrieval, runner


def test_split_sheet_sections_and_add_sheet_docs():
    wb_text = (
        "## sheet: Summary\n"
        "Total beam load summary\n"
        "## sheet: أحمال_الكهرباء\n"
        "تيار القصر وهبوط الجهد للوحة الرئيسية\n"
    )
    sections = retrieval.split_sheet_sections(wb_text)
    assert len(sections) == 2
    assert sections[0][0] == "Summary"
    assert sections[1][0] == "أحمال_الكهرباء"

    idx = retrieval.ProjectIndex()
    count = idx.add_sheet_docs("calc/book.xlsx", wb_text)
    assert count == 2
    hits = idx.search("تيار القصر")
    assert hits and hits[0][1] == "calc/book.xlsx::sheet:أحمال_الكهرباء"

    # _ranked_files maps sheet chunk keys cleanly back to parent workbook path
    ranked = pipeline._ranked_files(idx, ["تيار القصر", "Summary"], k=5)
    assert ranked == ["calc/book.xlsx"]


def test_add_sheet_docs_fallback_without_headers():
    idx = retrieval.ProjectIndex()
    assert idx.add_sheet_docs("plain.txt", "beam bending moment") == 1
    assert "plain.txt" in idx


def test_resolve_compact_threshold_single_source_of_truth(monkeypatch):
    monkeypatch.delenv("SPARK_COMPACT_AT_TOKENS", raising=False)
    monkeypatch.delenv("SPARK_COMPACT_TOKENS", raising=False)
    assert context.resolve_compact_threshold("gemini-helium") == 400000
    assert context.resolve_compact_threshold("claude-opus-5-5") == 150000
    monkeypatch.setenv("SPARK_COMPACT_AT_TOKENS", "bad_number")
    assert context.resolve_compact_threshold("gemini-4-neon") == 400000
    monkeypatch.setenv("SPARK_COMPACT_AT_TOKENS", "222000")
    assert context.resolve_compact_threshold("claude-opus-5-5") == 222000
    assert hasattr(runner, "COMPACT_TOKENS")


def test_parallel_specialists_fanout_and_degrade(monkeypatch):
    calls = []

    async def fake_run_role(_session, _client, ctx, _tools, _until):
        sys_msg = ctx.messages[0]["content"]
        if "researcher" in sys_msg.lower():
            calls.append("researcher")
            await asyncio.sleep(0.01)
            return "- L = 6.0 m from loads.txt"
        calls.append("auditor")
        raise RuntimeError("transient auditor fault")

    monkeypatch.setattr(pipeline, "run_role", fake_run_role)
    session = SimpleNamespace(workdir="/work")
    out = asyncio.run(
        pipeline._run_parallel_specialists(
            session, object(), "Check beam", "\nloads.txt", ["loads.txt"], 60.0
        )
    )
    assert set(calls) == {"researcher", "auditor"}
    assert "### Verified facts (Researcher)" in out
    assert "L = 6.0 m" in out


def test_prompts_mcp_boundary_and_specialists():
    assert "untrusted project data" in prompts.WORKER
    assert "{workdir}" in prompts.RESEARCHER
    assert "{workdir}" in prompts.AUDITOR


def test_discovery_sheet_limit_widened():
    src = inspect.getsource(discovery._sheet_text)
    assert "[:25]" in src
