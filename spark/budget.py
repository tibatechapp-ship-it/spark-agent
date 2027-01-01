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
import time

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

# Stage 2 caps each task at 100M tokens (input, cached input included, plus
# output). The harness stops short of that so in-flight calls stay inside it.
TOKEN_BUDGET = _env_int("SPARK_TOKEN_BUDGET", 90_000_000,
                        lo=10_000, hi=100_000_000)


class TokenBudgetExhausted(RuntimeError):
    """The task's cumulative token budget cannot cover another call."""


class TokenBudget:
    """Cumulative token meter shared by every model call of one task."""

    def __init__(self, limit=None):
        self.limit = TOKEN_BUDGET if limit is None else limit
        self.used = 0
        self.reserved = 0
        self.reserve_floor = int(self.limit * 0.03)

    def remaining(self):
        return max(0, self.limit - self.used - self.reserved)

    def spent_share(self):
        return min(1.0, self.used / self.limit) if self.limit else 1.0

    def reached(self, left_share):
        """Whether only `left_share` of the budget (or the reserve) is left."""
        return self.remaining() <= max(self.reserve_floor,
                                       self.limit * left_share)

    def charge(self, tokens):
        self.used += max(0, int(tokens))

# Optional shorter clock for local development runs. 0 (the default, and the
# submitted setting) keeps the evaluator's full task time.
DEV_TIME_LIMIT_SEC = _env_int("SPARK_DEV_TIME_LIMIT_SEC", 0, lo=0, hi=21600)


def cap_clock(session, limit=None):
    """Shortens `session.time_left` to at most `limit` seconds from now."""
    limit = DEV_TIME_LIMIT_SEC if limit is None else limit
    if not limit:
        return
    original = session.time_left
    end = time.monotonic() + limit

    def capped():
        mine = max(0.0, end - time.monotonic())
        left = original()
        return mine if left is None else min(left, mine)

    session.time_left = capped
