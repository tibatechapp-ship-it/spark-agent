"""SPARK agent harness entry point.

Hands every incoming task session to :func:`spark.agent.solve`, which runs the
plan-work-verify pipeline over the competition protocol implemented by the
vendored ``taskbridge`` module.
"""

import spark.agent
import taskbridge

if __name__ == "__main__":
    taskbridge.run(spark.agent.solve)
