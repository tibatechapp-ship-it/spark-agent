# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
