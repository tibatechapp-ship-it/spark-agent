# Tool-Gap Analysis (29 Public PLE Dev Tasks — v0.3.8)

> **Scope note:** This tabulation is derived from the official 29-task
> metadata in `scripts/ple_29_tasks_manifest.json` (`tasks_revision: a10b6d1b5653`, dataset `v0.4.8`). Exact per-equation counts inside
> gated task prompts require fetching the Hugging Face dataset with
> `HF_TOKEN` during the Docker dev-set run.


> **v0.3.8 Catalog Update:** The deterministic catalog now contains **25 solvers** (adding `npv_euac`, `rankine_earth_pressure`, `weir_discharge`, `fds_mesh_ratio`, `terzaghi_bearing`, `consolidation_settlement`, `diaphragm_force`, `cable_ampacity`, and `short_circuit_current`) plus `aabb_clash_check` and `sim_error_metrics`. The v0.3.0 baseline table below is retained for historical gap-tracking reference.

## Historical Baseline — SPARK v0.3.0 Deterministic Catalog

- **Structural (5):** `beam_udl`, `cantilever_udl`, `beam_point`, `column_buckling`, `steel_tension_lrfd`
- **Civil (3):** `manning_channel`, `concrete_takeoff`, `hydrostatic_wall`
- **Electrical (3):** `three_phase_power`, `voltage_drop`, `feeder_losses`
- **Mechanical (5):** `pump_power`, `pipe_headloss`, `lmtd_heat_exchanger`, `duct_friction_loss`, `orifice_flow`
- **Spatial / MEP (1):** `aabb_clash_check`

## Coverage Summary (Manifest-Level)

- Total public dev tasks: **29**
- Tasks with at least one directly applicable or partial solver: **19/29** (66%)
- Primarily calculation-oriented tasks (excluding pure spec/memo/drawing-revision tasks): **25**
- Calculation tasks with current direct/partial solver coverage: **19/25** (76%)

## Per-Task Mapping

