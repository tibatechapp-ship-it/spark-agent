"""Shared rate-limit backoff across concurrent harness processes.

A benchmark sweep runs several tasks in parallel, each with its own
``llm.ModelClient`` retry loop. When the shared gateway starts answering
429, every process discovers it independently and retries on its own
cadence — the retries themselves become part of the storm (observed
2027-01-01: dozens of cascaded 429s across five concurrent tasks).

This module adds one small coordination point: a process that hits a 429
records it in a shared file, and every process about to retry waits a
little longer if a *sibling* saw a 429 within the last cooldown window.
It is advisory only — a crashed writer, a stale file, or contention can
never make things worse than the client's own backoff, because the
suggested wait is capped and only ever *extends* an existing wait.

Opt-in through ``SPARK_SHARED_BACKOFF_FILE``: unset (the default), both
functions are no-ops and the retry behavior is byte-identical to before.
"""

import fcntl
import json
import os
import time

_COOLDOWN_SEC = 20.0
_MAX_SUGGESTED_WAIT = 30.0
_MAX_FILE_BYTES = 4096


def _path():
    """The shared state file, or ``None`` when coordination is off."""
    return os.environ.get("SPARK_SHARED_BACKOFF_FILE") or None


def _read_stamp(path):
    """The newest 429 timestamp in the shared file, or 0.0."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read(_MAX_FILE_BYTES)
        data = json.loads(raw) if raw.strip() else {}
        return float(data.get("last_429", 0.0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0.0


def _write_stamp(path, stamp):
    """Atomically records `stamp` as the newest 429 (advisory lock).

    Rewrites the file in place under an exclusive flock ("r+", never
    append mode — append writes would land past a previously truncated
    region and corrupt the JSON).
    """
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
        with os.fdopen(fd, "r+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.seek(0)
                raw = fh.read(_MAX_FILE_BYTES)
                try:
                    prev = float((json.loads(raw) if raw.strip() else {}).get("last_429", 0.0))
                except (ValueError, TypeError, AttributeError):
                    prev = 0.0
                newest = max(prev, float(stamp))
                fh.seek(0)
                json.dump({"last_429": newest}, fh)
                fh.truncate()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return True
    except OSError:
        return False


def note_429(path=None, now=None):
    """Records that this process just saw a 429 (for siblings to see).

    Args:
      path: Override for the state file (defaults to the env).
      now: Timestamp override (tests); defaults to the wall clock.

    Returns:
      True when the note was recorded; False when coordination is off or
      the write failed (never raises).
    """
    target = path if path is not None else _path()
    if not target:
        return False
    return _write_stamp(target, time.time() if now is None else float(now))


def suggested_wait(path=None, now=None):
    """Extra seconds a retry should add because a sibling hit a 429.

    Args:
      path: Override for the state file (defaults to the env).
      now: Timestamp override (tests); defaults to the wall clock.

    Returns:
      Seconds to add on top of the client's own wait: 0 when coordination
      is off or no sibling 429 is recent; otherwise the remaining share of
      the cooldown window, capped at :data:`_MAX_SUGGESTED_WAIT`.
    """
    target = path if path is not None else _path()
    if not target:
        return 0.0
    now = time.time() if now is None else float(now)
    stamp = _read_stamp(target)
    if stamp <= 0:
        return 0.0
    remaining = _COOLDOWN_SEC - (now - stamp)
    if remaining <= 0:
        return 0.0
    return min(_MAX_SUGGESTED_WAIT, remaining)
