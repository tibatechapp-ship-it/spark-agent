# SPARK Agent — Development Roadmap

This is the working plan for taking SPARK from a passing PLE-Bench entry
to a reliably scoring one. Every milestone carries measurable acceptance
criteria; nothing is "done" because it was written, only because it was
measured. The plan is maintained alongside [CHANGELOG.md](CHANGELOG.md):
shipped items move there, upcoming items live here.

## Competition gate (deadline 2027-01-05 23:59 UTC)

Offline M1 work (checklists, builder recipes, injected-defect catch rate,
chaos tests, manifest-level tool-gap tabulation) is already on `main`.
`artifacts/` currently holds dev-task output produced by SPARK v0.3.21 with
`grok-4.7` (15M-token cap per task) and graded locally with `grok-4.7` as
judge; see `docs/writeup/submission/WRITEUP.md`.
A full, measured entry still needs:

1. Run the 29 public tasks with the official kit and commit the resulting
   `artifacts/` in the same commit as the harness. The repository root
   already includes `serve.py` and `harness.py`.
2. Pass `kit artifacts` and `kit check --cancel-test` on that commit.
3. Record real per-task scores, cost, and failures. Do not invent them.
4. Submit the Kaggle Writeup with the repository URL, the 40-character
   commit SHA, and the three required figures.

Only the items above belong to the competition window. Every milestone
date below falls after the competition close. They form a separate
post-competition measurement plan and do not replace the gate above.

## Objectives

The four properties the competition actually scores, in priority order:

| # | Objective | Measured as |
|---|---|---|
| O1 | Deadline safety | fraction of tasks that send `done` before the deadline; target 100% — the harness must never forfeit |
| O2 | Deliverable completeness | programmatic pass rate: every path the task requests exists, non-empty, and format-valid |
| O3 | Numerical correctness | key values recomputed by an independent method (verified tools, verifier role) with units intact; on real tasks, the per-task dev-set score and the share of deterministic checks passed (unmeasured) |
| O4 | Budget efficiency | token spend per task within the competition allowance; no context exhaustion |

## Baseline (v0.3.19)

- 25 deterministic engineering solvers plus `aabb_clash_check` and `sim_error_metrics`, each
  cross-checked by a second computation and tested with golden values (structural,
  civil, electrical, and mechanical disciplines).
- Multimodal visual inspection (`spark/vision.py`) transporting PDF
  drawing renders over the 10 MB `read_file` protocol path, with
  automatic text-only fallback.
- Staged pipeline with per-stage time budgets, 1800 s per-read timeout,
  proactive context compaction, bounded fix rounds, and rollback of
  deliverables a fix round breaks.
- `read_document` for PDF and Office text, including comments, tracked
  changes, hidden sheets, and XLSX dates and percentages.
- 600+ offline tests (unit, integration, end-to-end protocol, style guard,
  submission schema, injected-defect catch-rate suite, and transport chaos
  suite; the current count is in [CHANGELOG.md](CHANGELOG.md)) plus an
  offline serve smoke — no Docker, no model key.
- No live result exists for the declared model or for this version.
- Instruction-driven deliverable verification with input-context-aware
  path extraction, XLSX/DOCX/IFC forensics, zip-bomb guards, and
  hard-constraint findings (`G=0/G=1`) that are advisory by default.
- Apache-2.0 license verified against competition submission rules.

## Workstreams

### W1 — Deterministic tool library

Cover the calculations the dev set actually asks for.

- Inventory the 29 public dev tasks *(manifest-level tabulation shipped
  in `docs/TOOL_GAP_ANALYSIS.md`; full prompt-level audit pending HF
  dataset access)*; tabulate every numeric request and map it to an
  existing tool or a gap. Grow the library gap-first, not
  formula-book-first.
- Every tool ships with ≥2 independent checks, ≥3 golden cases, sabotage
  tests, and dimension-checked parameters.
- Candidate families: RC section capacity (rectangular stress block),
  steel connection checks, trapezoidal/open-channel sections, detention
  storage, and fan and pump affinity laws.
- Target: coverage, with no tool-count goal (25 solvers already exist);
  acceptance = a prompt-level dev-set tabulation shows ≥70% of numeric
  requests served by a verified tool. The manifest-level estimate in
  `docs/TOOL_GAP_ANALYSIS.md` does not satisfy this.

### W2 — Verification depth

- Phase-2 generalization *(shipped on main / Unreleased)*: coding and
  research discipline packs (weighted signals, EN+AR), the
  citation-existence gate for research deliverables, cross-task memory
  (`SPARK_MEMORY_FILE`), the verifier effort seam
  (`SPARK_VERIFY_EFFORT`), shared 429 backoff
  (`SPARK_SHARED_BACKOFF_FILE`), and the local bench
  (`scripts/local_bench.py`) packaging the review methodology as a
  repeatable regression harness.
- Phase-1 gates *(shipped on main / Unreleased)*: five evidence-backed
  programmatic checks from the 2027-01-01 head-to-head review —
  standard-calc coverage, verified-value cross-check (unit- and
  dimension-aware), red-test delivery, JSON key typing, final-message
  hygiene — wired into `verify_deliverables(state=...)`, each tested
  against its clean control, jointly switchable via
  `SPARK_PHASE1_GATES=0` (`spark/gates.py`).
- Instruction-driven checklists *(shipped in v0.3.0)*: parses the task
  instruction itself (not just plan and summary) for required paths,
  parts, and constraints; feeds the checklist to both the verifier role
  and the programmatic checks.
