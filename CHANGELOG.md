# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- The verifier's fresh context now pins the same harness-held facts the
  worker's context pins (expected deliverables, recorded constraints,
  recorded values), so a compaction of the verifier conversation cannot
  drop the contract it is re-checking.
- The worker prompt directs the model to consult a task's MCP tools for
  the sources they cover before parsing those files raw (`mcp_find` lists
  what is offered; the untrusted-data rule still governs the answers).
  Prompt-only change; effect on scores is unmeasured.
- Deliverable format gate: an Office deliverable must be a real OOXML
  package, not merely a valid zip. `.docx` requires `[Content_Types].xml`
  (with `word/document.xml`, which the docx scanner already required) and
  `.xlsx` requires `[Content_Types].xml` plus `xl/workbook.xml`, matching
  the structured builders' output, so a bare zip renamed `.xlsx` — which
  passed silently before — is now a fix-round gap.
- Format mismatch messages name what the bytes actually look like
  (`plain UTF-8 text`, `a PDF`, `binary data`), so the fix round says what
  is wrong instead of a generic warning. `SPARK_FORMAT_GATE=0` restores
  the earlier, structure-agnostic checks for before/after comparisons.

### Changed
- `artifacts/` now holds output produced by SPARK v0.3.21 with `grok-4.7`
  (15M-token cap per task), graded locally with `grok-4.7` as judge.

## [0.3.21] - 2027-01-02

Deliverable fixes. Candidate pin: `eval/ple-candidate-v0.3.21`. Tested
offline only; `artifacts/` still comes from the 0.3.13 run and must be
regenerated on this candidate before submission. Suite: `662 passed,
1 skipped, 5 subtests passed`.

### Added
- The worker and verifier prompts ask that key numbers shared across
  deliverables and the final message agree, allowing for rounding and unit
  conversion, and that the worker generate them from one source.

### Fixed
- Last-resort files are no longer written, or reported as undelivered, for
  files packed in a delivered zip or for bare file names the project holds
  in a subfolder.
- `write_spreadsheet` refuses a formula without its computed result, and a
  formula sent as plain text, instead of writing a cell that readers which
  do not recalculate see as empty or literal.
- Quoted number formats and sheet names, and control characters in text, no
  longer produce invalid XML. Workbooks link their style sheet, omit an
  empty column list, and accept rows wider than the header.
- Word tables size each column by its own content and fit the page, and
  line breaks inside a paragraph are kept.
- PDF reports spell out common engineering symbols such as the minus sign,
  wrap long titles and long words in linear time, and continue a table row
  taller than a page on the next page.
- The table-row schema of the document tools declares its cell items.
- The worker prompt and tool descriptions no longer conflict on how to build
  Office files, and keep provided templates on the python3 path.

## [0.3.20] - 2027-01-02

Deliverable builders. Candidate pin: `eval/ple-candidate-v0.3.20`. Tested
offline only; `artifacts/` still comes from the 0.3.13 run and must be
regenerated on this candidate before submission. Suite: `649 passed,
5 subtests passed`.

### Added
- `write_spreadsheet`, `write_document`, and `write_pdf` build a valid XLSX,
  DOCX, or PDF from structured data with the standard library alone, so a
  spreadsheet, memo, or report no longer depends on openpyxl or python-docx
  being in the task container or on the model writing Office XML by hand
  (`spark/builders.py`). Cells keep their types, formulas can carry the
  computed result for readers that do not recalculate, headers freeze, Word
  headings are real styles, and PDF tables repeat their header across pages.
  Every invalid description comes back to the model as a message naming the
  fix; the read-only stages cannot call the builders; a builder call counts
  as acting on the deliverables in a fix round.
- The worker prompt prefers the builders for xlsx, docx, and pdf deliverables
  and keeps the python3 recipes for what they lack.

### Fixed
- Nested Office archives inside a delivered zip share one uncompressed-size
  cap, so a zip bomb cannot stall the format checks.
- A number-with-unit check reads each numeric run once instead of re-scanning
  long digit strings, and model errors logged by the runner are redacted of
  secrets.
