"""Per-task solver named by the Kaggle submission checklist.

The evaluator starts `serve.py`, which binds the competition WebSocket
protocol and hands each task session to :func:`solve`. The implementation
lives in `spark.agent`; this module is the stable name the checklist asks
for at the repository root.
"""

from spark.agent import solve

__all__ = ["solve"]
