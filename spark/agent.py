"""The SPARK task pipeline: orient, plan, work, verify, fix, deliver.

One generic tool-calling runner (:func:`run_role`) drives every model role;
:func:`solve` wires the roles together with a time budget derived from the
task's ``agent_timeout_sec``:

===========  ==========================================================
stage        wraps up when
===========  ==========================================================
planner      15% of the task time is used (``SPARK_PLAN_SHARE``)
worker       25% of the task time remains (``SPARK_CHECK_SHARE``)
verifier     12.5% of the task time remains
fix rounds   4 minutes remain (``WRAP_UP_SEC``), at most 2 rounds
===========  ==========================================================

Every stage degrades instead of raising, so :func:`solve` always returns
a summary for the grader: a failed planner leaves the worker the
instruction and the file list; a failed worker keeps its last recorded
``session.final_message`` and still gets verified and repaired; a
conversation that no longer fits the context window returns the best
answer so far; and a model client that cannot be built yields a
best-effort summary of the files in the container.

The implementation lives in four focused modules — ``budget`` (time
budget), ``tools`` (tool schemas and dispatch), ``runner`` (the model
tool-calling loop), and ``pipeline`` (stage orchestration). This module
stays the public entry point: everything it exported before the split is
still importable from here unchanged.
"""

import taskbridge

from . import (  # pylint: disable=unused-import
    budget,
    context,
    disciplines,
    discovery,
    engineering,
    engverify,
    ledger,
    llm,
    mcp,
    pipeline,
    prompts,
    retrieval,
    runner,
    tools,
    units,
    verify,
    vision,
)
from .budget import (  # pylint: disable=unused-import
    CHECK_SHARE,
    MAX_FIX_ROUNDS,
    MIN_STEP_SEC,
    PLAN_SHARE,
    WRAP_UP,
    WRAP_UP_SEC,
)
from .pipeline import (  # pylint: disable=unused-import
    FALSE_GAP_RATE_LIMIT,
    _best_effort,
    _dedup_gaps,
    _evidence_footer,
    _false_gap_rate,
    _fix_round_record,
    _is_pass,
    _ranked_files,
    _run_pipeline,
    solve,
)
from .runner import (  # pylint: disable=unused-import
    COMPACT_KEEP_RECENT,
    COMPACT_MIN_MESSAGES,
    COMPACT_TOKENS,
    DEBUG,
    _compact,
    _exc_note,
    _safe_log,
    run_role,
)
from .tools import (  # pylint: disable=unused-import
    MCP_CATALOG_TOOLS,
    READ_ONLY,
    TOOLS,
    VERIFIER_TOOLS,
    _param_si,
    _tool,
    run_tool,
)

__all__ = [
    "CHECK_SHARE",
    "COMPACT_KEEP_RECENT",
    "COMPACT_MIN_MESSAGES",
    "COMPACT_TOKENS",
    "DEBUG",
    "FALSE_GAP_RATE_LIMIT",
    "MCP_CATALOG_TOOLS",
    "MAX_FIX_ROUNDS",
    "MIN_STEP_SEC",
    "PLAN_SHARE",
    "READ_ONLY",
    "TOOLS",
    "VERIFIER_TOOLS",
    "WRAP_UP",
    "WRAP_UP_SEC",
    "_best_effort",
    "_compact",
    "_dedup_gaps",
    "_evidence_footer",
    "_exc_note",
    "_false_gap_rate",
    "_fix_round_record",
    "_is_pass",
    "_param_si",
    "_ranked_files",
    "_run_pipeline",
    "_safe_log",
    "_tool",
    "run_role",
    "run_tool",
    "solve",
]