- Model presets and the comparison report no longer carry reference scores
  that had no recorded source.

## [0.3.19] - 2027-01-02

Last-resort deliverables and the fixes taken from an external review.
Candidate pin: `eval/ple-candidate-v0.3.19`. Tested offline only;
`artifacts/` still comes from the 0.3.13 run and must be regenerated on
this candidate before submission. Suite: `636 passed, 5 subtests passed`.

### Added
- A bounded structural check after the last fix round, recorded in the log.
- `read_document` annotates XLSX dates, times, and percentages.
- Solver cross-checks for `N_gamma`, `q_net`, Reynolds number, discharge
  coefficient, heat duty, and LMTD.
- Last-resort deliverables: when a run ends with an instruction-named
  deliverable path missing or empty, the harness writes a minimal valid file
  of the right format there (Markdown, text, JSON, CSV/TSV, DOCX, XLSX, PDF)
  that states the deliverable was not completed, lists the files the run did
  produce, and holds no results; the final message names those paths. A file
  with content is never replaced (`spark/scaffold.py`; `SPARK_NO_SCAFFOLD=1`
  disables it).
- The generated Office and PDF files are opened with real readers in the
  suite: openpyxl, python-docx, and pypdf are now development dependencies.

- An animated README banner: a pulse travels the five-stage pipeline and
  a belt scrolls through what the harness does and what the benchmark
  carries; `scripts/make_hero.py` regenerates it and a test keeps the two
  in step.

### Fixed
- `read_document` caps archive members and total XML size and marks
  truncated output.
- Deliverables named only in the plan are restored when a fix empties or
  breaks them; deleting one is still allowed.
- The PLE runner verifies each task folder's SHA-256.
- Pinned state says how many constraints were left out.
- ROADMAP baseline and targets refreshed; post-competition milestones are
  labeled as such.

### Changed
- The evaluation candidate is re-pinned to `eval/ple-candidate-v0.3.19`
  (runner, wrapper, manifest, runbook).


## [0.3.18] - 2027-01-01

Stage-by-stage review fixes and resilience work. Candidate pin:
`eval/ple-candidate-v0.3.18`. Tested offline only; `artifacts/` still comes
from the 0.3.13 run. Suite: `605 passed, 1 skipped, 5 subtests passed`.

### Added
- `read_document` extracts PDF and Office text, including comments, tracked
  changes, hidden sheets, formulas, and notes.
- Deliverables that a fix round deletes, empties, or breaks are restored.
- One fresh-conversation restart when the worker fails.
- Expected deliverables and recorded state survive compaction.
- Guidance on feasibility-first search, checking saved files, and registers.
- `medium-effort` and `one-fix` ablation variants.

### Fixed
- A trailing PASS no longer hides an earlier prose defect.
- Cancellation during planning returns the best available result.
- Retrieval indexes bracketed and unsampled files and handles trailing
  punctuation and compound names.
- Vision failures are not cached, and writes clear the cache.
- Compaction and bash calls stay within the stage budget.
- Temperature, heat, and per-kelvin units; more unit spellings.
- More heuristic findings are advisory; HTTP 413 counts as context overflow.
- Diagrams and docs now match the actual stage order and fix-round behavior.

## [0.3.17] - 2027-01-01

Fixes from a full audit. Candidate pin: `eval/ple-candidate-v0.3.17`.
Tested offline only; `artifacts/` still comes from the 0.3.13 run.
Suite: `581 passed, 1 skipped, 5 subtests passed`.

### Changed
- Constraint, solver-coverage, and value cross-check findings go to the
  verifier as hints. `SPARK_STRICT_GATES=1` restores blocking gates.
- Task instructions take precedence over generic guidance and solvers.
- The final message lists written files only; diagnostics go to the log.

### Fixed
- Compaction accounts for hidden reasoning, writes notes inside the live
  conversation, and no longer repeats every turn.
