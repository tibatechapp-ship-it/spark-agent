"""Phase-2/3 generalization tests: coding + research disciplines, the
citation-existence gate, cross-task memory, shared backoff, the verifier
effort seam, and the local bench scorer."""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conftest import FakeSession  # noqa: E402  (needs the path bootstrap)
from spark import backoff, disciplines, gates, memory  # noqa: E402


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""

# ------------------------------------------------------------ disciplines
def test_coding_discipline_detected_and_packed():
    assert disciplines.detect(
        "Write markdown_table.py with a pytest test suite, stdlib only,"
        " covering edge cases") == "coding"
    assert disciplines.guidance_for(
        "Write a python module and its test suite").startswith("Coding")


def test_research_discipline_detected_and_packed():
    assert disciplines.detect(
        "Answer the six questions below, citing the source file for each"
        " answer; document review of the project correspondence") == "research"
    assert disciplines.guidance_for(
        "Document review: answer each question below with citations"
        " to the sources").startswith("Document-research")


@pytest.mark.parametrize("text", [
    "Write a memo about nothing in particular",
    "the product list and inventory",
    "download the archive",
    "Size the feeder cable and check voltage drop",
])
def test_engineering_and_general_tasks_do_not_turn_into_coding_or_research(text):
    assert disciplines.detect(text) not in ("coding", "research")


# ----------------------------------------------------------- citation gate
async def test_citation_gate_flags_missing_cited_file(tmp_path):
    (tmp_path / "spec.md").write_text("f'c = 30 MPa per section 5.2\n")
    (tmp_path / "answers.md").write_text(
        "Q1: Rev C per nonexistent_report.txt (page 3).")
    session = FakeSession(workdir=tmp_path, instruction="Document review:"
                          " answer each question below and cite the sources.")
    gaps = await gates.citation_gaps(
        session, [str(tmp_path / "answers.md")], session.instruction,
        _read(tmp_path / "answers.md"))
    assert any("nonexistent_report.txt" in g for g in gaps)


async def test_citation_gate_silent_on_real_citations(tmp_path):
    (tmp_path / "spec.md").write_text("f'c = 30 MPa per section 5.2\n")
    (tmp_path / "answers.md").write_text("Q2: 30 MPa per spec.md section 5.2.")
    session = FakeSession(workdir=tmp_path, instruction="Document review:"
                          " cite the sources for each answer.")
    gaps = await gates.citation_gaps(
        session, [str(tmp_path / "answers.md")], session.instruction,
        _read(tmp_path / "answers.md"))
    assert gaps == []


async def test_citation_gate_silent_outside_research(tmp_path):
    (tmp_path / "answers.md").write_text("see nonexistent_report.txt")
    session = FakeSession(workdir=tmp_path, instruction="Write the memo.")
    gaps = await gates.citation_gaps(
        session, [str(tmp_path / "answers.md")], session.instruction,
        _read(tmp_path / "answers.md"))
    assert gaps == []


# ----------------------------------------------------------------- memory
def test_memory_off_by_default(tmp_path):
    assert memory.record("t1", "structural", ["orient"], True, 0, [], []) is False
    assert memory.lessons_block() == ""


def test_memory_record_and_lessons_roundtrip(tmp_path, monkeypatch):
    ledger = tmp_path / "memory.jsonl"
    monkeypatch.setenv("SPARK_MEMORY_FILE", str(ledger))
    assert memory.record("t-beam", "structural", ["orient", "work"], False, 2,
                         ["verified-value: 0.0206 mm conflict"],
                         ["results.json"]) is True
    block = memory.lessons_block()
    assert "t-beam" in block and "2 fix round(s)" in block
    assert "0.0206 mm" in block
    monkeypatch.setenv("SPARK_MEMORY_FILE", str(ledger))
    assert memory.lessons_block().startswith("## Lessons from previous runs")


def test_memory_clean_runs_are_not_lessons(tmp_path, monkeypatch):
    ledger = tmp_path / "memory.jsonl"
    monkeypatch.setenv("SPARK_MEMORY_FILE", str(ledger))
    memory.record("t-clean", "civil", ["orient", "work"], True, 0, [],
                  ["memo.md"])
    memory.record("t-lost", "coding", ["orient"], False, 0, [], [])
    lessons = memory.load_lessons()
    assert len(lessons) == 1 and "t-lost" in lessons[0]


def test_memory_broken_file_degrades_to_silence(tmp_path, monkeypatch):
    ledger = tmp_path / "memory.jsonl"
    ledger.write_text("{not json at all\n")
    monkeypatch.setenv("SPARK_MEMORY_FILE", str(ledger))
    assert memory.load_lessons() == []


# ---------------------------------------------------------------- backoff
def test_backoff_off_by_default():
    assert backoff.note_429() is False
    assert backoff.suggested_wait() == 0.0


def test_backoff_note_and_suggest_roundtrip(tmp_path):
    state = tmp_path / "backoff.json"
    now = time.time()
    assert backoff.note_429(str(state), now=now) is True
    wait = backoff.suggested_wait(str(state), now=now + 5)
    assert 0 < wait <= 20.0
    assert backoff.suggested_wait(str(state), now=now + 60) == 0.0


def test_backoff_stale_or_broken_file_degrades(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("not json")
    assert backoff.suggested_wait(str(broken)) == 0.0
    assert backoff.suggested_wait(str(tmp_path / "missing.json")) == 0.0


def test_llm_module_wired_to_shared_backoff():
    from spark import llm
    assert llm.backoff is backoff


# ---------------------------------------------------- verifier effort seam
def test_model_client_accepts_effort_override(monkeypatch):
    from spark import llm
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")
    assert llm.ModelClient(effort="high").effort == "high"
    assert llm.ModelClient(effort="max").effort == "max"


# ------------------------------------------------------------- bench scorer
def test_bench_scorer_scores_golden_containers(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    try:
        import local_bench
    finally:
        sys.path.pop(0)
    beam = tmp_path / "beam"
    beam.mkdir()
    (beam / "results.json").write_text(json.dumps({
        "reaction_kN_endA": 36.0, "reaction_kN_endB": 36.0,
        "max_moment_kNm": 54.0, "midspan_deflection_mm": 20.6,
        "deflection_limit_mm": 24.0, "deflection_ok": True}))
    (beam / "design_memo.md").write_text("# Memo\n" + "x" * 120)
    checks, maximum = local_bench.score_beam(str(beam))
    assert sum(p for _, p in checks) == maximum

    elec = tmp_path / "elec"
    elec.mkdir()
    (elec / "load_calc.csv").write_text(
        "equipment,connected_kW,continuous,design_kW\n"
        "Lighting circuits L1,24.0,Y,30.0\n"
        "Receptacles R1,18.5,N,18.5\n"
        "HVAC AHU-1,36.0,N,36.0\n"
        "Kitchen equipment K1,22.5,Y,28.125\n"
        "Elevator pump P2,11.0,N,11.0\n"
        "TOTAL,112.0,,123.625\n")
    current = 123.625 * 1e3 / (1.7320508 * 400 * 0.90)
    (elec / "load_summary.md").write_text(
        "Electrical load summary for the MERIDIAN service: total design"
        f" load {123.625:.3f} kW, total connected load 112.0 kW, computed"
        f" service current {current:.3f} A at 400 V three-phase pf 0.90")
    checks, maximum = local_bench.score_elec(str(elec))
    assert sum(p for _, p in checks) == maximum
