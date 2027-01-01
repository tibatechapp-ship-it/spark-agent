"""Writeup generator: figures and tables come only from run results."""

import json
import xml.etree.ElementTree as ET

import pytest

from scripts import writeup_report as wr


def _run(tmp_path, name, model, scores, **extra):
    tasks = [{"id": i, "score": s, "measured": s is not None,
              "kind": "ok" if s is not None else "evaluator",
              "seconds": 600, "tokens": {"input": 900, "output": 100}}
             for i, s in scores.items()]
    for t in tasks:
        t["score"] = t["score"] or 0.0
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"model": model, "judge_model": "j", "tasks": tasks, **extra}))
    return f"{name}={path}"


def test_report_from_results(tmp_path):
    a = _run(tmp_path, "A", "m1", {"data-hall-mep-routing": 1.0, "foundation-strategy": 0.0})
    b = _run(tmp_path, "B", "m2", {"data-hall-mep-routing": 0.4, "roof-deck-design": None})
    out = tmp_path / "out"
    assert wr.main(["--out", str(out), "--run", a, "--run", b, "--sha", "a" * 40]) == 0
    for name in ("architecture", "score_vs_cost", "failure_breakdown"):
        ET.parse(out / f"{name}.svg")
    md = (out / "writeup_draft.md").read_text()
    assert "**0.500**" in md
    assert "| B | `m2` | 1/1 | 0.400 | 1,000 | 10.0 |" in md
    assert "measured 2 of 29" in md


def test_report_refuses_missing_or_regraded_results(tmp_path):
    out = str(tmp_path / "out")
    empty = _run(tmp_path, "E", "m", {"roof-deck-design": None})
    regrade = _run(tmp_path, "R", "m", {"roof-deck-design": 0.5}, artifacts=True)
    good = _run(tmp_path, "G", "m", {"roof-deck-design": 0.5})
    for args in (["--out", out], ["--out", out, "--run", empty],
                 ["--out", out, "--run", regrade],
                 ["--out", str(wr.ROOT / "docs" / "x"), "--run", good]):
        with pytest.raises(SystemExit):
            wr.main(args)