- MCP selection reserves readers per app; `mcp_find` returns schemas.
- Planner gets image inspection; planner and verifier get read-only MCP tools.
- Rejected model calls get bounded recovery; empty cut-off replies lower effort.
- Paged `read_file`, appending `write_file`, and folder-aware file listing.
- Formatted PASS verdicts, cache marks after images, ledger conflicts,
  plan-only paths, and selectable clearance modes.

### Added
- `scripts/ablation.py` for paired comparisons with bootstrap intervals.

## [0.3.15] - 2027-01-01

Final review of the 0.3.14 guards. Candidate pin:
`eval/ple-candidate-v0.3.15`. Tested offline only; `artifacts/` still comes
from the 0.3.13 run. Suite: `559 passed, 1 skipped, 5 subtests passed`.

### Fixed
- A short reply to an input or fix-round reminder, or a failure after it,
  no longer replaces the full summary. Reminders ask for the summary again.
- The read-only filter allows common inspection: `pip list`,
  `command -v`, read-only `git`, in-memory pandas calls, and similar.
- Guard parsing no longer slows quadratically on long unbroken text.
- Fewer false input reminders: more indirect reads are credited, output
  sections are excluded, and the reminder is limited to the main pass.
- The fix-round guard counts unknown programs as possible writes, clears
  a stale note after a later fix, and the footer no longer calls gaps
  open when the last fix round was not re-checked.
- Nonzero-exit inspections with output count, and MCP tasks whose work is
  only in apps are exempt from the uninspected-PASS guard.
- Runbook and model notes follow the Kaggle rule of one submission.

## [0.3.14] - 2027-01-01

Guards for weaknesses seen in the local runs. Candidate pin:
`eval/ple-candidate-v0.3.14`. Tested offline only; `artifacts/` still comes
from the 0.3.13 run.

### Fixed
- A verifier PASS given without opening any file is sent back once. If it
  is repeated, it is recorded as `uninspected_pass` and the evidence footer
  says verification was not confirmed.
- The planner and the optional pre-pass refuse `write_file`, `edit_file`
  and shell commands that appear to change files. This is a static filter.
- A worker that finishes without opening input files the instruction
  declares is sent back once with their names.
- A fix round that leaves every deliverable unchanged is sent back once.
  If nothing changes, the round is logged and noted in the footer.

## [0.3.13] - 2027-01-01

Fixes from a full code review. Candidate pin: `eval/ple-candidate-v0.3.13`.

### Added
- Cumulative per-task token budget (`SPARK_TOKEN_BUDGET`, default 90M)
  shared by all model calls and split across stages like time.
- `SPARK_DEV_TIME_LIMIT_SEC` for shorter local runs (off by default) and
  `SPARK_REASONING_EFFORT=off`.

### Fixed
- Streamed Claude thinking fragments are merged and keep their signature.
- Longer outage retries; a failed verifier no longer skips the
  programmatic checks; unexpected tool errors become tool results.
- Plain tool loops compact on overflow; failed summaries back off.
- Wrap-up and summary calls use medium effort; remarks made beside tool
  calls no longer replace a finished summary or count as review findings.
- Image rejection on any status, smaller output limits, and more context
  overflow messages are handled.
- An untouched starter file at the deliverable path no longer silences the
  delivery reminder. A worker that stops without writing a deliverable in
  an output folder is sent back, and a plan that is only a leaked tool
  call is discarded.
- Fewer false gaps from input files, machine-read data, stale solves, and
  incidental keywords; a repeated standard-calculation gap is sent once.
- Touching boxes are not clashes; duct friction uses the equivalent-duct
  velocity; discipline detection weighs the stated role.

## [0.3.9] - 2027-01-01

### Fixed
- **Crop and downscale raster drawings.** `inspect_visual` silently ignored
  `crop` on PNG/JPEG images. It now crops and downscales them (2000 px
  cap) with the container's Pillow or a built-in PNG decoder, attaches up
  to 4 images per turn, and bounds how many stay in context.
- **False deliverable gaps on real task layouts.** Instruction paths now
  resolve against the declared project root, prefer the output section,
  skip optional files and shell commands, and count files packed inside a
  delivered zip. The candidate pin moves to `eval/ple-candidate-v0.3.11`.
