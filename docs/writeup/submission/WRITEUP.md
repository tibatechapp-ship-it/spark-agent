# SPARK Agent: a staged, self-checking harness for physical engineering

Repository: https://github.com/tibatechapp-ship-it/spark-agent
Code commit that produced the artifacts: `ae6efdaeb08f43792f023edd51eacb047610b71f` (SPARK v0.3.21). The submission SHA is the 40-character SHA of the commit that contains these artifacts.

SPARK surveys task documents, plans, computes with code, independently checks results, and repairs detected gaps. Its artifacts were produced with `grok-4.7`; **performance with the declared model, `google-cloud/claude-opus-5-5`, has not been measured.** Two earlier runs on one dev task used a small local model and both scored 0. In both, a same-model verifier approved bad work without inspection, while deterministic checks caught defects.

## How the artifacts were made

- **Model.** The artifacts in `artifacts/` were produced with `grok-4.7` (`openai-compatible/grok-4.7`) through a personal API key, at reasoning effort high. `submission.yaml` keeps the official `google-cloud/claude-opus-5-5`.
- **Judge.** Tasks were graded locally with the official kit (commit `40357c9`). `rubric` and `checks-judge` tasks used `grok-4.7` as judge, so those local scores only approximate the official judge.
- **Dev-only settings.** A 15M-token cap per task (`SPARK_TOKEN_BUDGET=15000000`), one trial and one attempt per task, on a 4-CPU, 16 GB cloud VM. Other settings match `submission.yaml`, which keeps the default 90M cap.
- **Provenance.** `artifacts/` is the unmodified export of `eval/run.py` from harness commit `ae6efda` (v0.3.21). `artifacts/manifest.json` records a local commit that changed only `submission.yaml` and removed the earlier Granite artifact. This commit also contains later harness changes made on `main` after v0.3.21 (including a DTD guard fix, three solvers, a cross-file consistency gate, and the input digest), which were not part of these runs.
- **Coverage.** 5 of 29 dev tasks measured. Local mean 0.409 over measured tasks and 0.071 over all 29. Billed cost $37 including judging, 5.5 hours in total. `data-center-site-model` 1.00, `engineers-estimate-check` 0.35, `wind-diaphragm-shear` 0.20, `mv-conveyance-study` 0.24, `cooling-water-flush-plan` 0.26.
- **Earlier runs.** Runs 1 and 2 below used IBM Granite 4.0 H Tiny (Q4_K_M) on CPU through llama.cpp, with a 30-minute clock and one fix round. Their artifact has been replaced.

## System design

[Figure 1: architecture.png]

One WebSocket session per task runs five stages: **Orient** inventories files and discovers MCP servers; **Plan** lists deliverables and ranks relevant files with BM25 and rank fusion; **Work** computes with code, records sourced values and units, and uses deterministic solvers and geometry/simulation checks; **Verify and fix** reopens deliverables, runs structural checks, and allows up to two repairs; **Deliver** preserves files already written when a stage fails. Planning wraps at 15% of the budget; work wraps with 25% remaining.

## Insight and failure analysis (earlier Granite runs)

[Figure 2: failure_breakdown.png]

| Run | Harness commit | Planning share | Score | Tokens | Minutes | Outcome |
|---|---|---:|---:|---:|---:|---|
| 1 | `b4447d6` | 0 | 0.000 | 27,704 | 4.7 | No deliverable written |
| 2 | `6cf3af8` | 0.10 | 0.000 | 48,573 | 13.3 | Invalid IFC, parse gate failed |

**Run 1.** The worker's only tool calls were two requests to a beam solver, with no prior reading of the inputs, on a site-layout task. It then stopped without writing a file. The verifier answered PASS without opening anything. Only the programmatic check objected, and the fix round changed nothing. A leaked tool call had also been accepted as the plan. I added a guard that sends the worker back, at most twice, when a deliverable in an output folder is missing or is still the untouched starter file, and I discard plans that are only leaked tool calls.

**Run 2.** The first tool call wrote a file, so the missing-deliverable guard did not fire. Since code and planning share both differed and each condition ran once, these runs are not a controlled ablation; no guard effect can be inferred.

**What the runs suggest.** The verifier approved bad work without inspection; deterministic checks caught it, but the worker did not repair it. Programmatic checks should remain mandatory. The Granite runs alone could not show whether a frontier model would repair these gaps.

**Defects found in code review.** Before these runs, a review of the harness found and fixed defects that the existing tests missed:

- Streamed Claude thinking fragments lost their signature, which could break the turn after the first tool call. This was reproduced with a mock stream and has not been confirmed against a live Claude endpoint.
- There was no cumulative token limit, although Stage 2 caps a task at 100M tokens.
- After shortening tool output, context overflow could not summarize an ordinary tool loop, and one unexpected tool exception ended the work stage.
- An untouched starter file silenced the reminder to write deliverables.
- Verification raised false gaps. It treated input files named in the plan as deliverables and asked for units inside machine-read CSV and JSON values.

## Engineering reasoning

**Intended workflow.** The prompts ask for the habits of a practicing engineer: read the governing documents first, use the latest revision, compute in code, carry units, record the source of each number, keep one register row per requirement, and state assumptions. Solvers check unit dimensions, and a result is labeled verified only after a second computation agrees.

**What happened in run 2.** The planner read the IFC contract and toy example, then called an unavailable oracle client. No stage opened `agent_view.json`, which contains the site geometry and binding requirements. The worker reused toy-example names, wrote invalid STEP text, and claimed all 17 requirements were met. The verifier said PASS without inspection; programmatic checks found four gaps (missing header, DATA section, footer, and recognized entities). The fix round changed only the reply, not the file, leaving four gaps. The harness therefore detected an invalid deliverable but missed that the governing input was never read.

