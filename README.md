<div align="center">

<img src="docs/assets/hero.svg" alt="SPARK Agent: a self-checking agent harness for physical engineering" width="100%">

[![CI](https://github.com/tibatechapp-ship-it/spark-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/tibatechapp-ship-it/spark-agent/actions/workflows/ci.yml)
![Tests](https://img.shields.io/badge/tests-702%20passing-2ea043)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Benchmark](https://img.shields.io/badge/benchmark-PLE--Bench-ff8a2a)](https://ple-bench.com)

[Architecture](#architecture) · [Design](#design-principles) · [Quick start](#quick-start) · [Evaluation](#evaluation) · [Reference](#reference)

</div>

SPARK Agent runs a language model the way an engineering office runs a project. It surveys the drawings, spreadsheets, specifications, and correspondence, writes a plan, computes with code, and hands the result to a separate reviewer before delivery. It is built for [Physical Engineering's Last Exam](https://github.com/google-research/ple), an 85-task benchmark of professional engineering work.

## Architecture

<img src="docs/assets/pipeline.svg" alt="Pipeline: orient, plan, work, verify, deliver, with up to two fix rounds" width="100%">

## Design principles

| Principle | How SPARK applies it |
|---|---|
| **The task is the authority** | Instructions, criteria, and project documents override generic guidance and textbook solvers. |
| **Compute, then trace** | Numbers come from code. Key values are recorded with unit and source, and disagreements under one key are flagged. |
| **Review in a fresh context** | A separate reviewer reopens the deliverables. A PASS given without inspecting anything is sent back. |
| **Block on facts, advise on guesses** | Missing or malformed files force a fix. Heuristic findings (constraints, citations, placeholders, test runs, JSON types) reach the reviewer as hints. |
| **Budget is a first-class input** | Time and a 90M-token cap are split across stages, and every call is bounded by the deadline. |
| **Always deliver something** | Each stage degrades on failure, so work already written still counts. |

## Capabilities

<table>
<tr>
<td width="50%" valign="top"><b>Engineering toolkit</b><br>28 deterministic solvers with dimensional checks and a second computation, a 3D clash check with three clearance modes, and simulation error metrics.</td>
<td width="50%" valign="top"><b>Document understanding</b><br>Text extraction from PDF and Office files, BM25 retrieval with rank fusion, paged reads for long files, and zoomable drawing inspection.</td>
</tr>
<tr>
<td valign="top"><b>Deliverable builders</b><br>Spreadsheets, Word documents, and PDF reports written from structured data with the standard library alone: typed cells, formulas with their results, real heading styles, repeating table headers. Valid in every container, with any model.</td>
<td valign="top"><b>Never ends empty</b><br>Fix rounds restore deliverables they break, and a run that leaves a promised path empty gets an honest file that says so instead of a missing file.</td>
</tr>
<tr>
<td valign="top"><b>Project applications</b><br>Discovers MCP servers, keeps core readers for each app in view, and exposes the rest through schema-aware search. Planner and reviewer get read-only access.</td>
<td valign="top"><b>Model runtime</b><br>One OpenAI-compatible client with streaming, backoff, parameter fallbacks, prompt caching, and compaction that accounts for hidden reasoning.</td>
</tr>
</table>

## Quick start

```bash
git clone https://github.com/tibatechapp-ship-it/spark-agent.git
cd spark-agent
uv venv && uv pip install -r requirements.txt -r requirements-dev.txt
source .venv/bin/activate

python -m pytest tests/ -q   # unit, integration, and protocol tests
scripts/serve_smoke.sh       # offline end-to-end smoke, no Docker or key
```

To serve the competition protocol:

```bash
PORT=8900 MODEL_NAME=claude-opus-5-5 python serve.py
```

## Evaluation

> [!NOTE]
> **Status.** The harness is validated offline. Its score with the declared model, `google-cloud/claude-opus-5-5`, has not been measured. The committed `artifacts/` were produced with `grok-4.7` (15M-token cap per task) and graded locally with `grok-4.7` as judge. The [writeup](docs/writeup/submission/WRITEUP.md) has the details.

The full dev set needs Docker, the gated [Hugging Face dataset](https://huggingface.co/datasets/google/physical-engineerings-last-exam), and model access. See [OPERATIONS.md](OPERATIONS.md) and [docs/DOCKER_EVALUATION.md](docs/DOCKER_EVALUATION.md).

```bash
# 12 programmatically graded tasks on the pinned candidate
scripts/docker_eval.sh --checks-only

# paired comparison against an official baseline and ablated variants
python3 scripts/ablation.py run --ple ~/ple --env-file ~/ple-local.env --out ~/spark-study
```

`scripts/ablation.py` reports the mean paired difference with a 95% bootstrap interval. `scripts/writeup_report.py` turns real results into figures and a draft.

## Reference

<details>
<summary><b>Stage budgets</b></summary>

| Stage | Wraps up when |
|---|---|
| Planner | 15% of the task time is used (`SPARK_PLAN_SHARE`) |
| Worker | 25% of the task time remains (`SPARK_CHECK_SHARE`) |
| Verifier | 12.5% of the task time remains |
| Fix rounds | at most 2, with 4 minutes reserved for wrap-up; the last round gets only a logged structural check; deliverables broken by a fix are restored |

A step only starts when enough time remains to finish it, and every model
call is bounded so the harness always sends `done` before the deadline —
deliverables already written still count even if time runs out.

</details>

<details>
<summary><b>Configuration</b></summary>

Environment variables (all optional):

| Variable | Default | Purpose |
|---|---|---|
| `SPARK_PLAN_SHARE` | `0.15` | fraction of task time for planning |
| `SPARK_CHECK_SHARE` | `0.25` | task-time fraction reserved for verify + fix |
| `SPARK_MAX_FIX_ROUNDS` | `2` | verifier → worker fix rounds |
| `SPARK_MAX_OUTPUT_TOKENS` | `32000` | per-call output cap |
| `SPARK_COMPACT_AT_TOKENS` | `150000` | token threshold for proactive context compaction |
| `SPARK_TOKEN_BUDGET` | `90000000` | cumulative input + output tokens per task (cached input included), split across stages like time |
| `SPARK_DEV_TIME_LIMIT_SEC` | `0` (off) | shorter per-task clock for local development runs only |
| `SPARK_REASONING_EFFORT` | model-specific | override the reasoning level; `off` omits the parameter |
| `SPARK_STREAM` | `1` | stream model responses (`0` for endpoints without streaming) |
| `SPARK_DEBUG` | off | `1` logs full tracebacks at every degradation point |
| `SPARK_PHASE1_GATES` | `1` | phase-1 verification gates (standard-calc coverage, verified-value cross-check, red-tests, JSON types, final-message hygiene); `0` disables |
| `SPARK_INPUT_DIGEST` | `1` | quote supersession/revision lines found in the extracted input text into the planner's and worker's preamble (no second read, nothing excluded); `0` disables |
| `SPARK_STRICT_GATES` | off | `1` makes heuristic gates force fix rounds and restores the diagnostic footer |
| `SPARK_NO_ROLLBACK` | off | `1` stops restoring deliverables that a fix round broke |
| `SPARK_NO_RESTART` | off | `1` disables the single fresh-conversation restart after a worker failure |
| `SPARK_NO_SCAFFOLD` | off | `1` stops writing a last-resort file at instruction-named deliverable paths a run leaves empty |
| `SPARK_NO_PLAN`, `SPARK_NO_VERIFY`, `SPARK_NO_GUIDANCE` | off | ablation switches that skip one component |
| `SPARK_VERIFY_EFFORT` | worker's | run the verifier at a different reasoning effort (e.g. `high` under a `max` worker) to break shared blind spots |
| `SPARK_MEMORY_FILE` | off | JSONL ledger of finished runs; lessons from failed runs are prepended to the next worker's prompt |
| `SPARK_SHARED_BACKOFF_FILE` | off | shared 429 state file: concurrent tasks on one host extend each other's retry waits instead of piling onto the storm |

The model endpoint comes from the evaluator at runtime (`MODEL_NAME`,
`OPENAI_BASE_URL`, `OPENAI_API_KEY`) — the harness itself contains no keys
and makes no network calls beyond the model endpoint it is given.

</details>

<details>
<summary><b>Repository layout</b></summary>

| Path | Purpose |
|---|---|
| `submission.yaml` | Entry declaration for the competition |
| `serve.py` | WebSocket endpoint |
| `harness.py` | Per-task solver (`solve`) named by the Kaggle file checklist |
| `taskbridge.py` | Competition protocol (vendored from the PLE repo, Apache 2.0) |
| `requirements.txt` | The only third-party imports: `openai`, `websockets`, `==`-pinned |
| `scripts/serve_smoke.sh` | Offline serve smoke: builds the venv, drives one task, no Docker or key |
| `INSTALL.md` | Local install, run, and offline smoke (developer) |
| `OPERATIONS.md` | Owner runbook: kit check, dev set, artifacts, submission |
| `spark/agent.py` | Compatibility facade: every pipeline name stays importable here |
| `spark/budget.py` | Time budget: stage wrap-up marks and tunable shares |
| `spark/tools.py` | Tool schemas, tool dispatch, and unit normalization |
| `spark/runner.py` | The model tool-calling loop, logging, and compaction |
| `spark/guards.py` | Read-only shell filter, inspection and declared-input tracking |
| `spark/pipeline.py` | The pipeline: orient, plan, work, verify, fix, deliver |
| `spark/llm.py` | Model transport: retries, usage, effort levels |
| `spark/context.py` | Conversation state: clipping, shortening, cache marks |
| `spark/prompts.py` | Role prompts for planner, worker, verifier |
| `spark/discovery.py` | Project file inventory and previews |
| `spark/disciplines.py` | Discipline detection and guidance packs |
| `spark/retrieval.py` | BM25 + reciprocal-rank fusion over indexed file text |
| `spark/ledger.py` | Evidence ledger with quantity-aware conflict detection |
| `spark/mcp.py` | Task MCP server integration |
| `scripts/ablation.py` | Paired comparisons of variants on the official evaluator |
| `spark/gates.py` | Heuristic and structural verification gates |
| `spark/verify.py` | Programmatic deliverable checks and forensics |
| `spark/engineering.py` | Deterministic engineering solvers (28 tools + AABB clash check + sim metrics) |
| `spark/engverify.py` | Independent mathematical checks for engineering solvers |
| `spark/units.py` | Unit conversion and dimensional helpers |
| `spark/pngcrop.py` | Standard-library PNG cropping and downscaling |
| `spark/documents.py` | PDF and Office text extraction, including comments, tracked changes, and hidden sheets |
| `spark/checkpoint.py` | Restores deliverables broken during a fix round |
| `spark/scaffold.py` | Writes an honest, format-valid file at a promised deliverable path a run leaves empty |
| `spark/builders.py` | XLSX, DOCX, and PDF writers behind the `write_spreadsheet`, `write_document`, and `write_pdf` tools |
| `spark/vision.py` | PDF drawing rendering and multimodal image inspection |
| `tests/` | Unit, integration, and end-to-end protocol tests |

</details>

<details>
<summary><b>Deterministic primitives from AgentX</b></summary>

`spark/agentx/` ports five hardened primitives from the deterministic
[AgentX](https://github.com/tibatechapp-ship-it/AgentX) engine (MIT), with
live integration status noted explicitly:

- **Goal language detection** *(wired into `pipeline.py` & `disciplines.py`)* —
  Arabic diacritic stripping (plus alef/tatweel folding for discipline routing)
  and ar/en/mixed/fr/es classification (`spark.agentx.language`).
- **Circuit breaker** *(wired into `spark/mcp.py`)* — isolates repeatedly
  failing MCP servers per session (3 consecutive transport faults, 2-tick
  cooldown before probing recovery); wall-clock-free with hashable snapshots
  (`spark.agentx.resilience`).
- **Run trace** *(wired into `pipeline.py` `finally:`, opt-in via `SPARK_TRACE_PATH`)* —
  writes one safe final JSONL record per solve with `stages`, `verify_pass`,
  `fix_rounds`, and `delivered_files` (`spark.agentx.trace`).
- **Determinism gate** *(standalone opt-in library primitive)* — runs a stage
  twice from clean state, strips declared timing keys, and compares canonical
  SHA-256 hashes, reporting the first differing paths (`spark.agentx.determinism`).
- **Secure channel** *(standalone opt-in library primitive)* — HMAC-SHA256
  envelopes with anti-replay sequencing and key rotation for
  harness-to-harness integrity (`spark.agentx.secure_channel`).

</details>

## Documentation

| Guide | Contents |
|---|---|
| [INSTALL.md](INSTALL.md) | Local install, run, and offline smoke |
| [OPERATIONS.md](OPERATIONS.md) | Running the dev set and submitting |
| [Writeup](docs/writeup/submission/WRITEUP.md) | Design rationale, failure analysis, and limits |
| [Figures](docs/writeup/README.md) | Writeup figures and draft generator |
| [ROADMAP.md](ROADMAP.md) · [CHANGELOG.md](CHANGELOG.md) | Plans and history |
| [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md) | Conventions and security policy |
| [Protocol](https://github.com/google-research/ple/blob/main/docs/protocol.md) | Official competition protocol |

## Acknowledgments

- The [PLE benchmark](https://github.com/google-research/ple) team (Google Research)
- `taskbridge.py` is vendored from the competition repository (Apache 2.0)

## License

Apache License 2.0 — an open-source license is required by the
[competition's submission requirements](https://www.kaggle.com/competitions/physical-engineerings-last-exam/overview/submission-requirements)
(the pinned commit must carry an Apache-2.0 or MIT `LICENSE`). The
vendored `taskbridge.py` also remains under Apache 2.0 per
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
