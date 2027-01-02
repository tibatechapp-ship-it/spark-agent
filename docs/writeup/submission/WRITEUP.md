# SPARK Agent: a staged, self-checking harness for physical engineering

Repository: https://github.com/tibatechapp-ship-it/spark-agent
Frozen code commit: `b515134bc240c74f8cc0a65d68dd19645d368e51` (40-character SHA; this writeup-only revision is separate).

SPARK organizes each task the way an engineering office runs a small project: survey the documents, plan, compute with code, have the result checked independently, and repair what the check finds. The harness is built and covered by offline tests. **Its performance with the declared model, `google-cloud/claude-opus-5-5`, has not been measured.** The only live evidence is one dev task run with a small local model, which scored 0. My headline observation: in both runs a same-model verifier approved bad work without inspecting it, and deterministic checks caught it. This writeup separates what was built, what was tested offline, and what was observed live.

## Constraints and how the artifacts were made

Because of my circumstances, I have no machine or environment of my own on which to run the evaluation. I also had no paid model access. The final review, the fixes described here, and the runs below were carried out with an AI coding assistant on a temporary cloud VM with 4 CPUs, about 16 GB of RAM, and no GPU.

- **Coverage.** Seven of the 29 dev tasks were fully downloaded before the download was rate-limited. I ran the lightest one, `data-center-site-model`, which has six text inputs and a deterministic grader, so no judge model was involved. The other 28 tasks are omitted.
- **Model.** IBM Granite 4.0 H Tiny (Q4_K_M GGUF), served on CPU by llama.cpp (build b13865) with a 32,768-token context. An earlier attempt with Qwen3-4B-Instruct-2507 generated only about 3 tokens per second and was stopped after roughly 20 minutes, before it wrote anything.
- **Dev-only settings.** A 30-minute clock, 3,000 output tokens per call, compaction at 20,000 tokens, 20% of the clock reserved for checking, one fix round, and no reasoning-effort parameter. The submitted commit keeps the full task clock and the Stage 2 settings.
- **Provenance.** The unmodified artifact in `artifacts/` came from the official `eval/run.py` (kit commit `40357c9`) and harness commit `6cf3af87ae29dd09dafe7192e51e3b41b6f41c5b`. The submitted commit adds the four guards described below, with their later corrections and the audit fixes, and restores the full `submission.yaml` settings, so its harness differs from the one that produced the artifact.

## System design

[Figure 1: cover.png]

One WebSocket session per task runs five stages.

1. **Orient.** Inventory the files, detect the discipline, and discover task MCP servers.
2. **Plan.** A planner lists deliverables, exact paths, sources, and methods. It wraps up at 15% of the budget. BM25 and rank fusion then rank relevant files.
3. **Work.** The worker computes with code and records key values with units and sources in a ledger that flags conflicts. It can call 25 deterministic solvers, a 3D clash check, and simulation error metrics, and it can crop and inspect drawings. It wraps up with 25% of the budget left.
4. **Verify and fix.** A fresh verifier conversation reopens the deliverables. Programmatic checks inspect paths, formats, and file structure. Gaps return to the worker for at most two fix rounds; the last gets only a logged structural check. Files broken by a fix are restored.
5. **Deliver.** Each stage degrades on failure, so files already written still count.

## Insight and failure analysis

[Figure 2: failure_breakdown.png]

| Run | Harness commit | Planning share | Score | Tokens | Minutes | Outcome |
|---|---|---:|---:|---:|---:|---|
| 1 | `b4447d6` | 0 | 0.000 | 27,704 | 4.7 | No deliverable written |
| 2 | `6cf3af8` | 0.10 | 0.000 | 48,573 | 13.3 | Invalid IFC, parse gate failed |

**Run 1.** The worker's only tool calls were two requests to a beam solver, with no prior reading of the inputs, on a site-layout task. It then stopped without writing a file. The verifier answered PASS without opening anything. Only the programmatic check objected, and the fix round changed nothing. A leaked tool call had also been accepted as the plan. I added a guard that sends the worker back, at most twice, when a deliverable in an output folder is missing or is still the untouched starter file, and I discard plans that are only leaked tool calls.

**Run 2.** The worker's first tool call wrote the file, so the new guard never fired. The two runs differ in both code and planning share, and each ran once. They are not a controlled ablation, and I draw no conclusion about the guard's effect.

**What the runs suggest.** A same-model verifier approved bad work in both runs without inspecting it. In both, deterministic checks caught the problem. Catching it was not enough, because the worker did not act on the feedback. This supports keeping programmatic checks mandatory. Whether a frontier model repairs such gaps is untested.

**Defects found in code review.** Before these runs, a review of the harness found and fixed defects that the existing tests missed:

- Streamed Claude thinking fragments lost their signature, which could break the turn after the first tool call. This was reproduced with a mock stream and has not been confirmed against a live Claude endpoint.
- There was no cumulative token limit, although Stage 2 caps a task at 100M tokens.
- After shortening tool output, context overflow could not summarize an ordinary tool loop, and one unexpected tool exception ended the work stage.
- An untouched starter file silenced the reminder to write deliverables.
- Verification raised false gaps. It treated input files named in the plan as deliverables and asked for units inside machine-read CSV and JSON values.

## Engineering reasoning

**Intended workflow.** The prompts ask for the habits of a practicing engineer: read the governing documents first, use the latest revision, compute in code, carry units, record the source of each number, keep one register row per requirement, and state assumptions. Solvers check unit dimensions, and a result is labeled verified only after a second computation agrees.

