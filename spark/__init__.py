"""SPARK: a plan-work-verify engineering agent harness for PLE-Bench.

Package layout (one owner per module; public signatures are contracts):

- ``agent``      compatibility facade over the pipeline modules
- ``budget``     time budget: stage wrap-up marks and tunable shares
- ``tools``      tool schemas, tool dispatch, and unit normalization
- ``runner``     the model tool-calling loop, logging, and compaction
- ``pipeline``   task pipeline: orient, plan, work, verify, fix, deliver
- ``llm``        model transport: retries, usage reporting, effort levels
- ``context``    conversation state: clipping, shortening, cache marks
- ``prompts``    role system prompts for planner, worker, verifier
- ``discovery``  project file inventory and preview inside the task container
- ``disciplines`` discipline detection and engineering guidance packs
- ``retrieval``  lightweight relevance ranking over indexed file text
- ``ledger``     evidence ledger: engineering values tied to their sources
- ``mcp``        task MCP server integration (when the task provides servers)
- ``verify``     programmatic deliverable checks independent of the model
- ``engineering`` deterministic engineering calculation solvers
- ``engverify``  independent mathematical checks for engineering solvers
- ``units``      unit conversion and dimensional helpers
- ``vision``     PDF drawing rendering and multimodal image attachment
- ``agentx``     determinism, circuit breaker, secure channel, language, trace
"""

__version__ = "0.3.8"
