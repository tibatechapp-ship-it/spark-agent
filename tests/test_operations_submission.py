"""The owner runbook must follow the live Kaggle submission path."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_operations_targets_kaggle_writeup_not_closed_portal():
    text = (ROOT / "OPERATIONS.md").read_text(encoding="utf-8")
    assert "2027-01-05 23:59 UTC" in text
    assert "Kaggle Writeup" in text
    assert "/competition/submit" not in text
    assert "491 passed, 2 skipped, 5 subtests passed" in text
    assert "487 passed, 1 skipped" not in text


def test_root_harness_exports_the_pipeline_solver():
    import harness
    import spark.agent
    import serve

    assert harness.solve is spark.agent.solve
    assert serve.harness is harness
    assert (ROOT / "harness.py").is_file()


def test_roadmap_records_the_competition_gate():
    text = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    assert "Competition gate (deadline 2027-01-05 23:59 UTC)" in text
    assert "artifacts/" in text
    assert "Kaggle Writeup" in text