- **Solver input guards revived from the closed PR #4** (they were reviewed
  and verified there but went down with it): `steel_tension_lrfd` rejects
  `An > Ag` and `U > 1`; `npv_euac`, `terzaghi_bearing`, `aabb_clash_check`
  and `sim_error_metrics` reject non-finite inputs with clear messages;
  `sim_error_metrics` returns `rel_rmse: None` with verdict
  `no_relative_scale` instead of emitting `NaN` (which produced invalid
  JSON in tool output). 25 regression tests (`test_solver_input_guards.py`);
  parity re-verified on the untouched solvers; suite now 373 passed.

## [Unreleased]

### Fixed
- **Buildx in the evaluation tools image.** `eval/run.py` builds task
  images with `DOCKER_BUILDKIT=1`; without the buildx plugin every such
  task failed to build and stayed unmeasured. The runner now checks for
  buildx up front and CI builds an image from inside the tools image.

### Changed
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.
- **Submission runbook aligned with the live Kaggle rules.** Direct
  ple-bench.com submission is closed, so `OPERATIONS.md` now ends at the
  Kaggle Writeup, the repository URL, and the 40-character commit SHA.
  The offline suite expectation is
  `559 passed, 1 skipped, 5 subtests passed` after the runbook and
  checklist checks.
  `ROADMAP.md` records the 2027-01-05 competition gate ahead of the later
  M2/M3 dates.

### Added
- **Writeup kit.** `docs/writeup/` holds the architecture figure and design
  section; `scripts/writeup_report.py` builds the score-versus-cost and
  failure figures and a draft from real `results.json` files.
- **Root `harness.py` for the Kaggle file checklist.** The Writeup page
  asks the commit to include `serve.py` and `harness.py`. `harness.solve`
  is the existing pipeline solver, and `serve.py` now hands each task
  session to that name.
- **PR #22 (stuck-loop detector, W3 stream resume, lean MCP override):**
  repeated-identical-failure loop detector in `spark/runner.py`
  (`SPARK_LOOP_LIMIT`, default `3`) that injects a concise pivot nudge
  without disrupting `wrap_up` or tool messages; opt-in W3 stream
  resumption in `spark/llm.py` (`SPARK_STREAM_RESUME=1`, default off)
  that preserves partial streamed text on `StreamCutError` and continues
  up to `MAX_STREAM_RESUMES = 2` times; and env-configurable
  `SPARK_MCP_DIRECT_LIMIT` in `spark/mcp.py` (default `30`).
- **PR #21 (v2 architecture & W4 retrieval):** opt-in parallel specialist
  pre-pass (`SPARK_PARALLEL_PREPASS=1`, read-only Researcher + Auditor via
  `asyncio.gather`), sheet-aware XLSX chunk indexing
  (`ProjectIndex.add_sheet_docs` / `split_sheet_sections`, up to 25 sheets;
  PDF scan widened to 40 pages), unified `resolve_compact_threshold()` across
  `context.py` and `runner.py`, and explicit untrusted-data framing for all
  MCP tool outputs in `prompts.WORKER`.
- **PR #20 (deep audit P0/P1 fixes):** exact `deg`->`rad` conversion
  (`math.pi/180`), unit aliases (`kNm`, `N-m`, `GW`, `kips`, `m2`, `m3`),
  Arabic/English input-vs-deliverable path masking (`verify.extract_paths`),
  tighter `standard_calc_gaps` false-positive guards, boolean/non-finite JSON
  type checks, Arabic diacritic citation matching, `citation_gaps` `head -5000`,
  `ctx.compact()` 180 s timeout & Arabic-aware token estimate, Arabic MCP
  tokenization, locked `memory.record()`, and `edit_file` workdir containment.
