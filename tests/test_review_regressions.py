"""Regression tests for the five defects found in the 2027-01-01 review.

Each test pins the fixed behavior of one finding; together they run the
exact scenarios that reproduced the defects on v0.3.8/v0.3.9 main
(58df797) and must keep passing on every later commit.
"""
import asyncio
import sys

import pytest

sys.path.insert(0, ".")
sys.path.insert(1, "..")

from spark import context, disciplines, runner  # noqa: E402
from spark.engineering import EngineeringError, npv_euac, sim_error_metrics  # noqa: E402
from spark.verify import extract_paths  # noqa: E402


def test_path_extraction_keeps_longer_ooxml_extensions():
    """BUG1: the extension alternation must not truncate xlsm/docm/pptm/jsonl/xlsb."""
    out = extract_paths(
        "Please write book.xlsm, letter.docm, deck.pptm, events.jsonl"
        " and data.xlsb to disk."
    )
    assert "book.xlsm" in out
    assert "letter.docm" in out
    assert "deck.pptm" in out
    assert "events.jsonl" in out
    assert "data.xlsb" in out
    assert "book.xls" not in out


def test_path_extraction_still_matches_sentence_endings():
    r"""The (?!\w) boundary must keep matching paths followed by punctuation."""
    out = extract_paths("Write the calculations to out/report.md. Then stop.")
    assert "out/report.md" in out


def test_ranked_uses_full_arabic_normalization():
    """BUG2: ranked() must fold hamza/tatweel forms exactly like detect()."""
    assert disciplines.detect("أنشائي") == "structural"
    assert disciplines.ranked("أنشائي") == [(3, "structural")]
    hits = disciplines.ranked("أنشائي وكهربائي")
    names = {name for _, name in hits}
    assert {"structural", "electrical"} <= names
    assert disciplines.detect_secondary("أنشائي وكهربائي") in {
        "structural", "electrical"}


def _compact_and_check():
    class FakeReply:
        text = "SUMMARY_NOTE_MARKER: condensed history"
        tool_calls = []
        finish_reason = "stop"
        usage = (0, 0)
        turn = {"role": "assistant", "content": text}

    class FakeClient:
        async def chat(self, messages, tools, **kwargs):
            return FakeReply()

    class FakeSession:
        async def log(self, text):
            pass

    ctx = context.Context("system prompt", "THE_ORIGINAL_TASK_INSTRUCTION_ABC123")
    for i in range(30):
        ctx.add({"role": "user", "content": f"u{i} " + "x" * 200})
        ctx.add({"role": "assistant", "content": f"a{i} " + "y" * 200})
    ran = asyncio.run(runner._compact(FakeSession(), FakeClient(), ctx))
    body = "".join(str(m.get("content", "")) for m in ctx.messages)
    return ran, body


def test_compaction_preserves_the_original_task_instruction():
    """BUG3: tier-2 compaction keeps messages[:2] (system + task) verbatim."""
    ran, body = _compact_and_check()
    assert ran is True
    assert "THE_ORIGINAL_TASK_INSTRUCTION_ABC123" in body
    assert "SUMMARY_NOTE_MARKER" in body


def test_npv_euac_tiny_rate_matches_zero_rate_limit():
    """BUG5a: tiny r must not divide by zero, and pvf must approach n
    (a prior partial fix collapsed pvf to 0.0 by dividing (1 - 1/disc) by r)."""
    out = npv_euac(100.0, 10.0, 0.0, 1e-16, 1)
    assert out["pv_factor"] == pytest.approx(1.0)
    assert out["crf"] == pytest.approx(1.0)
    assert out["npv_cost"] == pytest.approx(110.0)
    assert out["euac"] == pytest.approx(110.0)
    big = npv_euac(0.0, 1.0, 0.0, 1e-16, 100)
    assert big["pv_factor"] == pytest.approx(100.0, rel=1e-6)
    assert big["crf"] == pytest.approx(0.01, rel=1e-6)


def test_npv_euac_overflow_raises_engineering_error():
    """BUG5b: a discount factor beyond float range becomes a tool-visible error."""
    with pytest.raises(EngineeringError):
        npv_euac(1.0, 1.0, 0.0, 0.5, 2000)


def test_sim_error_metrics_allows_float_noise_at_large_scale():
    """BUG6: invariants use a relative tolerance, not an absolute 1e-9."""
    metrics = sim_error_metrics([0.0] * 10, [1000000000.5910996] * 10)
    assert metrics["rmse"] == pytest.approx(metrics["bias"], rel=1e-9)


def test_sim_error_metrics_large_scale_noise_case_from_audit():
    """BUG6: the exact pair that tripped the old absolute 1e-9 tolerance
    (verified raising EngineeringError on main 58df797) must pass under
    the relative guard."""
    metrics = sim_error_metrics(
        [0.0, 0.0], [1000000000.0, 1000000009.2948073]
    )
    assert metrics["rmse"] == pytest.approx(metrics["bias"], rel=1e-9)


def test_run_tool_converts_arithmetic_faults_to_error_strings():
    """BUG5c: a raw ArithmeticError inside a solver (concrete_takeoff
    overflows on 1e200-scale inputs) must reach the model as an error
    string via run_tool, never abort the work step."""
    import json

    from spark import tools as tools_mod

    class FakeSession:
        async def log(self, text):
            pass

    args = json.dumps({
        "problem": "concrete_takeoff",
        "params": {"L": 1e200, "W": 1e200, "t": 1e200, "waste": 0.0},
    })
    state = {"files": set(), "solves": []}
    result = asyncio.run(tools_mod.run_tool(
        FakeSession(),
        {"name": "solve_engineering", "arguments": args},
        None, None, state, None,
    ))
    assert result.startswith("error: ")
    assert "OverflowError" in result


def test_sim_error_metrics_invariants_hold_on_deterministic_fuzz():
    """rmse >= |bias| and max_abs >= rmse are mathematically implied, so the
    guard only exists to catch float noise; normal data must never raise."""
    cases = [
        ([0.0] * 10, [1.0] * 10),
        ([1.0, 2.0, 3.0], [1.1, 1.9, 3.2]),
        ([100.0, -50.0], [90.0, -60.0]),
        ([0.0] * 64, [1e9 + 0.5910996] * 64),
        (list(range(100)), [v + 0.5 for v in range(100)]),
    ]
    for observed, predicted in cases:
        metrics = sim_error_metrics(observed, predicted)
        assert metrics["rmse"] >= abs(metrics["bias"]) - 1e-9 * max(
            1.0, abs(metrics["bias"]), metrics["rmse"])
