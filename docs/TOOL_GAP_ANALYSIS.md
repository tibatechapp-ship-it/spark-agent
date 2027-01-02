# Tool-Gap Analysis (29 Public PLE Dev Tasks — v0.3.8)

> **Scope note:** This tabulation is derived from the official 29-task
> metadata in `scripts/ple_29_tasks_manifest.json` (`tasks_revision: a10b6d1b5653`, dataset `v0.4.8`). Exact per-equation counts inside
> gated task prompts require fetching the Hugging Face dataset with
> `HF_TOKEN` during the Docker dev-set run.
> The percentages below count tasks whose metadata suggests a relevant
> tool. They do not measure how many of a task's actual calculations the
> catalog covers, and they do not satisfy the ROADMAP W1 acceptance target.
> The catalog remained unchanged through v0.3.19 and expanded in v0.3.23 to 28 solvers + 2 auxiliary tools.

> **Coverage legend:**
> - **direct** — at least one v0.3.8 solver or auxiliary tool implements a
>   calculation explicitly named by the task title.
> - **partial** — only supporting or adjacent solvers exist; the primary
>   calculation is still a gap.
> - **none** — no deterministic solver in the current catalog applies.

## Deterministic Catalog — SPARK v0.3.23 (28 solvers + 2 auxiliary tools)

- **Structural (6):** `beam_udl`, `cantilever_udl`, `beam_point`, `column_buckling`, `steel_tension_lrfd`, `diaphragm_force`
- **Civil (9):** `manning_channel`, `concrete_takeoff`, `hydrostatic_wall`, `terzaghi_bearing`, `consolidation_settlement`, `rankine_earth_pressure`, `weir_discharge`, `detention_storage`, `trapezoidal_spillway`
- **Electrical (6):** `three_phase_power`, `voltage_drop`, `feeder_losses`, `cable_ampacity`, `short_circuit_current`, `pv_backfeed`
- **Mechanical (7):** `pump_power`, `pipe_headloss`, `lmtd_heat_exchanger`, `duct_friction_loss`, `orifice_flow`, `npv_euac`, `fds_mesh_ratio`
- **Auxiliary (2):** `aabb_clash_check`, `sim_error_metrics`

## Coverage Summary (Manifest-Level, v0.3.23 Catalog)

- Total public dev tasks: **29**
- Tasks with at least one directly applicable or partial solver: **23/29** (79%)
- Primarily calculation-oriented tasks (excluding pure spec/memo/drawing-revision tasks: `landscape-sheet-revision`, `solar-witness-test-package`, `division-26-specifications`, `permission-to-operate-memo`): **25**
- Calculation tasks with current direct/partial solver coverage: **23/25** (92%)
- Breakdown: **13** direct, **10** partial, **6** none

## Per-Task Mapping