- **Phase-2/3 generalization** from the same 2027-01-01 review:
  - *Coding and research discipline packs* (`spark/disciplines.py`): weighted
    signals (English + Arabic) and 60–120-word guidance packs, so a
    parser-with-tests task or a document-review task gets discipline-tuned
    guidance instead of none.
  - *Citation-existence gate* (`spark/gates.citation_gaps`): a research
    deliverable that cites a file absent from the container earns a gap —
    a fabricated reference fails the underlying claim.
  - *Cross-task memory* (`spark/memory.py`, `SPARK_MEMORY_FILE`): a JSONL
    ledger of finished runs; failed runs become compact lessons prepended
    to the next worker's prompt (containers are ephemeral; the harness
    host is not). Off by default; a broken ledger degrades to silence.
  - *Verifier effort seam* (`SPARK_VERIFY_EFFORT`): run the verifier at a
    different reasoning effort than the worker, breaking the
    shared-blind-spot mode where the same model at the same effort
    re-verified its own wrong value.
  - *Shared 429 backoff* (`spark/backoff.py`, `SPARK_SHARED_BACKOFF_FILE`):
    concurrent tasks on one host record and adopt each other's rate-limit
    waits (advisory flock; capped; deadline cap still wins).
  - *Local bench* (`scripts/local_bench.py`): the review methodology as a
    repeatable offline regression harness — three tasks, hand-verified
    ground truth, any OpenAI-compatible endpoint; `--score-only` re-scores
    earlier runs without a model.
- **Phase-1 verification gates** (`spark/gates.py`, wired into
  `verify.verify_deliverables(state=...)` and `pipeline`), five
  evidence-backed programmatic checks from the 2027-01-01 head-to-head
  benchmark review, each closing a defect observed in a real run and
  tested against its clean control (`tests/test_phase1_gates.py`):
  - *standard-calc*: a task asking for a catalog-covered calculation
    (and its output) must show a verified `solve_engineering` run — a
    raw-python run once slipped a meter-per-millimeter unit error past a
    same-model verifier;
  - *verified-value*: deliverable numbers next to a solved quantity are
    compared unit- and dimension-aware against the verified outputs
    (neighbor quantities such as the limit or the span are excluded);
  - *red-tests*: a task demanding tests must leave a green
    `python3 -m unittest` run behind (pipefail keeps the real exit code);
  - *json-types*: unit-suffixed JSON keys must carry numbers and
    `*_ok` keys booleans, never numeric strings;
  - *final-message hygiene*: a leaked tool-call JSON blob or an
    all-code-fence body no longer reaches the grader as the closing
    summary (the evidence footer takes over).
  All five switch off together with `SPARK_PHASE1_GATES=0`. The worker
  prompt states the standard-calculation gate as a hard rule (call the
  solver, or say in one line why the case fits no catalog solver). Suite
  now 405 passed.

### Fixed
- **Deliverable path extraction no longer truncates longer extensions**
  (`spark/verify.py`): `_PATH_RE` now lists `xlsm/xlsb/docm/pptm/jsonl`
  explicitly and right-bounds the extension with `(?!\w)`, so `book.xlsm`
  is no longer extracted as `book.xls` (which produced false
  `missing:` gaps and burned fix rounds).
- **Arabic discipline ranking uses the same normalization as detection**
  (`spark/disciplines.py`): `ranked()` now runs `_normalize_text` (diacritics,
  tatweel, alef folding) instead of bare `strip_diacritics().lower()`, so
  hamza-spelled tasks no longer lose their discipline guidance.
- **Tier-2 compaction preserves the original task instruction**
  (`spark/runner.py`): the summary now replaces `messages[2:cutoff]` and
  `messages[:2]` (system prompt + first user instruction) always survive
  verbatim, matching `spark/context.py`'s compaction contract.
- **`npv_euac` is numerically stable on valid-but-extreme inputs**
  (`spark/engineering.py`): `pvf` and `crf` are computed through
  `expm1(n*log1p(r))` / `exp(n*log1p(r))`, so a tiny rate keeps
  `pvf -> n` and `crf -> 1/n` (an interim fix had collapsed `pvf` to
  0.0 by dividing `(1 - 1/disc)` by `r`), and a discount factor beyond
  the float range raises a clean `EngineeringError`.