**Guards added after the Granite runs.** I made these four changes after run 2, and a final code review corrected them. They were active in the `grok-4.7` runs, but no ablation isolates their effect.

- A verifier PASS given without opening any file is sent back once. A repeated one is recorded as unconfirmed.
- The planner's shell refuses commands that appear to write files. This is a static filter and can be bypassed.
- A worker that finishes without opening input files named in the instruction is sent back once. Tasks with MCP tools are exempt, and indirect reads are credited generously.
- A fix round that changes no deliverable is sent back once, and a round that stays unchanged is logged.

The guards initially risked harming stronger models: reminders replaced full summaries, the shell filter blocked harmless inspection, long text caused quadratic parsing, and indirect reads triggered false reminders. Corrections preserve summaries, allow inspection, bound parsing, and credit indirect reads.

**Limits of self-checking.** The duct-friction solver used the rectangular duct's velocity with Huebscher's equivalent diameter, and its cross-check repeated the same choice, so wrong results were labeled verified. For a 10 m duct at 6 m/s, the old pressure drop was 11% low at 0.5 x 0.5 m and 28% low at 0.8 x 0.2 m. The clash check also counted boxes that only share a face as hard clashes. Both are fixed. The lesson is that a second computation helps only when its assumptions are independent.

**Audit fixes.** The audit corrected a gate that misread reported violations as defects and a scoring formula applied too broadly. Heuristic checks are now hints, task instructions take priority, diagnostics stay out of final messages, compaction accounts for hidden reasoning, and planner/verifier can inspect images, read-only MCP tools, and paged files. Structured builders create spreadsheets, documents, and PDF reports without container libraries.

**Input digest (unmeasured).** Before the planner first runs, the harness quotes supersession and revision lines found in the extracted input text into the planner's and worker's preamble (`SPARK_INPUT_DIGEST=0` disables it); the scan and its wiring are covered by offline tests, and its effect on scores has not been measured.

**Format gate (unmeasured).** A deliverable's extension must match its bytes: Office files must be real OOXML packages (`.docx` needs `[Content_Types].xml` and `word/document.xml`, `.xlsx` adds `xl/workbook.xml`, matching the structured builders' output), PDFs start with `%PDF-`, and JSON, CSV, and IFC are parsed. Mismatch messages name what the bytes actually are, such as plain UTF-8 text saved as `.docx`. `SPARK_FORMAT_GATE=0` keeps the earlier, structure-agnostic check. It is covered by offline tests; its effect on scores has not been measured.

**Offline evidence.** 700 unit and integration tests pass. The checker catches all 18 injected synthetic defects and reports nothing on 8 clean controls. These measure components only.

## Cross-model generalizability

I have no controlled cross-model comparison. The table reports the evidence available, not a ranking.

| Model | Role in the experiment | What is established | What is not established |
|---|---|---|---|
| Grok 4.7 (`grok-4.7`) | Generator of the submitted artifacts and local judge | Local scores are listed under Coverage above. | Scores on the declared model. The only overlap with Granite is one task on different harness versions and budgets. |
| IBM Granite 4.0 H Tiny (Q4_K_M) | Local CPU model; two live runs on one dev task | Both runs completed; each scored 0.000. Run 1 used 27,704 tokens in 4.7 minutes; Run 2 used 48,573 tokens in 13.3 minutes. | Generalization beyond one task, frontier-model performance, and whether the later guards improve scores. A small local model's zero scores do not by themselves establish that the harness alone caused the failures. |
| Qwen3-4B-Instruct-2507 | Earlier local-model attempt | Generation was about 3 tokens/second; the attempt was stopped after roughly 20 minutes before producing a deliverable. | A completed task, score, cost comparison, or reliable quality estimate. |
| Claude Opus 5.5 (`google-cloud/claude-opus-5-5`) | Declared submission model | It remains the declared model in `submission.yaml`. | No live run, score, cost, cross-model comparison, or measured effect of the guards on this model. |

The design choices intended to transfer are model-independent solvers, unit checks, retrieval, and format checks. One OpenAI-compatible client handles transport and endpoint-specific parameter fallbacks, but that compatibility does not establish equal model behavior. Planning, verification, and repair remain model-dependent.

## Efficiency and scaling

[Figure 3: score_vs_cost.png]

Figures 2 and 3 show only the earlier Granite runs, whose model cost was $0. Billed `grok-4.7` cost is listed under Coverage. One model at one budget cannot show where accuracy plateaus.

The budget controls in the submitted harness are:

- A 90M-token cap per task, counting cached input, shared by every call and split across stages in the same proportions as time. Each call reserves its estimated cost first.
- Compaction at 150,000 tokens for Claude. The arithmetic ratio 90M / 150k is 600 threshold-sized token blocks at most; this is only a theoretical scale estimate, not an observed turn or compaction count. The task clock is capped at six hours.
- Wrap-up and summary calls at medium effort, at most two fix rounds, and bounded image context.
- An optional parallel research pre-pass, off by default.

These settings are reasoned defaults and have not been tuned on scores. Next I would run the 12 deterministic tasks on a second model family, then ablate planning, verification, and strict gates with the included `scripts/ablation.py`.

## Validation

Before the four guards were added, `kit check --cancel-test` against the local model passed build, model, listen, smoke, and cancel. The MCP stage warned. The harness discovered and exposed the tool, and the worker called it successfully, but the model did not write the returned value. The planner had also written to the output file through its shell, because its read-only role was then enforced only by the prompt. `kit check --no-smoke` passed on the `grok-4.7` configuration. With Claude Opus 5.5 declared, `kit artifacts` accepts the entry and warns that files changed since the run. The full `kit check` has not been repeated on it.
