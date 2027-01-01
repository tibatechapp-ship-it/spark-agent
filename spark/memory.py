"""Cross-task run memory: a local JSONL ledger of past runs and lessons.

The competition container is per-task and ephemeral, so anything the
harness learns in one run dies with it. This module keeps that knowledge
on the *harness host*: ``record`` appends one bounded JSON line per
finished run, and ``load_lessons`` renders the most recent records as
compact guidance for the next run's worker — what failed verification
before, which gaps burned fix rounds, which deliverable pitfalls hit.

Everything is opt-in through ``SPARK_MEMORY_FILE``: unset (the default),
both functions are no-ops, so a plain competition run behaves exactly as
before. The file is appended and read with hard caps (tail only, bounded
lines) so a long benchmark session cannot grow the prompt or the load
time without bound. Nothing here ever raises into the pipeline: a broken
memory file degrades to no lessons.
"""

import fcntl
import json
import os

_MAX_LINE_CHARS = 4000
_MAX_RECORDS_SCANNED = 50
_MAX_LESSONS = 3


def _path():
    """The memory file path, or ``None`` when memory is off (default)."""
    return os.environ.get("SPARK_MEMORY_FILE") or None


def record(task_id, discipline, stages, verify_pass, fix_rounds, gaps,
           delivered_files, path=None):
    """Appends one bounded run record to the memory ledger.

    Args:
      task_id: Stable task identifier (id or short hash).
      discipline: Detected discipline string.
      stages: Stage names that ran (orient/plan/work/verify/fix).
      verify_pass: Final verification verdict (bool).
      fix_rounds: Number of fix rounds dispatched.
      gaps: Final open gap strings (truncated here to the first 3).
      delivered_files: Delivered deliverable paths (truncated to 10).
      path: Override for the ledger path (defaults to the env).

    Returns:
      True when a record was written; False when memory is off or the
      write failed (never raises into the pipeline).
    """
    ledger = path if path is not None else _path()
    if not ledger:
        return False
    entry = {
        "task_id": str(task_id)[:64],
        "discipline": str(discipline)[:24],
        "stages": [str(s)[:12] for s in (stages or [])][:6],
        "verify_pass": bool(verify_pass),
        "fix_rounds": int(fix_rounds),
        "gaps": [str(g)[:160] for g in (gaps or [])][:3],
        "delivered_files": [str(f)[:120] for f in (delivered_files or [])][:10],
    }
    line = json.dumps(entry, ensure_ascii=False)[:_MAX_LINE_CHARS]
    try:
        parent = os.path.dirname(ledger)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(ledger, "a", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.write(line + "\n")
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return True
    except OSError:
        return False


def load_lessons(path=None, limit=_MAX_LESSONS, discipline=None):
    """Renders the most recent records as compact worker lessons.

    Args:
      path: Override for the ledger path (defaults to the env).
      limit: Maximum number of lessons rendered.

    Returns:
      A list of short lesson strings, newest first; empty when memory is
      off, the file is missing, or nothing useful is recorded. Only runs
      with something to learn from (failed verification, open gaps, or
      missing deliverables) become lessons — clean passes are noise.
    """
    ledger = path if path is not None else _path()
    if not ledger:
        return []
    try:
        with open(ledger, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return []
    lessons = []
    for raw in reversed(lines[-_MAX_RECORDS_SCANNED:]):
        if len(lessons) >= limit:
            break
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        if discipline and entry.get("discipline") and entry.get("discipline") != discipline:
            continue
        parts = []
        if not entry.get("verify_pass", True):
            parts.append("verification did not pass")
        if entry.get("fix_rounds"):
            parts.append(f"{entry['fix_rounds']} fix round(s) burned")
        gaps = entry.get("gaps") or []
        if gaps:
            parts.append("open gaps: " + "; ".join(g[:80] for g in gaps[:2]))
        delivered = entry.get("delivered_files") or []
        if not delivered:
            parts.append("no deliverable landed on disk")
        if not parts:
            continue  # a clean run teaches nothing
        head = str(entry.get("task_id", "?"))[:24]
        lessons.append(f"[{head}] " + " — ".join(parts))
    return lessons


def lessons_block(path=None, discipline=None):
    """The lessons as a ready-to-prepend prompt fragment, or ``""``."""
    lessons = load_lessons(path, discipline=discipline)
    if not lessons:
        return ""
    return ("## Lessons from previous runs on this benchmark\n"
            "(carried over from the harness; verify them against the"
            " current task)\n- " + "\n- ".join(lessons))
