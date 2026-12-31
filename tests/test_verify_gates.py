"""Tests for the rubric-facing content gates on text deliverables.

A calculation deliverable with no numbers, or numbers with no units
anywhere in a long memo, is a rubric loss the judge cannot recover; the
gates flag only these strong signals to avoid false fix-round churn.
"""

from spark.verify import content_gap_problems

_LONG = "Engineering assessment of the existing structure. " * 60  # no digits
_LONG_NUMBERS = (
    "The calculated demand is 1250 against a capacity of 2100, with a "
    "utilization of 0.595 across all reported load cases in the table. "
    * 20
)
_LONG_UNITS = (
    "The calculated demand is 1250 kPa against a capacity of 2100 kPa, "
    "with a utilization of 0.595 across all reported load cases. "
    * 20
)


def test_numberless_deliverable_flagged():
    problems = content_gap_problems(_LONG, "report.md", "Prepare a report")
    assert len(problems) == 1
    assert "no numeric values" in problems[0]
    assert "report.md" in problems[0]


def test_units_missing_when_instruction_asks_calculations():
    problems = content_gap_problems(
        _LONG_NUMBERS, "calc.md", "Prepare a calculation package for the load"
    )
    assert len(problems) == 1
    assert "without any unit" in problems[0]


def test_units_gap_not_raised_for_a_narrative_task():
    problems = content_gap_problems(
        _LONG_NUMBERS, "narrative.md", "Summarize the meeting notes"
    )
    assert problems == []


def test_units_present_clears_the_gate():
    problems = content_gap_problems(
        _LONG_UNITS, "calc.md", "Prepare a calculation package for the load"
    )
    assert problems == []


def test_short_notes_are_not_scanned():
    assert content_gap_problems("All good.", "note.md", "calculate the load") == []
    assert content_gap_problems("", "empty.md", "calculate the load") == []
