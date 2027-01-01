# Model Comparison Report — SPARK Agent (PLE-Bench)

> **Integrity notice:** Reference benchmark figures below come directly from
> `OPERATIONS.md` (§5b). Actual local Docker run scores for this repository
> remain **unmeasured (`0/29`)** until `scripts/run_ple_29_tasks.sh` is executed
> on a Docker host with `HF_TOKEN` and model proxy credentials. No synthetic
> scores are recorded as real results.

## Side-by-Side Comparison (3 Competition-Eligible Models)

| Model | `model_api` | Published Ref. Score | Est. Cost / Task | Reasoning Default | `SPARK_COMPACT_AT_TOKENS` | Measured (`spark-agent`) |
|---|---|---:|---:|---|---:|---|
| **Claude Opus 5.5** *(current default)* | `google-cloud/claude-opus-5-5` | `0.47–0.49` | Higher | `max` | `150000` | Pending (`0/29`) |
| **Gemini 4 Neon** | `google-cloud/gemini-4-neon` | `~0.52` | Higher | `xhigh` | `400000` | Pending (`0/29`) |
| **Gemini Helium** | `google-cloud/gemini-helium` | `~0.48` | `~$3 / task` | `xhigh` | `400000` | Pending (`0/29`) |
| **GLM 5.2** | `google-cloud/glm-5.2` | Unlisted | Proxy-dependent | `max` | `150000` | Pending (`0/29`) |

*Harness-level variance averages `~±0.05` across published runs (higher for some Gemini pairings). Only **3 scored submissions** are permitted per participant.*

## Preset Configs

Ready-to-use presets live under `configs/models/` (root `submission.yaml` remains pinned to `google-cloud/claude-opus-5-5` until real dev-set scores compare the candidates):

- `configs/models/claude-opus-5-5.yaml` — strongest tool-calling discipline; conservative `150k` compaction threshold.
- `configs/models/gemini-4-neon.yaml` — highest published reference score (`~0.52`); `400k` compaction threshold for the 1M-token context window.
- `configs/models/gemini-helium.yaml` — best cost/performance ratio (`~$3/task`, `~0.48`) for fast local iteration, calibration, and prompt/tool tuning.
- `configs/models/glm-5.2.yaml` — eligible Google-sponsored GLM preset (`max` reasoning, `150k` compaction threshold; added on `main` after the `v0.3.5` candidate pin).

## Recommended 3-Phase Evaluation & Submission Strategy

1. **Fast calibration (`gemini-helium`):** Run `--checks-only` (12 programmatic tasks, ~$36 est.) and verify `fix_economics:`, stage timings, and LibreOffice/crop-zoom behavior before spending high-cost runs.
2. **Head-to-head dev comparison (`claude-opus-5-5` vs `gemini-4-neon`):**
   ```bash
   cp configs/models/claude-opus-5-5.yaml submission.yaml
   scripts/run_ple_29_tasks.sh --checks-only
   scripts/run_ple_29_tasks.sh

   cp configs/models/gemini-4-neon.yaml submission.yaml
   scripts/run_ple_29_tasks.sh
   ```
   Compare real `artifacts/` pass rates, deliverable completeness, and `fix_economics:` false-gap rates.
3. **Final submission slots (3 total):**
   - **Slot 1:** Highest-scoring dev-set model (`gemini-4-neon` or `claude-opus-5-5`) with verified `artifacts/` and green `kit check --cancel-test`.
   - **Slot 2:** Runner-up or calibrated re-run fixing top failure modes discovered from Slot 1 logs.
   - **Slot 3:** Reserve slot for final targeted recovery before `2027-01-05`.

## Repository Readiness Snapshot

- Verified offline suite: **537 passed, 1 skipped, 5 subtests passed** on this branch; `main` at `9a451b7` was 486/2 before the runbook and checklist checks.
- Deterministic engineering catalog: **25 solvers + `aabb_clash_check` + `sim_error_metrics`** (`docs/TOOL_GAP_ANALYSIS.md`).
- Visual & deliverable verification: PDF region `crop` zoom up to `300 DPI` (`read_file` 10 MB path), standalone Office ZIP/CRC/XLSX/DOCX forensics, optional headless LibreOffice formula recalculation, and hard-constraint gate (`G=0/G=1`).
- Actual measured dev score with a sponsored model: **`0/29`**. One local partial run with Granite 4.0 H Tiny is described in `docs/writeup/submission/WRITEUP.md`.
