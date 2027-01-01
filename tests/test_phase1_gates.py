"""Phase-1 gate tests: every gate catches its observed defect and stays
silent on its clean control (false gaps burn fix rounds, so silence on
clean cases is tested as deliberately as the catches)."""

import json
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conftest import FakeSession  # pylint: disable=wrong-import-position
from spark import gates, verify  # pylint: disable=wrong-import-position

BEAM_INSTRUCTION = (
    "Beam B-12 is simply supported with a uniformly distributed load."
    " Produce results.json with the reactions, bending moment and midspan"
    " deflection, and design_memo.md."
)
BEAM_OUTPUTS = {"R_A": 36000.0, "R_B": 36000.0, "M_max": 54000.0,
                "delta_max": 0.020621585}


def _solve(problem="beam_udl", status="verified", outputs=None):
    return {"problem": problem, "status": status, "checks_passed": 6,
            "outputs": outputs if outputs is not None else BEAM_OUTPUTS}


# ---------------------------------------------------------------- gate 1
def test_standard_calc_flags_missing_verified_solve():
    gaps = gates.standard_calc_gaps(BEAM_INSTRUCTION, [])
    assert len(gaps) == 1 and "beam_udl" in gaps[0]


def test_standard_calc_silent_once_verified():
    assert gates.standard_calc_gaps(BEAM_INSTRUCTION, [_solve()]) == []


def test_standard_calc_needs_review_does_not_count():
    gaps = gates.standard_calc_gaps(BEAM_INSTRUCTION,
                                    [_solve(status="needs_review")])
    assert len(gaps) == 1


def test_standard_calc_output_gate_spares_current_only_tasks():
    # Asking for the service current is not a demand for the power outputs.
    text = ("Size the service: 400 V three-phase, pf 0.90; report the"
            " computed service current in amperes.")
    assert gates.standard_calc_gaps(text, []) == []


def test_standard_calc_fires_when_power_output_requested():
    text = ("Size the service: 400 V three-phase; report the total design"
            " load in kW and the apparent power.")
    gaps = gates.standard_calc_gaps(text, [])
    assert any("three_phase_power" in g for g in gaps)


def test_standard_calc_arabic_signals():
    text = ("الجسر محمل بسيط الإسناد تحت الحمل الموزع؛ أنجز المخرجات:"
            " رد الفعل، العزم، والترخيم.")
    gaps = gates.standard_calc_gaps(text, [])
    assert any("beam_udl" in g for g in gaps)


def test_standard_calc_kill_switch(monkeypatch):
    monkeypatch.setenv("SPARK_PHASE1_GATES", "0")
    assert gates.standard_calc_gaps(BEAM_INSTRUCTION, []) == []


# ---------------------------------------------------------------- gate 2
def test_verified_value_catches_unit_conflict():
    # The observed t1 defect: the meter value printed as "mm".
    memo = "## Deflection\n- Midspan deflection: 0.0206 mm against a 24 mm limit"
    gaps = gates.verified_value_gaps(memo, [_solve()])
    assert len(gaps) == 1 and "verified-value" in gaps[0]


@pytest.mark.parametrize("line", [
    "- Midspan deflection: 20.6 mm against a 24 mm limit",
    "- Midspan deflection: 20.6 against a 24 mm limit",  # bare, display scale
    "- The deflection formula is 5wL^4/384EI and the limit is 24 mm",
])
def test_verified_value_silent_on_consistent_or_absent_values(line):
    assert gates.verified_value_gaps(line, [_solve()]) == []


def test_verified_value_dimension_filter_skips_other_quantities():
    # "12 kN/m" near the word "moment" is the load, not the moment: a
    # force-dimension candidate never contradicts a moment output.
    memo = ("A moment check: the load is 12 kN/m over the span, and the"
            " moment expression is wL^2/8.")
    assert gates.verified_value_gaps(memo, [_solve()]) == []


def test_verified_value_silent_without_verified_solves():
    memo = "Deflection: 0.0206 mm"
    assert gates.verified_value_gaps(memo, []) == []
    assert gates.verified_value_gaps(memo, [_solve(status="needs_review")]) == []


def test_number_parsing_thousands_and_decimal_comma():
    # "12,5 mm" is a decimal comma (12.5, not 125); "1,234.5 mm" is
    # thousands grouping (1234.5, never 1.234) — either misparse would
    # fabricate or swallow a x1000 conflict.
    cands = gates._candidates_near(
        "deflection 12,5 mm and 1,234.5 mm and 1,234 mm",
        gates._QUANTITY_LABELS["delta_max"])
    assert (12.5, "mm") in cands
    assert (1234.5, "mm") in cands
    assert (1234.0, "mm") in cands


