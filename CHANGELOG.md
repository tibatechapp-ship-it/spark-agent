# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.2] — 2026-12-31

### Added
- Five new verified engineering solvers (25 total + `aabb_clash_check`),
  each with independent mathematical checks in `spark/engverify.py` and
  golden values + sabotage cases in `tests/test_engineering.py`:
  `terzaghi_bearing` and `consolidation_settlement` (civil),
  `diaphragm_force` with the ASCE 7 §12.10.1.1 envelope (structural),
  `cable_ampacity` NEC-style sizing and `short_circuit_current` with
  first-cycle DC-offset peak (electrical).
- `sim_error_metrics` tool (CFD/FDS grid studies): RMSE, bias, MAE, max
  error, relative RMSE, and a convergence verdict, with guaranteed
  invariants (`RMSE >= |bias|`, `max_abs >= RMSE`) checked before
  returning; exposed to the worker and the verifier.
- Rubric-facing content gates in `spark/verify.py`
  (`content_gap_problems`): a long text deliverable with no numbers
  anywhere, or numbers with no unit token when the task asks for
  calculations/sizing/design, becomes a verifier gap instead of an
  invisible rubric loss (`tests/test_verify_gates.py`).
- PDF region/crop zoom (`crop=[x0,y0,x1,y1]`, `MAX_DPI=300`) in
  `spark/vision.py` and the `inspect_visual` tool schema for reading dense
  engineering title blocks, schedules, and dimension callouts.
- Automatic headless LibreOffice XLSX formula recalculation check
  (`recalc_xlsx_errors`) inside `spark/verify.py` (cleanly skipped when
  LibreOffice is absent; propagates `taskbridge.Cancelled`).
- Regression suite `tests/test_refinements.py` covering golden values,
  sabotage detection, invalid inputs, PDF crop zoom, and XLSX recalc.

### Changed
- Worker prompt: first-page executive summary required (decision, numeric
  table, risks, exclusions); solver catalog list updated; `check_units`
  noted to cover SI and imperial.
- Verifier prompt: explicit rubric checklist — executive summary on the
  first page, units with every number, convergence metrics cited with
  simulation results, no draft markers or empty sections, requirements
  answered in the order asked.
- `spark/agent.py` split into four focused modules with no behavior
  change: `budget` (time budget), `tools` (tool schemas and dispatch),
  `runner` (the model tool-calling loop, logging, compaction), and
  `pipeline` (stage orchestration). `spark.agent` remains the
  compatibility facade — every name it exported before the split is
  still importable from it unchanged.
- Every silent `try/except/pass` block is now either restructured
  (the container probe, the ledger dump) or explicitly annotated as a
  justified best-effort swallow, so no failure degrades invisibly.

### Changed
- `spark/agent.py` split into four focused modules with no behavior
  change: `budget` (time budget), `tools` (tool schemas and dispatch),
  `runner` (the model tool-calling loop, logging, compaction), and
  `pipeline` (stage orchestration). `spark.agent` remains the
  compatibility facade — every name it exported before the split is
  still importable from it unchanged.
- Every silent `try/except/pass` block is now either restructured
  (the container probe, the ledger dump) or explicitly annotated as a
  justified best-effort swallow, so no failure degrades invisibly.

### Fixed
- Updated stale expected test count in `OPERATIONS.md`.

### Security
- Hardened the OOXML forensics parser: spreadsheet and document parts
  that declare a DOCTYPE or ENTITY are refused before parsing
  (`_xml_root` in `spark/verify.py`), closing an entity-expansion
  ("billion laughs") stall inside the verifier's time budget. Covered
  by `tests/test_verify_xml.py`.
- Dependency and static security scanning is now a dedicated `security`
  CI job (`pip-audit` + `bandit` at Medium+ severity), and both join the
  pinned dev dependencies.
- `pytest` bumped 9.0.2 → 9.0.3 (PYSEC-2026-1845); the serve-smoke log
  default no longer hardcodes `/tmp` (uses the system temp directory).

## [0.3.1] — 2026-12-31

### Added
- Validated `openpyxl` (XLSX) and `python-docx` (DOCX) deliverable builder
  recipes in `spark/prompts.py` (including formula-error verification via
  LibreOffice recalculation when available).
- Fix-round deduplication and economics telemetry in `spark/agent.py`
  (`fix_round:` per-round records and `fix_economics:` summary in the run
  log, with zero change to the `final_message` contract).
- Injected-defect verification suite (`tests/test_defect_injection.py`):
  18 known-defect cases + clean negative controls across ZIP/XLSX/DOCX/PDF/
  JSON/CSV/IFC/MD/TXT and hard-constraint `G=0` checks.
- Transport chaos test suite (`tests/test_llm_chaos.py`): mid-stream drops,
  connection resets, empty streams, one-time 400 remedies (including
  multimodal stripping), 429 burst recovery/exhaustion, compound failures,
  and secret redaction.
