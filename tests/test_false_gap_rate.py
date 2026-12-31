"""Labeled reference-set measurement of the fix-round false-gap rate.

Definition (``spark.pipeline._false_gap_rate``): a *gap* is one deduplicated
problem string handed to a fix round. Against a labeled reference case a
reported gap is **true** when its category matches a defect the case injected
or is labeled to expose, and **false** otherwise — including every gap raised
on a clean control. ``false_gap_rate = false_gaps / (true_gaps + false_gaps)``
(``0.0`` when no gaps are reported); the ROADMAP target is below 10%
(``FALSE_GAP_RATE_LIMIT``).

This covers the programmatic gap producer (``verify_deliverables``) on an
offline reference set ONLY: the 18 labeled defect cases plus three clean
controls (valid formats, instruction input-context mention, long design-review
narrative). The narrative control deliberately keeps the word "design" in its
instruction, which trips the conservative unit-discipline keyword check and
supplies one measured false gap; the aggregate rate is still below the 10%
target, and the exact reference tallies are pinned in the tests below.
LLM-verifier gaps on the 29-task dev set are a separate measurement and still
need the Docker run; their false-gap rate remains pending.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # pylint: disable=wrong-import-position

from conftest import FakeSession  # pylint: disable=wrong-import-position
from test_defect_injection import (  # pylint: disable=wrong-import-position
    _defect_cases,
    _make_docx,
    _make_xlsx,
    _make_zip,
    _valid_ifc,
    _valid_pdf,
)
from spark import agent  # pylint: disable=wrong-import-position
from spark.ledger import ConstraintLedger  # pylint: disable=wrong-import-position
from spark.pipeline import (  # pylint: disable=wrong-import-position
    FALSE_GAP_RATE_LIMIT,
    _dedup_gaps,
    _false_gap_rate,
)
from spark.verify import verify_deliverables  # pylint: disable=wrong-import-position

_DEFECT_CATEGORIES = {
    "missing_file": {"missing", "count"},
    "empty_file": {"empty"},
    "wrong_xlsx_magic": {"format"},
    "empty_zip": {"format"},
    "corrupt_zip_crc": {"format"},
    "xlsx_ref_error": {"xlsx_errors"},
    "xlsx_div0_error": {"xlsx_errors"},
    "docx_placeholder_todo": {"placeholder"},
    "docx_placeholder_insert": {"placeholder"},
    "docx_missing_document_xml": {"format"},
    "corrupt_json": {"format"},
    "truncated_pdf": {"format"},
    "ifc_missing_header_and_entities": {"format", "ifc_empty"},
    "ifc_empty_entities": {"ifc_empty"},
    "markdown_tbd_placeholder": {"placeholder"},
    "text_with_nul_bytes": {"format"},
    "hard_constraint_g0": {"constraint"},
    "instruction_only_missing_deliverable": {"instruction_missing"},
}


def _gap_category(problem):
    """Returns the category token used to label a reported gap string."""
    text = str(problem).strip()
    if text.startswith("constraint "):
        return "constraint"
    if text.startswith("the task names a deliverable not found anywhere"):
        return "instruction_missing"
    head, sep, _ = text.partition(":")
    return head.strip().lower() if sep else "other"


async def _clean_case_problems(root):
    """Returns ``(case_name, problems)`` for every zero-defect control."""
    results = []

    all_dir = root / "clean" / "all_formats"
    all_dir.mkdir(parents=True)
    files = {
        "report.md": ("# Design Report\nMax moment = 120.5 kN-m.\n", False),
        "values.json": (json.dumps({"M_max_kNm": 120.5, "ok": True}), False),
        "table.csv": ("member,M_kNm,status\nB1,120.5,PASS\n", False),
        "calc.xlsx": (_make_xlsx('<row r="1"><c r="A1"><v>120.5</v></c></row>'), True),
        "memo.docx": (_make_docx("All structural checks pass with margin."), True),
        "drawing.pdf": (_valid_pdf(), True),
        "site.ifc": (_valid_ifc(), False),
        "package.zip": (
            _make_zip({"report.md": b"Complete.", "table.csv": b"a,b\n1,2\n"}),
            True,
        ),
    }
    for name, (payload, is_bytes) in files.items():
        path = all_dir / name
        if is_bytes:
            path.write_bytes(payload)
        else:
            path.write_text(payload, encoding="utf-8")
    ledger = ConstraintLedger()
    ledger.record("C1", "Deflection <= L/360", kind="hard", status="pass",
                  evidence="10.2 mm")
    plan = "Deliver: " + ", ".join(files.keys())
    probs = await verify_deliverables(
        FakeSession(workdir=all_dir), plan, "All deliverables written.",
        instruction=plan, constraint_ledger=ledger,
    )
    results.append(("clean_all_formats", probs))

    input_dir = root / "clean" / "input_context"
    (input_dir / "data").mkdir(parents=True)
    (input_dir / "data" / "input.json").write_text(
        '{"load_kN": 120.5}', encoding="utf-8",
    )
    (input_dir / "report.md").write_text(
        "# Report\nLoad = 120.5 kN.\n", encoding="utf-8",
    )
    probs = await verify_deliverables(
        FakeSession(workdir=input_dir),
        "1. Write report.md",
        "Wrote report.md.",
        instruction="Use the given file data/input.json and then write report.md.",
    )
    results.append(("clean_input_context", probs))

    narrative_dir = root / "clean" / "narrative_design_review"
    narrative_dir.mkdir(parents=True)
    long_memo = (
        "The design review covered the structural scheme, load paths, and "
        "coordination items across all disciplines. Totals were 1250 and "
        "2100 with a utilization of 0.595. "
    ) * 25
    (narrative_dir / "narrative.md").write_text(long_memo, encoding="utf-8")
    probs = await verify_deliverables(
        FakeSession(workdir=narrative_dir),
        "1. Write narrative.md",
        "Wrote narrative.md.",
        instruction="Summarize the meeting notes for the design review.",
    )
    results.append(("clean_narrative_design_review", probs))
    return results


async def _measure(root):
    """Runs the labeled reference set under ``root`` and returns the tallies."""
    root.mkdir(parents=True, exist_ok=True)
    true_gaps = 0
    false_gaps = 0
    missing_expected = {}
    false_details = []

    for name, setup_fn, rel_path, instruction, use_bad_ledger in _defect_cases():
        case_dir = root / "defects" / name
        case_dir.mkdir(parents=True)
        setup_fn(case_dir)
        ledger = None
        if use_bad_ledger:
            ledger = ConstraintLedger()
            ledger.record(
                "C1", "Deflection <= L/360", kind="hard",
                status="fail", evidence="delta=18.2 mm > 13.9 mm",
            )
        probs = await verify_deliverables(
            FakeSession(workdir=case_dir), f"1. Write {rel_path}",
            f"Wrote {rel_path}.", instruction=instruction,
            constraint_ledger=ledger,
        )
        unique, _ = _dedup_gaps(probs)
        expected = _DEFECT_CATEGORIES[name]
        found = set()
        for problem in unique:
            category = _gap_category(problem)
            found.add(category)
            if category in expected:
                true_gaps += 1
            else:
                false_gaps += 1
                false_details.append((name, problem))
        missing = sorted(expected - found)
        if missing:
            missing_expected[name] = missing

    clean_results = await _clean_case_problems(root)
    for name, probs in clean_results:
        unique, _ = _dedup_gaps(probs)
        for problem in unique:
            false_gaps += 1
            false_details.append((name, problem))

    return {
        "true_gaps": true_gaps,
        "false_gaps": false_gaps,
        "total_gaps": true_gaps + false_gaps,
        "false_gap_rate": _false_gap_rate(true_gaps, false_gaps),
        "missing_expected": missing_expected,
        "false_details": false_details,
        "clean_cases": len(clean_results),
    }


_REFERENCE_TALLIES = {
    "true_gaps": 22,
    "false_gaps": 1,
    "total_gaps": 23,
    "clean_cases": 3,
}


def test_false_gap_rate_formula_and_limit():
    assert FALSE_GAP_RATE_LIMIT == 0.10
    assert agent.FALSE_GAP_RATE_LIMIT == FALSE_GAP_RATE_LIMIT
    assert agent._false_gap_rate is _false_gap_rate
    assert _false_gap_rate(0, 0) == 0.0
    assert _false_gap_rate(5, 0) == 0.0
    assert _false_gap_rate(0, 5) == 1.0
    assert _false_gap_rate(9, 1) == pytest.approx(0.10)


@pytest.mark.parametrize(
    "true_gaps,false_gaps",
    [(-1, 0), (0, -1), (-3, -4), ("-1", 0), (0, "-2")],
)
def test_false_gap_rate_rejects_negative_counts(true_gaps, false_gaps):
    with pytest.raises(ValueError, match="non-negative"):
        _false_gap_rate(true_gaps, false_gaps)


@pytest.mark.asyncio
async def test_labeled_reference_set_false_gap_rate_is_exact(tmp_path):
    assert {c[0] for c in _defect_cases()} == set(_DEFECT_CATEGORIES)
    result = await _measure(tmp_path)
    assert result["missing_expected"] == {}
    false_cases = [name for name, _ in result["false_details"]]
    false_categories = [
        _gap_category(problem) for _, problem in result["false_details"]
    ]
    assert false_cases == ["clean_narrative_design_review"]
    assert false_categories == ["content"]
    assert "without any unit" in result["false_details"][0][1]
    assert result["true_gaps"] == _REFERENCE_TALLIES["true_gaps"]
    assert result["false_gaps"] == _REFERENCE_TALLIES["false_gaps"]
    assert result["total_gaps"] == _REFERENCE_TALLIES["total_gaps"]
    assert result["clean_cases"] == _REFERENCE_TALLIES["clean_cases"]
    assert result["false_gap_rate"] == pytest.approx(1 / 23)
    assert result["false_gap_rate"] < FALSE_GAP_RATE_LIMIT


@pytest.mark.asyncio
async def test_reference_false_gap_measurement_matches_pinned_tallies(tmp_path):
    first = await _measure(tmp_path / "run1")
    second = await _measure(tmp_path / "run2")
    keys = ("true_gaps", "false_gaps", "total_gaps", "clean_cases")
    for result in (first, second):
        assert {key: result[key] for key in keys} == _REFERENCE_TALLIES
        assert result["false_gap_rate"] == pytest.approx(1 / 23)
        assert result["missing_expected"] == {}
    assert first["false_gap_rate"] == second["false_gap_rate"]