- **Arithmetic errors can no longer abort a work step**
  (`spark/tools.py`): `run_tool`'s `solve_engineering` filter now also
  catches `ArithmeticError`, so `ZeroDivisionError`/`OverflowError` slip
  through as a corrective error string for the model instead of killing
  the stage.
- **`sim_error_metrics` invariant guard uses a relative tolerance**
  (`spark/engineering.py`): the `rmse >= |bias|` and `max_abs >= rmse`
  checks scale with the data's magnitude, so float noise on 1e9-scale
  fields no longer trips "metric invariants violated" on valid metrics.
- **License and release metadata synced**: `THIRD_PARTY_NOTICES.md` now
  states Apache-2.0 (it still carried the pre-0.3.0 "proprietary"
  preamble), the package version is stamped `0.3.9` in `pyproject.toml`
  and `spark/__init__.py`, and the offline suite count is synced to the CI-accurate
  382 passed / 2 skipped (5 subtests; the PDF-renderer happy path passes
  where poppler exists, giving 383/1 locally) across OPERATIONS, ROADMAP,
  and MODEL_COMPARISON_REPORT. Regression tests:
  `tests/test_review_regressions.py`.

### Added
- Defined the fix-round false-gap rate in `spark/pipeline.py`
  (`FALSE_GAP_RATE_LIMIT = 0.10`, `_false_gap_rate`) and added a labeled
  offline reference set in `tests/test_false_gap_rate.py` covering the 18
  injected-defect cases plus 3 clean controls (formats, input-context
  mention, long narrative memo). Extended `tests/test_defect_injection.py`
  to assert every `fix_round:`/`fix_economics:` field. ROADMAP now records
  the formula and the offline measurement; the live dev-set false-gap rate
  still requires the Docker run. Exact verified offline suite count synced
  to `347 passed, 2 skipped, 5 subtests passed` across `ROADMAP.md`,
  `OPERATIONS.md`, and `docs/MODEL_COMPARISON_REPORT.md`.

### Changed
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.
- Refreshed `docs/TOOL_GAP_ANALYSIS.md` against the v0.3.8 catalog (25
  solvers + 2 auxiliary tools): every one of the 29 manifest tasks now
  maps to current tool names and a direct/partial/none coverage status
  (23/29 covered; 23/25 calculation-oriented). Added
  `tests/test_tool_gap_analysis.py` to guard catalog, manifest, and
  summary-count consistency.

## [0.3.8] — 2026-12-31

### Added
- Enriched `_evidence_footer` in `spark/pipeline.py` (read by rubric graders
  on `final_message`) to surface unresolved `FactLedger` source conflicts
  (capped at 5) and a concise `Verification:` status line from `fix_rounds`.

### Changed
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.
- Fixed `CHANGELOG.md` monotonic version ordering (re-slotted PR #8 under
  `0.3.5.1` between `0.3.5` and `0.3.6`, matching repository SemVer `0.3.x`).
- Updated `README.md` AgentX section to accurately state **five** techniques,
  distinguish live-wired modules (`language`, `resilience`, `trace`) from
  standalone opt-in primitives (`determinism`, `secure_channel`), and match
  the final-solve `finally:` trace behavior.
- Synced version (`0.3.8`), catalog count (25 solvers), and offline pytest
  count (`337`) across `ROADMAP.md`, `OPERATIONS.md`,
  `docs/MODEL_COMPARISON_REPORT.md`, and `docs/TOOL_GAP_ANALYSIS.md`.

## [0.3.7] — 2026-12-31

### Fixed
- Relaxed unit-normalized numeric tolerance in `spark/ledger.py` (`_items_differ`)
  from `rel_tol=1e-9` to `rel_tol=1e-4` (`abs_tol=1e-9`) so routine engineering
  rounding (e.g. `10 m` vs `32.8084 ft`) does not trigger false conflict alerts,
  while genuine discrepancies (e.g. `10 m` vs `10.01 m`) are still caught.
- Annotated the cleanup `except Exception: pass` handler in `spark/verify.py:490`
  with `# nosec B110` for consistency with the other cleanup/forensic handlers.