**What happened in run 2.** The planner read the IFC contract and the toy example, then called the oracle client even though the instructions say it is unavailable. No stage opened `agent_view.json`, which holds the site geometry and every binding requirement. The worker reused building names from the toy example, wrote text that is not valid STEP, and claimed in its summary that all 17 requirements were met. The verifier again said PASS without looking. The programmatic checks reported four gaps. Replaying them on the saved file shows a missing header, DATA section, and footer, and no recognized entities. In the fix round the model pasted revised text into its reply and left the file unchanged. The harness appended "4 open gap(s) remaining" to the final message.

So in this run the engineering workflow did not happen. The harness detected an invalid deliverable, and it did not detect that the governing input was never read.

**Guards added after the runs.** I made these four changes after the run that produced the artifacts. A final code review then corrected them. All of this is covered by offline tests and **has not been re-run live**, so its effect on scores is unknown.

- A verifier PASS given without opening any file is sent back once. A repeated one is recorded as unconfirmed.
- The planner's shell refuses commands that appear to write files. This is a static filter and can be bypassed.
- A worker that finishes without opening input files named in the instruction is sent back once. Tasks with MCP tools are exempt, and indirect reads are credited generously.
- A fix round that changes no deliverable is sent back once, and a round that stays unchanged is logged.

The review found that these guards could hurt a stronger model. A one-line reply to a reminder replaced the full summary, which some graders read. The shell filter refused ordinary inspection such as `pip list` and in-memory pandas formatting. Long unbroken text made parsing quadratic, and some indirect reads drew false reminders. The corrections keep the earlier summary, allow those inspections, bound the parsing, and credit more indirect reads.

**Limits of self-checking.** The duct-friction solver used the rectangular duct's velocity with Huebscher's equivalent diameter, and its cross-check repeated the same choice, so wrong results were labeled verified. For a 10 m duct at 6 m/s, the old pressure drop was 11% low at 0.5 x 0.5 m and 28% low at 0.8 x 0.2 m. The clash check also counted boxes that only share a face as hard clashes. Both are fixed. The lesson is that a second computation helps only when its assumptions are independent.

**Audit fixes, also unmeasured.** A later audit found that fixed rules could mislead a strong model. The hard-constraint gate treated a correctly reported violation in a review task as a defect, and one scoring formula was applied to every task. Heuristic checks now go to the verifier as hints, task instructions override generic guidance, and diagnostics stay out of the final message. Compaction accounts for hidden reasoning so it does not repeat every turn. The planner and verifier can inspect images and read-only MCP tools, and long files can be read in pages. Structured builders write valid spreadsheets, documents, and PDF reports without container libraries (unmeasured).

**Offline evidence.** 662 unit and integration tests pass. The checker catches all 18 injected synthetic defects and reports nothing on 8 clean controls. These measure components only.

## Cross-model generalizability

I have no cross-model performance comparison. The table below reports the evidence available, not a ranking or a claim of comparable performance.

| Model | Role in the experiment | What is established | What is not established |
|---|---|---|---|
| IBM Granite 4.0 H Tiny (Q4_K_M) | Local CPU model; two live runs on one dev task | Both runs completed; each scored 0.000. Run 1 used 27,704 tokens in 4.7 minutes; Run 2 used 48,573 tokens in 13.3 minutes. | Generalization beyond one task, frontier-model performance, and whether the later guards improve scores. A small local model's zero scores do not by themselves establish that the harness alone caused the failures. |
| Qwen3-4B-Instruct-2507 | Earlier local-model attempt | Generation was about 3 tokens/second; the attempt was stopped after roughly 20 minutes before producing a deliverable. | A completed task, score, cost comparison, or reliable quality estimate. |
| Claude Opus 5.5 (`google-cloud/claude-opus-5-5`) | Declared submission model | It remains the declared model in `submission.yaml`. | No live run, score, cost, cross-model comparison, or measured effect of the guards on this model. |

The design choices intended to transfer are model-independent solvers, unit checks, retrieval, and format checks. One OpenAI-compatible client handles transport and endpoint-specific parameter fallbacks, but that compatibility does not establish equal model behavior. Planning, verification, and repair remain model-dependent.

## Efficiency and scaling

[Figure 3: score_vs_cost.png]

Two zero scores on one task cannot show where accuracy plateaus or how much headroom remains. Both runs used a local model, so their measured model cost was **$0**; this is not a zero-cost comparison for the declared hosted model.

The budget controls in the submitted harness are:

- A 90M-token cap per task, counting cached input, shared by every call and split across stages in the same proportions as time. Each call reserves its estimated cost first.
- Compaction at 150,000 tokens for Claude. The arithmetic ratio 90M / 150k is 600 threshold-sized token blocks at most; this is only a theoretical scale estimate, not an observed turn or compaction count. The task clock is capped at six hours, so elapsed time is the practical limit before this token ceiling is demonstrated.
- The two recorded local runs used 27,704 tokens in 4.7 minutes and 48,573 tokens in 13.3 minutes; both scored 0.000 and had $0 model cost because inference was local. With only two zero-score observations on one task, no accuracy-versus-cost curve can be drawn.
- Wrap-up and summary calls at medium effort, at most two fix rounds, and bounded image context.
- An optional parallel research pre-pass, off by default.

These settings are reasoned defaults and have not been tuned on scores. With compute, I would run the 12 deterministic tasks on two model families, then ablate planning, verification, and strict gates with the included `scripts/ablation.py`.

## Validation

Before the four guards were added, `kit check --cancel-test` against the local model passed build, model, listen, smoke, and cancel. The MCP stage warned. The harness discovered and exposed the tool, and the worker called it successfully, but the model did not write the returned value. The planner had also written to the output file through its shell, because its read-only role was then enforced only by the prompt. On the submitted commit, with Claude Opus 5.5 declared, `kit validate` and `kit artifacts` accept the entry, with the expected warnings for 28 missing tasks and for files changed since the run. The full `kit check` has not been repeated on it.
