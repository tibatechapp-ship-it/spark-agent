# SPARK Agent

A plan-work-verify engineering agent harness for the
[PLE](https://github.com/google-research/ple) (Physical-Engineering's Last
Exam) harness competition: one WebSocket server that drives a
Google-sponsored model through each task over the competition protocol.

## How it works

For every task the evaluator connects to `serve.py` and sends the task;
SPARK runs a staged pipeline with a time budget derived from the task's
`agent_timeout_sec`:

1. **Orient** (programmatic): inventory the project files, detect the
   discipline, discover the task's MCP tool servers when present.
2. **Plan**: a planner role (read-only tools) inspects the files and writes
   a per-deliverable plan: exact paths, formats, data sources, method, and
   checks.
3. **Work**: a worker role executes the plan — computing with code, keeping
   units, writing each deliverable exactly where the task asks, drafting
   early and refining.
4. **Verify**: an independent verifier role re-opens every deliverable and
   recomputes the key numbers; programmatic checks confirm paths, formats,
   and sizes. Gaps go back to the worker for up to two fix rounds.
5. **Deliver**: the worker's last summary is the `final_message`.

## Layout

| Path | Purpose |
|---|---|
| `submission.yaml` | Entry declaration: model, install, serve |
| `serve.py` | WebSocket endpoint; hands each task to `spark.agent.solve` |
| `taskbridge.py` | Competition protocol implementation (vendored from the PLE repo, Apache 2.0) |
| `requirements.txt` | The only third-party imports: `openai`, `websockets`, `==`-pinned |
| `INSTALL.md` | Local install, run, and offline smoke (developer) |
| `OPERATIONS.md` | Owner runbook: kit check, dev set, artifacts, submit |
| `scripts/serve_smoke.sh` | Offline serve smoke: build venv, drive one task, no Docker or key |
| `tests/` | Pytest suite, including `test_submission.py` (schema, deps, hygiene) |
| `spark/agent.py` | The pipeline and the generic tool-calling runner |
| `spark/llm.py` | Model transport: retries, usage, effort levels |
| `spark/context.py` | Conversation state: clipping, shortening, cache marks |
| `spark/prompts.py` | Planner / worker / verifier prompts |
| `spark/discovery.py` | Project file inventory and previews |
| `spark/disciplines.py` | Discipline detection and guidance packs |
| `spark/retrieval.py` | Relevance ranking over indexed file text |
| `spark/ledger.py` | Evidence ledger: values tied to sources |
| `spark/mcp.py` | Task MCP server integration |
| `spark/verify.py` | Programmatic deliverable checks |

## Running locally

Offline, with nothing but Python 3.12 and uv (see `INSTALL.md`):

```bash
scripts/serve_smoke.sh    # builds the submission venv, then: RESULT: PASS (7/7 checks)
python -m pytest tests/   # 20 passed, 1 skipped until artifacts/ is committed
```

Against the real evaluation stack, from a clone of the
[competition repository](https://github.com/google-research/ple) with this
repository beside it (see `OPERATIONS.md` for the full runbook):

```bash
uv run python -m kit check ../spark-agent     # build, model, listen, smoke
uv run python eval/run.py ../spark-agent      # dev set; writes artifacts/
```

The dev set needs Docker, a Hugging Face read token for the gated PLE
dataset, and (for `google-cloud` models) the local model proxy from
`kit/model_proxy`; the offline tests need none of those:

```bash
python -m pytest tests/
```

## License

Apache 2.0. `taskbridge.py` is vendored from the PLE competition
repository; the pipeline builds on the plan-work-verify pattern of its
`plan-verify` sample.