### Added
- Added Arabic alef/tatweel normalization, Unicode-safe short-term word
  boundaries, and high-precision Arabic engineering keywords across all four
  disciplines in `spark/disciplines.py`.
- Wired `spark.agentx.resilience.CircuitBreaker` into per-session MCP dispatch
  in `spark/mcp.py` (`call_by_name`) to fail fast after 3 consecutive
  operational faults and probe recovery after 2 cooldown ticks.
- Documented optional `SPARK_TRACE_PATH` and `SPARK_AGENTX_CHANNEL_KEY` in
  `scripts/local.env.example` and listed `agentx` in `spark/__init__.py`.

## [0.3.6] — 2026-12-31

### Fixed
- **`spark/pipeline.py` (trace safety & accuracy):** moved opt-in
  `agentx_trace.record()` into the `finally:` block wrapped in
  `try/except` (never crashes `solve()` on an unwritable
  `SPARK_TRACE_PATH`), and emitted one final record per solve with real
  `stages`, `verify_pass`, `fix_rounds`, and `delivered_files` instead of
  a hardcoded `orient`-only `verify_pass=False, fix_rounds=-1` stub.
- **`spark/agentx/language.py`:** ignored ALL-CAPS tokens (e.g., `LES`,
  `EST`) when scoring French/Spanish function words so English CFD/FDS
  tasks are no longer misclassified as French.
- **`spark/disciplines.py`:** wired `strip_diacritics()` into `detect()`
  and `ranked()` for robust Arabic keyword matching.
- **`spark/agentx/determinism.py` (`diff_paths`):** fixed recursive
  `limit` accounting (`limit - len(out)`) and removed a dead early check.
- **`spark/agentx/secure_channel.py` (`SecureInbox.receive`):** avoided
  double-serializing large payloads during size + HMAC verification.
- **`spark/agentx/trace.py`:** wrote encoded JSONL lines in a single
  binary append call.

### Changed
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.
- Added `agentx` to `spark/__init__.py` module docstring and synced
  version/metadata docs to `v0.3.6`.

## [0.3.5.1] — 2026-12-31 (PR #8; originally headed `0.4.0`)

### Added
- **AgentX technique transfer** (`spark/agentx/`, MIT attribution in
  `THIRD_PARTY_NOTICES.md`): determinism gate, tick-based circuit breaker,
  HMAC-SHA256 secure channel with anti-replay sequencing, five-language goal
  detection with Arabic diacritic stripping, and opt-in JSONL run trace
  (`SPARK_TRACE_PATH`, schema `spark-agentx-trace/1`). Subsequent trace safety
  and acronym fixes landed in `0.3.6`, and MCP circuit-breaker wiring landed
  in `0.3.7`.

## [0.3.5] — 2026-12-31

### Fixed
- **`spark/mcp.py` (`_mangle`):** bounded sanitized server prefix length
  to 32 characters so mangled tool names always respect OpenAI's
  64-character hard limit even for very long MCP server names.
- **`spark/disciplines.py`:** aligned civil Manning guidance with its SI
  header (`1/n`, noting `1.49/n` for US customary) and included the
  reactance term `X·sinφ` in electrical voltage-drop guidance.

### Changed
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.
- **`spark/prompts.py`:** surfaced `check_aabb_clash` in `WORKER` for
  3D MEP/BIM routing and clearance checks.
- Synced `scripts/ple_29_tasks_manifest.json`, `ROADMAP.md`,
  `docs/MODEL_COMPARISON_REPORT.md`, and `docs/TOOL_GAP_ANALYSIS.md` to
  `v0.3.5`.

## [0.3.4] — 2026-12-31

### Fixed
- **`spark/verify.py` (`_missing_anywhere`):** joined multiple `-name`
  predicates with `-o` instead of implicit POSIX `AND`, preventing false
  "missing deliverable" reports on tasks naming two or more extra files.
- **`spark/discovery.py`:** removed the duplicate trailing `EXTRACT_EXT`
  assignment that silently dropped `.doc` and `.eml`.
- **`spark/llm.py`:** preserved `tool_choice="none"` for Claude models
  during step wrap-up while still omitting forced `tool_choice` values
  (`"required"` / named objects).
