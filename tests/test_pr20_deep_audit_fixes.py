"""Regression tests for PR #20 deep code & architecture audit fixes."""

import asyncio
import json
import math
from types import SimpleNamespace

from spark import context, gates, mcp, memory, tools, units, verify


def test_units_deg_rad_conversion_exact():
    val_si, dim_deg = units.to_si(90.0, "deg")
    f_rad, dim_rad = units.parse_unit("rad")
    assert units.dim_ok(dim_deg, dim_rad)
    assert math.isclose(val_si / f_rad, math.pi / 2.0, rel_tol=1e-9)
    assert math.isclose(units.from_si(math.pi, "deg")[0], 180.0, rel_tol=1e-9)


def test_units_common_aliases_supported():
    for tok, expected_factor in (
        ("kNm", 1e3),
        ("N-m", 1.0),
        ("kN-m", 1e3),
        ("GW", 1e9),
        ("kips", 4448.2216152605),
        ("m3/s", 1.0),
        ("m2", 1.0),
    ):
        factor, _dim = units.parse_unit(units.clean_unit(tok))
        assert math.isclose(factor, expected_factor, rel_tol=1e-9), tok


def test_verified_value_gaps_catches_kNm_and_N_dash_m():
    solves = [
        {
            "problem": "beam_udl",
            "status": "verified",
            "outputs": {"M_max": 54000.0, "delta_max": 0.0206},
        }
    ]
    assert gates.verified_value_gaps("Bending moment = 99 kNm", solves)
    assert gates.verified_value_gaps("Bending moment = 99000 N-m", solves)
    assert gates.verified_value_gaps("Bending moment = 54 kNm", solves) == []


def test_standard_calc_gaps_reduces_false_positives():
    assert gates.standard_calc_gaps(
        "Replace the old fire pump seal and verify motor alignment schedule.", []
    ) == []
    assert gates.standard_calc_gaps(
        "تحليل قصر المسافة بين الأعمدة وتحديد تيار الهواء.", []
    ) == []
    assert gates.standard_calc_gaps(
        "The balcony has a 1.2 m cantilever; check the railing deflection criteria.", []
    ) == []
    # True positives still fire
    assert gates.standard_calc_gaps("احسب تيار قصر الدائرة لمحول التوزيع", [])
    assert gates.standard_calc_gaps("Size the pump power for 20 L/s at 30 m head", [])


def test_verify_extract_paths_arabic_and_quoted_spaces():
    ar = verify.extract_paths("اقرأ ملف input.csv ثم اكتب التقرير report.md", "/work")
    assert ar == ["/work/report.md"], ar
    en = verify.extract_paths("Given input.csv, the deliverable is report.md.", "/work")
    assert en == ["/work/report.md"], en
    quoted = verify.extract_paths('Save "Final Report.pdf" and `Load Calc.xlsx`', "/work")
    assert "/work/Final Report.pdf" in quoted
    assert "/work/Load Calc.xlsx" in quoted


def test_verify_deliverables_preserves_hard_gates_on_no_paths_and_errors():
    class FakeConstraintLedger:
        def failed_hard(self):
            return [SimpleNamespace(cid="C1", description="FS >= 1.5", evidence="FS=1.1")]

        def unknown_hard(self):
            return []

    class BoomSession:
        workdir = "/work"

        async def exec(self, *_args, **_kwargs):
            raise RuntimeError("exec down")

    res_no_paths = asyncio.run(
        verify.verify_deliverables(
            BoomSession(), "", "", instruction="Check beam deflection",
            constraint_ledger=FakeConstraintLedger(),
        )
    )
    assert any("constraint G=0 FAILED [C1]" in p for p in res_no_paths)

    res_exec_err = asyncio.run(
        verify.verify_deliverables(
            BoomSession(), "Write report.md", "", instruction="Write report.md",
            constraint_ledger=FakeConstraintLedger(),
        )
    )
    assert any("constraint G=0 FAILED [C1]" in p for p in res_exec_err)


def test_json_key_gaps_bool_inf_and_m_count():
    gaps = gates._json_key_gaps(
        "r.json",
        {
            "deflection_mm": True,
            "length_m": "inf",
            "total_m_count": "5",
            "reaction_kN_endA": "36",
        },
    )
    assert any("deflection_mm" in g and "boolean" in g for g in gaps)
    assert any("length_m" in g and "non-finite" in g for g in gaps)
    assert any("reaction_kN_endA" in g for g in gaps)
    assert not any("total_m_count" in g for g in gaps)


def test_citation_regex_preserves_arabic_diacritics():
    hits = gates._CITE_FILE_RX.findall("راجع التَّقرير.pdf ومذكرة التَّصميم_2.xlsx")
    assert "التَّقرير.pdf" in hits
    assert "التَّصميم_2.xlsx" in hits


def test_context_estimate_prompt_tokens_arabic_weight():
    en_ctx = context.Context("sys", "a" * 4000)
    ar_ctx = context.Context("sys", "أ" * 4000)
    assert ar_ctx.estimate_prompt_tokens() > en_ctx.estimate_prompt_tokens() * 1.8


def test_mcp_select_supports_arabic_tokens():
    sample = [
        ("sheets", {"name": "read_sheet", "description": "قراءة جدول الكميات"}),
        ("pdf", {"name": "extract_pdf", "description": "استخراج نص المخطط"}),
    ]
    ranked = mcp.select(sample, "جدول الكميات")
    assert ranked and ranked[0][1]["name"] == "read_sheet"


def test_solve_engineering_deg_param_stays_degrees():
    class DummySession:
        workdir = "/tmp"

        def time_left(self):
            return 60.0

    fn = {
        "name": "solve_engineering",
        "arguments": json.dumps({
            "problem": "terzaghi_bearing",
            "params": {
                "c": {"value": 20, "unit": "kPa"},
                "q_sur": {"value": 18, "unit": "kPa"},
                "gamma": {"value": 18, "unit": "kN/m^3"},
                "B": {"value": 2, "unit": "m"},
                "phi_deg": {"value": 30, "unit": "deg"},
                "q_applied": {"value": 150, "unit": "kPa"},
            },
        }),
    }
    out = json.loads(asyncio.run(tools.run_tool(DummySession(), fn)))
    assert out["status"] == "verified"
    assert math.isclose(out["answer_si"]["N_q"], 18.4011, rel_tol=1e-3)


def test_edit_file_blocks_absolute_path_escape():
    class DummySession:
        workdir = "/work"

        async def read_file(self, _p):
            raise AssertionError("should not read outside workdir")

    fn = {
        "name": "edit_file",
        "arguments": json.dumps({
            "path": "/etc/passwd",
            "old_text": "root",
            "new_text": "x",
        }),
    }
    out = asyncio.run(tools.run_tool(DummySession(), fn))
    assert "escapes workdir" in out


def test_memory_record_locked_append(tmp_path):
    ledger = tmp_path / "mem.jsonl"
    assert memory.record(
        "t1", "structural", ["orient", "work", "verify"],
        False, 1, ["missing: report.md"], ["notes.txt"], path=str(ledger),
    )
    lessons = memory.load_lessons(path=str(ledger), discipline="structural")
    assert lessons and "missing: report.md" in lessons[0]