| # | Task ID | Domain | Grading | Matching v0.3.0 Tool(s) | Identified Gap / M2 Candidate |
|---:|---|---|---|---|---|
| 1 | `data-hall-mep-routing` | Mechanical engineering | `checks` | `aabb_clash_check` | 3D corridor clearance / swept-volume routing solver |
| 2 | `fire-test-validation-memo` | Mechanical engineering | `rubric` | None (Python script) | Fire-test error metrics / RMSE / bias checker |
| 3 | `data-hall-mep-routing-offset` | Mechanical engineering | `checks` | `aabb_clash_check` | Offset-grid coordinate transform + swept-volume routing |
| 4 | `eor-review-corrections` | Structural engineering | `checks-judge` | `beam_udl`, `beam_point`, `column_buckling`, `steel_tension_lrfd` | Steel connection checks / RC section capacity (partial) |
| 5 | `foundation-strategy` | Civil engineering | `checks-judge` | `concrete_takeoff` (partial) | Bearing capacity (Terzaghi/Meyerhof) & settlement |
| 6 | `landscape-sheet-revision` | Civil engineering | `rubric` | None (drawing/revision check) | Non-formula drawing revision task |
| 7 | `data-center-site-model` | Civil engineering | `checks` | `aabb_clash_check`, `manning_channel` (partial) | Detention/retention storage & grading earthwork balance |
| 8 | `engineers-estimate-check` | Civil engineering | `rubric` | `concrete_takeoff` (partial) | Unit-price takeoff reconciliation & contingency rollup |
| 9 | `footing-settlement-verification` | Civil engineering | `rubric` | None (Python script) | 1D clay consolidation & immediate/primary settlement |
| 10 | `solar-supplemental-review` | Electrical engineering | `rubric` | `three_phase_power`, `voltage_drop` | PV inverter backfeed / voltage rise / hosting capacity |
| 11 | `solar-witness-test-package` | Electrical engineering | `rubric` | None (compliance/schedule) | Test-protocol & milestone schedule generation |
| 12 | `frame-extension-method` | Civil engineering | `checks` | `beam_udl`, `beam_point`, `cantilever_udl`, `column_buckling` | Temporary shoring / staged erection load check |
| 13 | `fire-solve-convergence` | Mechanical engineering | `rubric` | None (Python script) | CFD/FDS residual & Courant/convergence diagnostics |
| 14 | `les-mesh-resolution` | Mechanical engineering | `rubric` | None (Python script) | FDS `D*/dx` non-dimensional mesh resolution check |
| 15 | `mv-conveyance-study` | Electrical engineering | `checks` | `three_phase_power`, `voltage_drop`, `feeder_losses` | Fault-current / thermal ampacity / MV trench derating |
| 16 | `data-hall-device-takeoff` | Electrical engineering | `checks` | None (BOM/script) | Schedule-to-BOM quantity/pricing reconciliation |
| 17 | `division-26-specifications` | Electrical engineering | `checks` | None (spec/compliance) | Non-numeric MasterFormat specification authoring |
| 18 | `heat-rejection-life-cycle-cost` | Mechanical engineering | `checks` | `lmtd_heat_exchanger`, `pump_power`, `pipe_headloss` | Engineering economics (NPV / EUAC / LCC) |
| 19 | `cooling-water-flush-plan` | Mechanical engineering | `checks` | `pipe_headloss`, `pump_power`, `orifice_flow` | Flushing velocity & chemical mass-dose calculation |
| 20 | `wind-diaphragm-shear` | Structural engineering | `checks` | `beam_udl`, `steel_tension_lrfd` (partial) | ASCE 7 wind diaphragm shear & collector/chord forces |
| 21 | `seismic-diaphragm-shear` | Structural engineering | `checks` | `beam_udl`, `steel_tension_lrfd` (partial) | ASCE 7 seismic `F_px` diaphragm & shear-wall distribution |
| 22 | `roof-deck-design` | Structural engineering | `checks` | `beam_udl`, `cantilever_udl`, `beam_point` (partial) | Diaphragm deck fastener / shear-strength check |
| 23 | `fill-compaction-acceptance` | Civil engineering | `rubric` | None (QA/stats) | Proctor compaction acceptance statistics (% max dry density) |
| 24 | `shoring-design-verification` | Civil engineering | `rubric` | `hydrostatic_wall`, `beam_udl`, `cantilever_udl` | Active/passive lateral earth pressure (Rankine/Coulomb) |
| 25 | `emergency-spillway-check` | Civil engineering | `rubric` | `manning_channel`, `orifice_flow` | Broad-crested weir / trapezoidal spillway hydraulics |
| 26 | `pre-application-capacity-response` | Electrical engineering | `rubric` | `three_phase_power`, `voltage_drop`, `feeder_losses` | Feeder thermal limit & short-circuit screening |
| 27 | `permission-to-operate-memo` | Electrical engineering | `rubric` | None (compliance/memo) | Interconnection closeout checklist & witness verification |
| 28 | `backfeed-energization-reply` | Electrical engineering | `rubric` | `three_phase_power` (partial) | Energization readiness & relay/protection prerequisite check |
| 29 | `lv-cable-sizing` | Electrical engineering | `checks-judge` | `voltage_drop`, `feeder_losses`, `three_phase_power` | NEC/duct-bank ampacity derating & conductor sizing |

## Historical M2 Expansion Plan (16 → 24 Solvers; 25 Shipped)

Ordered by frequency across the 29 dev tasks:

1. **Geotechnical bearing & settlement** (Terzaghi/Meyerhof + 1D consolidation) — unlocks `foundation-strategy`, `footing-settlement-verification`.
2. **Lateral earth pressure** (Rankine/Coulomb active/passive wall checks) — unlocks `shoring-design-verification`.
3. **Engineering economics** (NPV, EUAC, simple payback, LCC) — unlocks `heat-rejection-life-cycle-cost` and `engineers-estimate-check`.
4. **Weir & trapezoidal open-channel spillway** — complements `manning_channel`/`orifice_flow` for `emergency-spillway-check`.
5. **ASCE 7 diaphragm shear & collector distribution** — unlocks `wind-diaphragm-shear`, `seismic-diaphragm-shear`, `roof-deck-design`.
6. **Cable ampacity derating & fault-current screening** — completes `lv-cable-sizing`, `mv-conveyance-study`, `pre-application-capacity-response`.
7. **Fire/FDS `D*/dx` mesh & convergence diagnostics** — unlocks `les-mesh-resolution`, `fire-solve-convergence`.
8. **Detention storage & earthwork balance** — completes `data-center-site-model`.
