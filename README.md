<div align="center">

# ⚡ SPARK Agent

**Plan · Work · Verify — an engineering agent harness for [PLE-Bench](https://ple-bench.com)**

[![CI](https://github.com/tibatechapp-ship-it/spark-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/tibatechapp-ship-it/spark-agent/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Benchmark](https://img.shields.io/badge/benchmark-PLE--Bench-009FDB)](https://ple-bench.com)

</div>

SPARK Agent is a harness for the **Physical-Engineering's Last Exam (PLE)**
competition: an 85-task benchmark of real professional engineering work —
calculation packages, design reviews, drawing revisions, technical memos —
across **structural, civil, electrical, and mechanical** disciplines.

Given a task, SPARK drives a Google-sponsored model over the competition's
WebSocket protocol: it reads the project's files (drawings, spreadsheets,
specifications, correspondence), plans the deliverables, computes with
code, writes each file exactly where the task asks, and verifies its own
work — independently — before delivering.

## Deterministic techniques (from AgentX)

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

## Why it works

| | |
|---|---|
| 🧭 **Staged pipeline** | orient → plan → work → verify → fix, on a time budget derived from each task's own deadline — the agent always delivers before the clock runs out |
| 🧮 **Compute, don't guess** | the worker computes with code, carries units through every calculation, and records key values in an evidence ledger with conflict detection |
| 🔍 **Independent verification** | a fresh verifier conversation re-opens every deliverable and recomputes the numbers; programmatic checks confirm paths, formats, and sizes — gaps go back for bounded fix rounds |
| 🏗️ **Engineering-aware** | discipline detection tunes guidance (units, formulas, code checks) for civil, structural, electrical, and mechanical tasks |
| 🔌 **Protocol-native** | built on the official `taskbridge` implementation; task MCP tool servers are discovered and exposed selectively when a task provides them |

## Architecture

```mermaid
flowchart TB
    subgraph env["Competition environment"]
        EV["Evaluator"]
        TC["Task container<br>(project files, no network)"]
    end
    subgraph spark["SPARK harness (this repository)"]
        SV["serve.py + taskbridge.py<br>WebSocket protocol"]
        AG["spark.agent.solve"]
        OR["orient<br>inventory · discipline · MCP"]
        PL["plan<br>planner role (read-only)"]
        WK["work<br>worker role + evidence ledger"]
        VF["verify<br>verifier role + programmatic checks"]
    end
    EV -->|"task · cancel"| SV
    SV --> AG --> OR --> PL --> WK --> VF
    VF -->|"gaps (≤ 2 fix rounds)"| WK
    VF -->|"done · final message"| SV
    SV -->|"exec · read_file · write_file · MCP"| TC
```

### Time budget

| Stage | Wraps up when |
|---|---|
| Planner | 15% of the task time is used (`SPARK_PLAN_SHARE`) |
| Worker | 25% of the task time remains (`SPARK_CHECK_SHARE`) |
| Verifier | 12.5% of the task time remains |
| Fix rounds | at most 2, with 4 minutes reserved for wrap-up |

A step only starts when enough time remains to finish it, and every model
call is bounded so the harness always sends `done` before the deadline —
deliverables already written still count even if time runs out.

## Quick start

```bash
# install and run the tests
uv venv && uv pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests/ -q

# offline serve smoke: no Docker, no model key (RESULT: PASS, 7/7 checks)
scripts/serve_smoke.sh

# start the server (speaks the competition protocol on $PORT)
PORT=8900 MODEL_NAME=claude-opus-5-5 python serve.py
```

Running the full dev set (29 public tasks) additionally needs Docker, the
gated [Hugging Face dataset](https://huggingface.co/datasets/google/physical-engineerings-last-exam),
and the model proxy — see [OPERATIONS.md](OPERATIONS.md) and the
[competition quick start](https://github.com/google-research/ple#quick-start).

## Configuration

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
| `SPARK_VERIFY_EFFORT` | worker's | run the verifier at a different reasoning effort (e.g. `high` under a `max` worker) to break shared blind spots |
| `SPARK_MEMORY_FILE` | off | JSONL ledger of finished runs; lessons from failed runs are prepended to the next worker's prompt |
| `SPARK_SHARED_BACKOFF_FILE` | off | shared 429 state file: concurrent tasks on one host extend each other's retry waits instead of piling onto the storm |

The model endpoint comes from the evaluator at runtime (`MODEL_NAME`,
`OPENAI_BASE_URL`, `OPENAI_API_KEY`) — the harness itself contains no keys
and makes no network calls beyond the model endpoint it is given.

## Repository layout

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
| `spark/verify.py` | Programmatic deliverable checks and forensics |
| `spark/engineering.py` | Deterministic engineering solvers (25 tools + AABB clash check + sim metrics) |
| `spark/engverify.py` | Independent mathematical checks for engineering solvers |
| `spark/units.py` | Unit conversion and dimensional helpers |
| `spark/pngcrop.py` | Standard-library PNG cropping and downscaling |
| `spark/vision.py` | PDF drawing rendering and multimodal image inspection |
| `tests/` | Unit, integration, and end-to-end protocol tests |

## Documentation

- [INSTALL.md](INSTALL.md) — local install, run, and offline smoke
- [CONTRIBUTING.md](CONTRIBUTING.md) — development setup and conventions
- [OPERATIONS.md](OPERATIONS.md) — running the dev set and submitting
- [docs/writeup/README.md](docs/writeup/README.md) — Writeup figures and draft generator
- [ROADMAP.md](ROADMAP.md) — development plan: objectives, workstreams, milestones, risks
- [CHANGELOG.md](CHANGELOG.md)
- [SECURITY.md](SECURITY.md)
- Protocol reference: [`docs/protocol.md`](https://github.com/google-research/ple/blob/main/docs/protocol.md) in the competition repository

## Acknowledgments

- The [PLE benchmark](https://github.com/google-research/ple) team (Google Research)
- `taskbridge.py` is vendored from the competition repository (Apache 2.0)

## License

Apache License 2.0 — an open-source license is required by the
[competition's submission requirements](https://www.kaggle.com/competitions/physical-engineerings-last-exam/overview/submission-requirements)
(the pinned commit must carry an Apache-2.0 or MIT `LICENSE`). The
vendored `taskbridge.py` also remains under Apache 2.0 per
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
