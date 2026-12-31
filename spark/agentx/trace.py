"""One open JSONL run record per solve (``spark-agentx-trace/1``).

Adapted from AgentX ``agentx/observability.py`` (MIT). Every solve appends
one record with the fields documented here, suitable for feeding external
monitoring. Opt-in: records are written only when ``SPARK_TRACE_PATH`` is set,
so normal competition runs are untouched.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TRACE_SCHEMA = "spark-agentx-trace/1"
TRACE_ENV = "SPARK_TRACE_PATH"


def trace_path() -> Path | None:
    """The configured trace file, or ``None`` when tracing is disabled."""
    value = os.environ.get(TRACE_ENV)
    return Path(value) if value else None


def record(
    task_id: str,
    *,
    language: str,
    discipline: str,
    stages: list[str],
    verify_pass: bool,
    fix_rounds: int,
    delivered_files: list[str],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Append one trace record when tracing is enabled; return it or ``None``.

    Timing clocks live in ``extra`` only and are declared volatile by
    :mod:`spark.agentx.determinism`; the decision fields (stages, verdict,
    delivered files) never contain them.
    """
    path = trace_path()
    if path is None:
        return None
    rec: dict[str, Any] = {
        "schema": TRACE_SCHEMA,
        "task_id": task_id,
        "task_language": language,
        "discipline": discipline,
        "stages": list(stages),
        "verify_pass": bool(verify_pass),
        "fix_rounds": int(fix_rounds),
        "delivered_files": list(delivered_files),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if extra:
        rec.update(extra)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
    with open(path, "ab") as stream:
        stream.write(encoded)
    return rec


def summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate a list of trace records: pass rate and stage coverage."""
    total = len(records)
    passed = sum(1 for r in records if r.get("verify_pass"))
    stages: dict[str, int] = {}
    for record_item in records:
        for stage in record_item.get("stages", []):
            stages[stage] = stages.get(stage, 0) + 1
    return {
        "schema": TRACE_SCHEMA,
        "solves": total,
        "verify_pass": passed,
        "stages": stages,
    }
