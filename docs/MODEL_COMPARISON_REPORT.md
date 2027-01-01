# Model Comparison Report — SPARK Agent (PLE-Bench)

> **Integrity notice:** Reference benchmark figures below come directly from
> `OPERATIONS.md` (§5b), which records no source for them. Dev-run scores
> with a sponsored model remain **unmeasured (`0/29`)** until `scripts/run_ple_29_tasks.sh` is executed
> on a Docker host with `HF_TOKEN` and model proxy credentials. No synthetic
> scores are recorded as real results.

## Side-by-Side Comparison (4 Competition-Eligible Models)

| Model | `model_api` | Published Ref. Score | Est. Cost / Task | Reasoning Default | `SPARK_COMPACT_AT_TOKENS` | Measured (`spark-agent`) |
|---|---|---:|---:|---|---:|---|
| **Claude Opus 5.5** *(current default)* | `google-cloud/claude-opus-5-5` | `0.47–0.49` | Higher | `max` | `150000` | Pending (`0/29`) |
| **Gemini 4 Neon** | `google-cloud/gemini-4-neon` | `~0.52` | Higher | `xhigh` | `400000` | Pending (`0/29`) |
| **Gemini Helium** | `google-cloud/gemini-helium` | `~0.48` | `~$3 / task` | `xhigh` | `400000` | Pending (`0/29`) |
| **GLM 5.2** | `google-cloud/glm-5.2` | Unlisted | Proxy-dependent | `max` | `150000` | Pending (`0/29`) |

*Harness-level variance averages `~±0.05` across published runs (higher for some Gemini pairings). The rules allow **one submission** per team.*

## Preset Configs

Ready-to-use presets live under `configs/models/` (root `submission.yaml` remains pinned to `google-cloud/claude-opus-5-5` until real dev-set scores compare the candidates):

- `configs/models/claude-opus-5-5.yaml` — existing default; conservative `150k` compaction threshold.
- `configs/models/gemini-4-neon.yaml` — highest published reference score (`~0.52`); `400k` compaction threshold for the 1M-token context window.
- `configs/models/gemini-helium.yaml` — best cost/performance ratio (`~$3/task`, `~0.48`) for fast local iteration, calibration, and prompt/tool tuning.
- `configs/models/glm-5.2.yaml` — eligible Google-sponsored GLM preset (`max` reasoning, `150k` compaction threshold; added on `main` after the `v0.3.5` candidate pin).

## Recommended 3-Phase Evaluation & Submission Strategy

1. **Fast calibration (`gemini-helium`):** Run `--checks-only` (12 programmatic tasks, ~$36 est.) and verify `fix_economics:`, stage timings, and LibreOffice/crop-zoom behavior before spending high-cost runs.
2. **Head-to-head dev comparison (`claude-opus-5-5` vs `gemini-4-neon`):**
   ```bash
   # The runner uses the pinned candidate, so pass the preset as a flag.
   scripts/run_ple_29_tasks.sh --model-preset claude-opus-5-5 --checks-only
   scripts/run_ple_29_tasks.sh --model-preset claude-opus-5-5 --commit
   scripts/run_ple_29_tasks.sh --model-preset gemini-4-neon --commit
   ```
   Compare real `artifacts/` pass rates, deliverable completeness, and `fix_economics:` gap counts.
3. **Final submission (one per team):**
   - Submit the highest-scoring dev-set model with verified `artifacts/` and green `kit check --cancel-test`.
   - Before `2027-01-05 23:59 UTC` the Writeup can be un-submitted, edited, and re-submitted with a newer SHA.

## Repository Readiness Snapshot

- Verified offline suite: **581 passed, 1 skipped, 5 subtests passed** on this branch; `main` at `9a451b7` was 486/2 before the runbook and checklist checks.
- Deterministic engineering catalog: **25 solvers + `aabb_clash_check` + `sim_error_metrics`** (`docs/TOOL_GAP_ANALYSIS.md`).
- Visual & deliverable verification: PDF region `crop` zoom up to `300 DPI` (`read_file` 10 MB path), standalone Office ZIP/CRC/XLSX/DOCX forensics, optional headless LibreOffice formula recalculation, and hard-constraint gate (`G=0/G=1`).
- Dev tasks measured with a sponsored model: **`0/29`**. One local partial run with Granite 4.0 H Tiny is described in `docs/writeup/submission/WRITEUP.md`.
