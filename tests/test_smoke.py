"""Smoke tests: every module imports and its baseline behavior holds.

The full suite (protocol end-to-end with a mock evaluator and a scripted
fake model, time-budget, and verification tests) lives alongside this file
and grows with the harness.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def test_imports():
    import spark.agent  # pylint: disable=unused-import
    import spark.context
    import spark.disciplines
    import spark.discovery
    import spark.ledger
    import spark.llm
    import spark.mcp
    import spark.prompts
    import spark.retrieval
    import spark.verify
    import taskbridge  # pylint: disable=unused-import


def test_discipline_detect():
    from spark.disciplines import detect

    assert detect("Size the feeder cable and check voltage drop") == "electrical"
    assert detect("Check the seismic diaphragm shear capacity") == "structural"
    assert detect("Grade the site and design the drainage") == "civil"
    assert detect("Cooling tower heat rejection and pump flow") == "mechanical"
    assert detect("Write a memo about nothing in particular") == "general"


def test_ledger_records_and_conflicts():
    from spark.ledger import FactLedger

    ledger = FactLedger()
    ledger.add("42", "loads.xlsx", "B7", unit="kW", discipline="electrical")
    ledger.add("42", "loads.xlsx", "B7", unit="kW")
    ledger.add("45", "loads.xlsx", "B7", unit="kW")
    conflicts = ledger.conflicts()
    assert len(conflicts) == 1
    assert "42" in ledger.render() and "loads.xlsx" in ledger.render()
    try:
        ledger.add("1", "")
        raise AssertionError("sourceless fact accepted")
    except ValueError:
        pass


def test_retrieval_ranks():
    from spark.retrieval import ProjectIndex

    index = ProjectIndex()
    index.add_doc("a.md", "cable ampacity and voltage drop for feeders")
    index.add_doc("b.md", "site grading and storm drainage notes")
    hits = index.search("feeder voltage drop", k=2)
    assert hits and hits[0][1] == "a.md"


def test_context_clip_and_shorten():
    from spark import context as ctx_mod
    from spark.context import CUT_KEEP, Context

    assert len(ctx_mod.clip("x" * 50_000)) < 21_000
    ctx = Context("sys", "hello")
    for i in range(10):
        ctx.add_tool(f"call{i}", "r" * (4 * CUT_KEEP))
    assert ctx.shorten() is True
    assert any(len(m["content"]) <= 2 * CUT_KEEP
               for m in ctx.messages if m["role"] == "tool")


def test_verify_extracts_paths():
    from spark.verify import extract_paths

    paths = extract_paths("Write /app/report.md and the table results.xlsx")
    assert "report.md" in " ".join(paths) or paths[0].endswith("report.md")
    assert any(p.endswith("results.xlsx") for p in paths)