- **`spark/engverify.py` (`v_duct`):** independently recomputed
  Huebscher's equivalent diameter `D_eq` and verified it against the
  solver output instead of trusting `o["D_eq"]`.
- **`scripts/run_ple_29_tasks.sh`:** added `git pull --ff-only` when
  reusing an existing harness clone, and scoped `--commit` to `artifacts/`
  so temporary `--model-preset` edits to `submission.yaml` are never
  committed accidentally.

### Changed
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.
- Annotated the three inner `.zip` forensic `except Exception` blocks in
  `spark/verify.py` with `# nosec B110` and explicit rationale.
- Synced `ROADMAP.md` baseline and `docs/MODEL_COMPARISON_REPORT.md`
  version references to `v0.3.4`.

## [0.3.3] — 2026-12-31

### Fixed
- **Critical ASCE 7 §12.10.1.1 upper-bound bug in `diaphragm_force`:**
  corrected the maximum seismic diaphragm force envelope from
  `0.8 * SDS * Ie` to `0.4 * SDS * Ie` (Eq. 12.10-3) in
  `spark/engineering.py`, the independent verifier `spark/engverify.py`,
  and golden tests in `tests/test_engineering.py`.
- **`terzaghi_bearing` `phi = 0` discontinuity:** updated the zero-friction
  limit from `5.7` to the continuous Prandtl/Reissner limit `pi + 2`
  (`~5.1416`) and explicitly documented that the solver uses
  Prandtl/Reissner `Nc`/`Nq` and Vesic `N_gamma` (with a matching verifier
  check in `spark/engverify.py`).
- **Context compaction env-var mismatch & cancellation safety:** unified
  `spark/runner.py` and `spark/context.py` to honor
  `SPARK_COMPACT_AT_TOKENS` (falling back to `SPARK_COMPACT_TOKENS`),
  re-raised `taskbridge.Cancelled` inside `Context.compact()`, and
  replaced the one-shot `compacted` flag in `run_role()` so long tasks can
  compact again after substantial context growth.
- **`npv_euac` zero discount rate:** added exact `r == 0.0` handling
  (`PVF = n`, `CRF = 1/n`).

### Changed
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.
- `spark/tools.py`: updated `solve_engineering` description to advertise
  all 25 solvers instead of the original 16.
- `spark/engineering.py`: added non-fatal unit-sanity warnings in
  `fds_mesh_ratio` when `T_inf < 150` (likely Celsius) or `cp < 100`
  (likely `kJ/(kg*K)`).
- `spark/ledger.py`: made `FactLedger.conflicts()` unit-aware via
  `spark.units` when both facts carry convertible units (`1000 W` ==
  `1 kW`; `10 m` != `10 ft`), while preserving raw comparison fallback.
- `spark/vision.py`: enabled native `pdftoppm -x -y -W -H` region
  cropping on unrotated PDFs (avoiding full-page 300 DPI PIL raster
  overhead) with PIL fallback for rotated pages.
- `scripts/ple_29_tasks_manifest.json`: synced dataset revision, version
  (`0.4.8`), file counts, byte sizes, and SHA-256 hashes from the live
  Hugging Face `release.json` metadata.
- `SECURITY.md`, `docs/TOOL_GAP_ANALYSIS.md`, and `CHANGELOG.md`:
  aligned supported version (`0.3.x`), refreshed the catalog count
  (25 solvers), and removed a duplicate `### Changed` heading under
  `0.3.2`.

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
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.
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
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.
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
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.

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
- **Evaluation candidate re-pinned and final gate aligned.** The runner,
  wrapper, and manifest now pin `eval/ple-candidate-v0.3.10`, which
  includes `harness.py`. A runtime digest in the manifest makes CI and the
  runner fail if the pin goes stale. The runner's final gate passes
  `--env-file` and `--cancel-test`, requires a ready verdict and a passed
  cancel stage, and prints the checked SHA. `--commit` receives the host
  Git identity. `OPERATIONS.md` now commits before the final check.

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
