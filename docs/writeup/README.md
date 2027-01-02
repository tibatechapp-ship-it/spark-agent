# Kaggle Writeup kit

The prepared submission is in [`submission/WRITEUP.md`](submission/WRITEUP.md),
with its figures, cover image, and the raw results of the earlier local runs.
It documents the artifacts produced with `grok-4.7` (15M-token cap per task,
graded locally with `grok-4.7` as judge). The figures and `submission/runs/`
cover only the earlier Granite runs.

![SPARK architecture](architecture.png)

## System design

SPARK treats an engineering task as a small project with a fixed deadline. One WebSocket session per task runs a fixed sequence of stages.

- **Orient.** List the project files, detect the discipline, and discover any MCP tool servers the task provides.
- **Plan.** A read-only planner lists deliverables and their paths. It wraps up at 15% of the task time. In projects with more than 15 files, file text is then ranked against the task and the plan with BM25 and reciprocal-rank fusion (no embeddings, no network).
- **Work.** The worker computes with code and records key values, with units, in an evidence ledger that flags conflicting quantities. It can call 25 deterministic solvers across structural, civil, electrical, and mechanical engineering, plus a 3D clash check and simulation error metrics. PDF drawings can be rendered and inspected visually, with a text-only fallback, and a document reader exposes comments, tracked changes, and hidden sheets. The worker stops with 25% of the time left.
- **Verify and fix.** A fresh verifier conversation re-reads the deliverables and recomputes numbers. Programmatic checks confirm paths, formats, and XLSX/DOCX/IFC structure. Heuristic findings reach the verifier as hints. Gaps go back to the worker for at most two fix rounds; the last round gets only a logged structural check. If a fix round deletes, empties, or breaks a declared deliverable, or empties or breaks one named only in the plan, its earlier valid version is restored.
- **Deliver.** Every stage degrades on failure, so the harness returns the best result so far and files already written still count.

Offline, the programmatic layer must catch at least 90% of 18 injected defects with no false positives on clean controls (`tests/test_defect_injection.py`). That measures the checker on synthetic cases only.

## Generate the figures and draft after a real run

Use the original `eval/run.py` run folders (the ones without `-artifacts-`
in the name). Keep the output outside the submission checkout so the
checked commit stays unchanged.

```bash
RUNS=~/ple-workspace/ple/runs
python3 scripts/writeup_report.py --out ~/ple-writeup --png \
  --sha <40-character SHA printed by the runner> \
  --run "Claude Opus 5.5=$RUNS/<primary-run>" \
  --run "Gemini 4 Neon=$RUNS/<second-run>" \
  --ablation "No fix rounds=$RUNS/<ablation-run>"
```

The script writes `architecture`, `score_vs_cost`, and `failure_breakdown`
figures and `writeup_draft.md`. It refuses runs with no measured tasks and
`--artifacts` regrades. Comparisons use only tasks shared by all runs.
Cost is total input plus output tokens, or runtime when a run has no token
counts. `--png` needs Chrome or Chromium; otherwise SVG files are kept.

Replace every `[[FILL: ...]]` marker from the trajectories in
`<run>/attempt*/jobs/dev/<task>__*/agent/`, then keep the text under 2,000
words. The outcome buckets are mechanical; the causes must come from
reading the logs.

## Suggested experiment order

1. Primary model, full 29 tasks: `scripts/docker_eval.sh --commit`.
2. Second model family: `scripts/docker_eval.sh --model-preset gemini-4-neon --commit`.
3. One ablation on the 12 `--checks-only` tasks, run directly with
   `eval/run.py --no-export` on a scratch copy whose `submission.yaml`
   sets `SPARK_MAX_FIX_ROUNDS: "0"` or `SPARK_PHASE1_GATES: "0"`.