- Deliverable builders *(shipped on main / Unreleased)*: validated xlsx/docx
  generation recipes for the container's python3, documented in the
  worker prompt, so binary deliverables stop being a per-task
  improvisation.
- False-PASS measurement *(shipped in `tests/test_defect_injection.py`)*:
  18 injected defect cases across formats/constraints/missing files
  measured against clean controls (target ≥90% catch rate, 0% false
  positives).
- Fix-round economics *(logging shipped in `spark/agent.py`; offline
  labeled reference set shipped in `tests/test_false_gap_rate.py`; dev-set
  false-gap rate measurement pending Docker run)*: logs per-round gap
  counts, dedup drops, and dispositions plus a `fix_economics:` run
  summary. False-gap rate = false gaps / (true gaps + false gaps) over
  deduplicated gap strings, where a gap is false when its category has no
  matching defect (or it is raised on a clean control); target <10%
  (`spark.pipeline.FALSE_GAP_RATE_LIMIT`).
- Engineering quality on real tasks *(unmeasured)*: record the per-task
  score and the share of deterministic checks passed on the 12
  checks-graded tasks. That first full run sets the baseline. Acceptance
  for later changes = the mean score on those tasks does not fall below
  the baseline by more than the measured repeat-run variance, and no
  previously passing task regresses to zero. No absolute score target is
  set before a baseline exists.

### W3 — Transport robustness

- Stream resumption *(implemented behind `SPARK_STREAM_RESUME=1`, default
  off until measured on the dev set)*: preserves partial text on
  `StreamCutError` and sends up to 2 continuation nudges instead of
  restarting the turn from scratch.
- Gateway remedy table: record each 400 remedy as it fires per endpoint
  family (Claude, Gemini, GPT, GLM, DeepSeek) from dev-set logs; make the
  remedy order data-driven.
- Chaos tests in CI *(shipped in `tests/test_llm_chaos.py`)*: fake
  gateways that drop mid-stream, reset connections, return empty streams,
  reject parameters once (400 remedies including multimodal fallback),
  and burst 429s (recovery + exhaustion) with zero real sleep.

### W4 — Retrieval quality

- Sheet-aware chunking: index spreadsheets per sheet and drawings by
  sheet and title-block text, not as whole files.
- Tune BM25 parameters and reciprocal-rank-fusion weights on the dev
  set; measure "relevant file found in top-k" against the files the
  verified solution actually used.
- Keep the offline constraint: no embeddings, no network.

### W5 — Time-budget calibration

- Instrument stage timings (orient/plan/work/verify/fix) and nudge counts
  in the run log; aggregate per task across dev-set runs.
- Tune `SPARK_PLAN_SHARE` and `SPARK_CHECK_SHARE` from measured overrun
  and starvation data, not intuition. The success metric is the
  deliverables-on-disk-before-verify rate; target ≥95% of tasks.
- Keep the invariant: a step never starts unless it can finish.

### W6 — Operations

- Kit check: `kit artifacts` and `kit check --cancel-test` must run green
  on the commit of every submission.
- Release discipline: tag `vX.Y.Z` per CHANGELOG entry; keep the suite
  under ten seconds so it runs on every push.

## Post-competition milestones

| Milestone | Target | Scope | Acceptance |
|---|---|---|---|
| M1 | 2027-01-31 | W2 checklists and builders, W3 chaos tests, W1 gap tabulation | suite ≥230 tests; verifier catches ≥90% of injected defects; no new runtime dependencies |
| M2 | 2027-02-28 | W1 prompt-level coverage, W2 engineering-quality baseline, W5 calibration over the full 29-task dev set | engineering-quality baseline recorded for the 12 checks-graded tasks; 100% `done` before deadline across two full runs; deliverable presence ≥85% measured programmatically; false-gap rate <10% |
| M3 | 2027-03-31 | W4 retrieval tuning, W3 stream-resume decision | dev-set score trends upward across 3 runs; no regression against the W2 engineering-quality baseline |

## Risk register

| Risk | Likelihood | Impact | Mitigation | Trigger to act |
|---|---|---|---|---|
| Verifier false PASS (over-trust) | Medium | High | programmatic checks stay mandatory; injected-defect suite (W2) | defect catch rate <90% |
| False gaps burn fix rounds | Medium | Medium | input-context extraction (shipped in 0.2.0); gap dedup; per-round economics logging; labeled reference set (`tests/test_false_gap_rate.py`) | false-gap rate >10% (`spark.pipeline._false_gap_rate`) |
| Context exhaustion on long tasks | Medium | Medium | clipping and shortening (shipped); ledger render caps; usage telemetry | any task ends without `done` |
| Protocol drift from the competition repo | Low | High | vendored `taskbridge.py` pinned; diff on upstream release | upstream protocol release |
| Model variance across runs | High | Medium | repeat-run variance measurement (5 tasks × 3 runs) before drawing tuning conclusions | variance exceeds the score trend |
| Token budget overrun | Medium | High | cumulative per-task token budget split across stages (`SPARK_TOKEN_BUDGET`); output caps; usage reported per call | usage over allowance on any task |

## Process

- Trunk-based development: short-lived feature branches → PR → CI (tests,
  style guard, submission schema) → review → merge. Every commit keeps
  the suite green; mechanical changes are AST-verified.
- Every PR states what changed, how it was verified (tests, measurements),
  and which roadmap item it advances.
- This roadmap is reviewed after each milestone; changes to it are
  committed like code.