# ---------------------------------------------------------------- gate 3
async def test_red_test_gate_catches_failing_suite(tmp_path):
    (tmp_path / "test_broken.py").write_text(textwrap.dedent("""
        import unittest

        class T(unittest.TestCase):
            def test_math(self):
                self.assertEqual(1 + 1, 3)
    """))
    session = FakeSession(workdir=tmp_path, instruction="Write a module and a"
                          " test suite; all tests must pass.")
    paths = [str(tmp_path / "test_broken.py")]
    gaps = await gates.red_test_gaps(session, paths, session.instruction)
    assert len(gaps) == 1 and gaps[0].startswith("red-tests:")


async def test_red_test_gate_silent_on_green_suite(tmp_path):
    (tmp_path / "test_ok.py").write_text(textwrap.dedent("""
        import unittest

        class T(unittest.TestCase):
            def test_math(self):
                self.assertEqual(1 + 1, 2)
    """))
    session = FakeSession(workdir=tmp_path, instruction="Write a module and a"
                          " test suite; all tests must pass.")
    gaps = await gates.red_test_gaps(session, [str(tmp_path / "test_ok.py")],
                                     session.instruction)
    assert gaps == []


async def test_red_test_gate_needs_test_files_or_demand(tmp_path):
    session = FakeSession(workdir=tmp_path, instruction="Write the memo.")
    assert await gates.red_test_gaps(session, [], session.instruction) == []
    # A test file on disk without a test-demanding instruction: not ours.
    (tmp_path / "test_extra.py").write_text("x = 1\n")
    assert await gates.red_test_gaps(session, [str(tmp_path / "test_extra.py")],
                                     session.instruction) == []


# ---------------------------------------------------------------- gate 4
async def test_json_type_gate_catches_string_numbers(tmp_path):
    (tmp_path / "results.json").write_text(json.dumps({
        "reaction_kN_endA": "36", "max_moment_kNm": "54",
        "deflection_ok": "true", "status": "verified", "note": "12",
    }))
    session = FakeSession(workdir=tmp_path, instruction="")
    gaps = await gates.json_type_gaps(session, [str(tmp_path / "results.json")])
    joined = " ".join(gaps)
    assert "reaction_kN_endA" in joined and "deflection_ok" in joined
    assert "status" not in joined and "note" not in joined


async def test_json_type_gate_silent_on_proper_types(tmp_path):
    (tmp_path / "results.json").write_text(json.dumps({
        "reaction_kN_endA": 36.0, "deflection_ok": True, "status": "verified",
    }))
    session = FakeSession(workdir=tmp_path, instruction="")
    gaps = await gates.json_type_gaps(session, [str(tmp_path / "results.json")])
    assert gaps == []


# ---------------------------------------------------------------- gate 5
def test_final_message_rejects_toolcall_leak():
    blob = '{"tool_calls": [{"name": "write_file", "arguments": {}}]}'
    assert not gates.final_message_usable(blob)
    assert not gates.final_message_usable("```json\n" + blob + "\n```")
    assert not gates.final_message_usable("")
    assert not gates.final_message_usable("   ")


def test_final_message_accepts_prose_and_code_with_prose():
    assert gates.final_message_usable("The design memo was delivered; all"
                                      " checks passed.")
    assert gates.final_message_usable("Ran:\n```bash\npython3 calc.py\n```\n"
                                      "All values verified.")


# ------------------------------------------------- integration (pipeline)
@pytest.mark.usefixtures('strict_gates')
async def test_verify_deliverables_wires_gates(tmp_path):
    (tmp_path / "results.json").write_text(json.dumps({
        "reaction_kN_endA": "36", "reaction_kN_endB": "36",
        "max_moment_kNm": "54", "midspan_deflection_mm": "0.0206",
    }))
    session = FakeSession(workdir=tmp_path, instruction=BEAM_INSTRUCTION)
    paths = [str(tmp_path / "results.json")]
    problems = await verify.verify_deliverables(
        session, "", "results.json written", instruction=session.instruction,
        state={"solves": [], "files": set(paths)},
    )
    joined = " ".join(problems)
    assert "standard-calc:" in joined and "json-types:" in joined


async def test_verify_deliverables_without_state_keeps_gates_off(tmp_path):
    (tmp_path / "results.json").write_text(json.dumps({"reaction_kN": "36"}))
    session = FakeSession(workdir=tmp_path, instruction=BEAM_INSTRUCTION)
    problems = await verify.verify_deliverables(
        session, "", "results.json written", instruction=session.instruction,
    )
    joined = " ".join(problems)
    assert "standard-calc:" not in joined and "json-types:" not in joined