| # | Task ID | Domain | Grading | v0.3.8 tool(s) | Coverage | Remaining gap / M2 candidate |
|---:|---|---|---|---|---|---|
| 1 | `data-hall-mep-routing` | Mechanical engineering | `checks` | `aabb_clash_check` | direct | 3D corridor clearance / swept-volume routing solver (task's `solution.py` still written by the worker) |
| 2 | `fire-test-validation-memo` | Mechanical engineering | `rubric` | `sim_error_metrics` | direct | None for error metrics; memo remains rubric-graded |
| 3 | `data-hall-mep-routing-offset` | Mechanical engineering | `checks` | `aabb_clash_check` | direct | Offset-grid coordinate transform + swept-volume routing |
| 4 | `eor-review-corrections` | Structural engineering | `checks-judge` | `beam_udl`, `beam_point`, `column_buckling`, `steel_tension_lrfd` | partial | Steel connection checks / RC section capacity |
| 5 | `foundation-strategy` | Civil engineering | `checks-judge` | `terzaghi_bearing`, `consolidation_settlement`, `concrete_takeoff` | direct | Aggregate-pier design comparison / ground-improvement strategy |
| 6 | `landscape-sheet-revision` | Civil engineering | `rubric` | None | none | Non-formula drawing/revision task |
| 7 | `data-center-site-model` | Civil engineering | `checks` | `aabb_clash_check`, `manning_channel`, `detention_storage` | partial | Grading earthwork balance (detention storage added in v0.3.23) |
| 8 | `engineers-estimate-check` | Civil engineering | `rubric` | `concrete_takeoff`, `npv_euac` | partial | Unit-price takeoff reconciliation & contingency rollup |
| 9 | `footing-settlement-verification` | Civil engineering | `rubric` | `consolidation_settlement`, `terzaghi_bearing` | direct | Immediate settlement & layered soil profiles |
| 10 | `solar-supplemental-review` | Electrical engineering | `rubric` | `three_phase_power`, `voltage_drop`, `pv_backfeed` | partial | Full utility hosting capacity screening (PV backfeed added in v0.3.23) |
| 11 | `solar-witness-test-package` | Electrical engineering | `rubric` | None | none | Test-protocol & milestone schedule generation |
| 12 | `frame-extension-method` | Civil engineering | `checks` | `beam_udl`, `beam_point`, `cantilever_udl`, `column_buckling` | partial | Temporary shoring / staged erection load check |
| 13 | `fire-solve-convergence` | Mechanical engineering | `rubric` | `sim_error_metrics` | partial | CFD/FDS residual & Courant/convergence diagnostics |
| 14 | `les-mesh-resolution` | Mechanical engineering | `rubric` | `fds_mesh_ratio` | direct | Multi-mesh refinement report and LES-specific CFL guidance |
| 15 | `mv-conveyance-study` | Electrical engineering | `checks` | `three_phase_power`, `voltage_drop`, `feeder_losses`, `short_circuit_current`, `cable_ampacity` | direct | MV trench derating detail and conductor schedule generation |
| 16 | `data-hall-device-takeoff` | Electrical engineering | `checks` | None | none | Schedule-to-BOM quantity/pricing reconciliation |
| 17 | `division-26-specifications` | Electrical engineering | `checks` | None | none | Non-numeric MasterFormat specification authoring |
| 18 | `heat-rejection-life-cycle-cost` | Mechanical engineering | `checks` | `lmtd_heat_exchanger`, `pump_power`, `pipe_headloss`, `npv_euac` | direct | None; LCC now has a deterministic economics solver |
| 19 | `cooling-water-flush-plan` | Mechanical engineering | `checks` | `pipe_headloss`, `pump_power`, `orifice_flow` | partial | Flushing velocity & chemical mass-dose calculation |
| 20 | `wind-diaphragm-shear` | Structural engineering | `checks` | `beam_udl`, `steel_tension_lrfd` | partial | ASCE 7 wind diaphragm shear & collector/chord forces (`diaphragm_force` is seismic-only) |
| 21 | `seismic-diaphragm-shear` | Structural engineering | `checks` | `diaphragm_force`, `beam_udl`, `steel_tension_lrfd` | direct | Shear-wall distribution beyond the Fpx envelope |
| 22 | `roof-deck-design` | Structural engineering | `checks` | `beam_udl`, `cantilever_udl`, `beam_point` | partial | Diaphragm deck fastener / shear-strength check |
| 23 | `fill-compaction-acceptance` | Civil engineering | `rubric` | None | none | Proctor compaction acceptance statistics (% max dry density) |
| 24 | `shoring-design-verification` | Civil engineering | `rubric` | `rankine_earth_pressure`, `hydrostatic_wall`, `beam_udl`, `cantilever_udl` | direct | Coulomb/cohesion lateral earth pressure & strut loads |
| 25 | `emergency-spillway-check` | Civil engineering | `rubric` | `weir_discharge`, `manning_channel`, `orifice_flow`, `trapezoidal_spillway` | direct | None for trapezoidal spillway geometry/rating curve (added in v0.3.23) |
| 26 | `pre-application-capacity-response` | Electrical engineering | `rubric` | `three_phase_power`, `voltage_drop`, `feeder_losses`, `short_circuit_current`, `cable_ampacity` | direct | Utility feeder hosting/thermal screening coordination |
| 27 | `permission-to-operate-memo` | Electrical engineering | `rubric` | None | none | Interconnection closeout checklist & witness verification |
| 28 | `backfeed-energization-reply` | Electrical engineering | `rubric` | `three_phase_power`, `short_circuit_current` | partial | Energization readiness & relay/protection prerequisite check |
| 29 | `lv-cable-sizing` | Electrical engineering | `checks-judge` | `voltage_drop`, `feeder_losses`, `three_phase_power`, `cable_ampacity` | direct | Wire schedule generation and neutral/grounding sizing |

## Remaining M2 Gap Candidates (Ordered by Dev-Set Frequency)

1. **Grading earthwork balance** — `data-center-site-model` (detention storage closed in v0.3.23 by `detention_storage`).
2. **Schedule-to-BOM quantity/pricing reconciliation** — `data-hall-device-takeoff`; adjacent `concrete_takeoff` and `npv_euac` only cover part of the workflow.
3. **Proctor compaction acceptance statistics** — `fill-compaction-acceptance`.
4. **Utility hosting capacity screening** — `solar-supplemental-review` (PV inverter backfeed & voltage rise closed in v0.3.23 by `pv_backfeed`).
5. **CFD/FDS residual & Courant convergence diagnostics** — `fire-solve-convergence` (complements `sim_error_metrics` and `fds_mesh_ratio`).
6. **Steel connection & RC section capacity** — `eor-review-corrections`, `roof-deck-design`.
7. **Wind diaphragm shear & collector/chord forces** — `wind-diaphragm-shear`.
8. **Flushing velocity & chemical mass-dose** — `cooling-water-flush-plan`.
9. **Temporary shoring / staged erection load check** — `frame-extension-method`.
10. **Coulomb/cohesion lateral earth pressure & strut loads** — `shoring-design-verification`.
11. **Trapezoidal spillway geometry and rating curve** — `emergency-spillway-check` *(closed in v0.3.23 by `trapezoidal_spillway`)*.
12. **Aggregate-pier design comparison** — `foundation-strategy`.
13. **MV trench derating detail and conductor schedule generation** — `mv-conveyance-study`, `lv-cable-sizing`.
14. **Energization readiness & relay/protection prerequisite check** — `backfeed-energization-reply`.

## What the v0.3.8 Catalog Closed

The nine solvers added after the original v0.3.0 baseline change the
manifest-level coverage from 19/29 (66%) to 23/29 (79%):

- `terzaghi_bearing` + `consolidation_settlement` → `foundation-strategy`, `footing-settlement-verification`
- `rankine_earth_pressure` → `shoring-design-verification`
- `weir_discharge` → `emergency-spillway-check`
- `npv_euac` → `heat-rejection-life-cycle-cost`, `engineers-estimate-check` (partial)
- `fds_mesh_ratio` → `les-mesh-resolution`
- `diaphragm_force` → `seismic-diaphragm-shear`
- `cable_ampacity` + `short_circuit_current` → `mv-conveyance-study`, `lv-cable-sizing`, `pre-application-capacity-response`, `backfeed-energization-reply` (partial)
- `sim_error_metrics` (auxiliary) → `fire-test-validation-memo`, `fire-solve-convergence` (partial)

## What v0.3.23 Added

Three deterministic solvers were added on top of the v0.3.8 baseline
(catalog now **28** solvers + **2** auxiliary tools; manifest-level coverage
stays **23/29** (79%) and **23/25** (92%) calculation tasks because all three
target tasks already had adjacent solvers):

- `detention_storage` → `data-center-site-model` (partial — grading earthwork balance remains)
- `pv_backfeed` → `solar-supplemental-review` (partial — utility hosting capacity screening remains)
- `trapezoidal_spillway` → `emergency-spillway-check` (direct)
