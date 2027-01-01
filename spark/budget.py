"""The SPARK time budget: stage wrap-up marks and tunable shares.

Every stage wraps up before its deadline so :func:`spark.pipeline.solve`
never starts a turn it cannot finish. The shares are fractions of each
task's own ``agent_timeout_sec``:

===========  ==========================================================
stage        wraps up when
===========  ==========================================================
planner      15% of the task time is used (``SPARK_PLAN_SHARE``)
worker       25% of the task time remains (``SPARK_CHECK_SHARE``)
verifier     12.5% of the task time remains
fix rounds   4 minutes remain (``WRAP_UP_SEC``), at most 2 rounds
===========  ==========================================================

A step only starts if at least ``MIN_STEP_SEC`` seconds remain before its
wrap-up, so the harness never starts a turn it cannot finish.
"""

import os

WRAP_UP_SEC = 240  # a fix round wraps up this long before the time limit
MIN_STEP_SEC = 120  # a step needs this much room before its wrap-up
WRAP_UP = {
    "role": "user",
    "content": "Time is up for this step. Stop and reply with your answer.",
}
def _env_float(name, default, *, lo=0.0, hi=0.95):
    raw = os.environ.get(name, "")
    if raw == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value < lo or value > hi or value != value:  # reject NaN / out-of-range
        return default
    return value


def _env_int(name, default, *, lo=0, hi=20):
    raw = os.environ.get(name, "")
    if raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(lo, min(hi, value))


PLAN_SHARE = _env_float("SPARK_PLAN_SHARE", 0.15, lo=0.0, hi=0.5)
CHECK_SHARE = _env_float("SPARK_CHECK_SHARE", 0.25, lo=0.05, hi=0.6)
if PLAN_SHARE + CHECK_SHARE >= 0.9:
    PLAN_SHARE, CHECK_SHARE = 0.15, 0.25
MAX_FIX_ROUNDS = _env_int("SPARK_MAX_FIX_ROUNDS", 2, lo=0, hi=10)
