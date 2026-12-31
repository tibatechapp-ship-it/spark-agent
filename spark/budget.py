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
PLAN_SHARE = float(os.environ.get("SPARK_PLAN_SHARE", "0.15"))
CHECK_SHARE = float(os.environ.get("SPARK_CHECK_SHARE", "0.25"))
MAX_FIX_ROUNDS = int(os.environ.get("SPARK_MAX_FIX_ROUNDS", "2"))
