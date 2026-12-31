"""Consistency guard for docs/TOOL_GAP_ANALYSIS.md (M1 W1 tabulation).

The tabulation must stay aligned with three live sources of truth:
the deterministic solver catalog, the 29-task manifest, and its own
coverage summary arithmetic. If a solver is added/renamed or a manifest
task changes, this test fails until the document is refreshed.
"""

import json
import re
from pathlib import Path

from spark import engineering

_ROOT = Path(__file__).resolve().parent.parent
_DOC = _ROOT / "docs" / "TOOL_GAP_ANALYSIS.md"
_MANIFEST = _ROOT / "scripts" / "ple_29_tasks_manifest.json"
_AUXILIARY = {"aabb_clash_check", "sim_error_metrics"}
_PURE_NON_CALC_TASKS = {
    "landscape-sheet-revision",
    "solar-witness-test-package",
    "division-26-specifications",
    "permission-to-operate-memo",
}


def _mapping_rows(text):
    """Parses the per-task markdown table into {task_id: (tools, coverage)}."""
    rows = {}
    for line in text.splitlines():
        match = re.match(r"^\|\s*\d+\s*\|\s*`([^`]+)`\s*\|", line)
        if not match:
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        assert len(cells) == 7, f"unexpected mapping row shape: {line}"
        task_id = match.group(1)
        tools = re.findall(r"`([^`]+)`", cells[4])
        coverage = cells[5]
        assert task_id not in rows, f"duplicate task row: {task_id}"
        rows[task_id] = (tools, coverage)
    return rows


def test_tool_gap_doc_matches_catalog_and_manifest():
    """Every solver and every one of the 29 manifest tasks is mapped."""
    text = _DOC.read_text(encoding="utf-8")
    manifest = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    manifest_ids = {task["id"] for task in manifest["tasks"]}
    assert len(manifest_ids) == 29

    catalog = set(engineering.TOOLS)
    allowed_tools = catalog | _AUXILIARY
    for name in sorted(allowed_tools):
        assert f"`{name}`" in text, f"catalog tool missing from doc: {name}"

    rows = _mapping_rows(text)
    assert set(rows) == manifest_ids, (
        f"doc/manifest drift: missing={sorted(manifest_ids - set(rows))}, "
        f"extra={sorted(set(rows) - manifest_ids)}"
    )
    for task_id, (tools, coverage) in rows.items():
        assert coverage in {"direct", "partial", "none"}, task_id
        assert (coverage == "none") == (not tools), (
            f"coverage/tool mismatch for {task_id}: {tools} {coverage}"
        )
        unknown = set(tools) - allowed_tools
        assert not unknown, f"{task_id} lists non-catalog tools: {unknown}"

    covered = sum(1 for _, cov in rows.values() if cov != "none")
    breakdown = {
        status: sum(1 for _, cov in rows.values() if cov == status)
        for status in ("direct", "partial", "none")
    }
    total = len(rows)
    pct = round(100 * covered / total)
    assert f"**{covered}/{total}** ({pct}%)" in text, (
        f"summary count drift: expected {covered}/{total} ({pct}%)"
    )
    assert (
        f"**{breakdown['direct']}** direct, **{breakdown['partial']}** partial, "
        f"**{breakdown['none']}** none"
    ) in text, f"breakdown drift: {breakdown}"

    assert _PURE_NON_CALC_TASKS <= manifest_ids
    for task_id in _PURE_NON_CALC_TASKS:
        assert rows[task_id][1] == "none", (
            f"pure non-calculation task expected uncovered: {task_id}"
        )
    calc_total = total - len(_PURE_NON_CALC_TASKS)
    calc_covered = covered
    calc_pct = round(100 * calc_covered / calc_total)
    assert f"**{calc_covered}/{calc_total}** ({calc_pct}%)" in text, (
        f"calculation coverage drift: expected "
        f"{calc_covered}/{calc_total} ({calc_pct}%)"
    )