- Manifest-level 29-task tool-gap analysis (`docs/TOOL_GAP_ANALYSIS.md`)
  mapping the official dev set to SPARK's 16 solvers + `aabb_clash_check`
  and prioritizing 8 M2 solver candidates.

### Fixed
- Context compaction (`spark/agent.py`) now re-raises `taskbridge.Cancelled`
  and logs unexpected compaction errors with `_exc_note` instead of
  swallowing them silently.
- Standalone `.xlsx`, `.docx`, and `.pptx` deliverables were previously
  bypassed inside `spark/verify.py` because `testzip()`,
  `scan_xlsx_errors()`, and `scan_docx_placeholders()` sat inside an
  `if ext == ".zip":` block (caught by `tests/test_defect_injection.py`).
  All ZIP-based deliverables now undergo empty-archive, entry-count,
  zip-bomb, CRC, and format-specific forensic checks.

## [0.3.0] — 2026-12-31

### Added

- Multimodal visual inspection (`spark/vision.py` + `inspect_visual`
  tool): renders PDF drawing pages in the task container (pdftoppm /
  pypdfium2 / gs, whichever is installed) and attaches high-detail
  image blocks for vision-capable models, with an automatic text-only
  fallback when an endpoint rejects multimodal input. Image bytes
  travel over the protocol's 10 MB `read_file` path — never over exec
  stdout, which the evaluator clips at ~100 KB (this bug was caught in
  review and fixed before merge, with a 150 KB regression test).
- Instruction-driven deliverable verification: paths, parts, and
  constraints extracted from the task instruction itself; deliverables
  named there but written nowhere in the project are reported.
- Deliverable forensics: XLSX formula-error scanning (#REF!, #DIV/0!),
  DOCX placeholder detection, IFC sanity checks, zip-bomb guards, and
  a hard-constraint gate (G=0/G=1) with a constraint ledger.
- Six more verified engineering tools (16 + AABB clash checker):
  LMTD heat exchanger, rectangular duct friction (Huebscher), AISC
  steel tension LRFD, cantilever UDL, point-load beam, hydrostatic
  wall, orifice flow, three-phase feeder losses.
- Proactive context compaction, deliverable heartbeat nudges, MCP
  catalog search (mcp_find/mcp_call), secret redaction in transport
  logs, and a turnkey 29-task dev-set runner
  (`scripts/run_ple_29_tasks.sh`) with regrade and checks-only modes.

### Changed

- Transport per-read timeout restored to 1800 s: a max-effort turn can
  think silently for a quarter hour before its first byte, and 900 s
  cut exactly that boundary, forcing from-scratch retries against the
  task budget.
- LICENSE is now Apache 2.0: the competition's official submission
  requirements mandate an Apache-2.0 or MIT license on the pinned
  commit, superseding the earlier proprietary text.
- `extract_paths` drops input-context-only mentions ("read from X",
  "given X", "e.g. X"), so files the project provides cannot burn the
  bounded fix rounds as false gaps.

## [0.2.0] — 2026-12-31

### Added

- Five verified engineering tools (13 total): cantilever UDL and
  point-load beam (structural), hydrostatic wall (civil), orifice flow
  (mechanical), and three-phase feeder losses (electrical) — each
  verified by an independent method (numeric integration, virtual work,
  symmetry invariance, energy identities, scaling properties) with
  hand-checked golden values and sabotage tests.
- `SPARK_DEBUG=1`: full tracebacks in the run log at every degradation
  point, so a swallowed exception is never invisible in development.
- `ROADMAP.md`: the measured development plan (objectives, workstreams,
  milestones with acceptance criteria, risk register).
- Style guard test enforcing PEP 8 four-space indentation on all
  first-party Python.

### Changed

- All first-party Python normalized to PEP 8 four-space indentation,
  verified AST-identical before writing (4114 lines across 31 files);
  `.editorconfig` updated to match.
- `extract_paths` no longer promises paths mentioned only in input
  context ("read from X", "given X", "e.g. X"), so files the project
  provides cannot burn the bounded fix rounds as false "missing:" gaps.
- License reworded to state coherently what a public GitHub repository
  allows (viewing and forking per GitHub's Terms of Service) while
  keeping every other right reserved.

## [0.1.0] — 2026-12-31

### Added

- Plan-work-verify task pipeline with per-stage time budgets, wrap-up
  before the task deadline, and bounded verifier → worker fix rounds.
- Model transport with retry/backoff, context-overflow recovery, reasoning
  effort levels, and token usage reporting.
- Evidence ledger: source-bound engineering values with quantity-aware
  conflict detection and a bounded in-memory footprint.
- BM25 relevance ranking with reciprocal-rank fusion over indexed project
  file text.
- Discipline detection with guidance packs for civil, structural,
  electrical, and mechanical tasks.
- Programmatic deliverable verification: presence, size, and format checks.
- MCP integration surface for tasks that expose local tool servers.
- Vendored competition protocol implementation (`taskbridge.py`).
- Unit and integration test suite; GitHub Actions CI.
