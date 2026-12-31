# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
