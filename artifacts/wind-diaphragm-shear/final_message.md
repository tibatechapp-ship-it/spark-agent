Building A2’s roof diaphragm is a semi-rigid DIAPH-MT design, reported at mesh L2 as ASD (0.6W). The installed lateral package is **$228,065.74**, under the $310,000 cap, and every hard check passes.

The wind basis is the current issue, not Revision 0 or Hall B: V = 115 mph, Kzt = 1.19, Ke = 0.867045 from benchmark BM-2, q_h = 28.745 psf at the 28.00 ft deck. The 36.00 ft screen and the field opening in S14 come from the 2026 model and the roof scan. Three deck types are used. C-E2 is PL12x1 so the E2 piers share shear; every other chord and collector is the lightest plate. Eleven panels need a tie-down.

**Deliverables**

- `output/submission.zip` — the five files below, at the zip root, CRC-clean.
- `output/lateral_schedule.xlsx` — deck, chords, 73 piers, shears, reactions, drift and cost, all ASD magnitudes.
- `output/diaphragm_plan.dxf` — transverse plan W01 and longitudinal plan W07, grid in feet, station shears and reactions matching the schedule.
- `output/constraint_register.xlsx` — 108 rows, current documents only, each clause found in the cited file.
- `output/calculations.pdf` — wind pressures through design basis, plus VE-1, convergence, connections and stability.
- `output/design_basis.md` — the two required tables and the conflict resolutions.

**Key results**

| Quantity | Value | Source |
|---|---|---|
| q_h / q_p(31) / q_p(36) | 28.745 / 29.367 / 30.307 psf | criteria 4.2, deck 28.00 ft, screen 36.00 ft |
| Line W reaction, W01, L2 | 46.012 kip | schedule; L3 is 46.109 kip, change 0.21% |
| Max diaphragm drift | 0.243 in X, 0.472 in Y | Drift sheet; limit 0.55 in |
| Worst base connection | E201, 13.29 kip of 14.00 kip | B1 = 1.40 kip/ft |
| Installed cost | $228,065.74 | deck $156,996 + steel $18,404.74 + 139 embeds $25,715 + 11 tie-downs $26,950 |

Governing reactions: S = W07, E = W01, N1 = W08, W = W01, N2 = W03, E2 = W01.

**Assumptions**

Joist spacing of 5 ft sets EAy (13,920 kip/ft, matching VE-1); the 6 ft deck span sets G', so only Z22 is multiplied by 1.15, and only for stiffness. Parapet coefficients are the issued CSV values, not the cosine sentence in the wind study. At L2 the quarter-point stations fall midway between two elements; the reported shear is the element toward the start of the line. zg is BM-2 at 3,941.02 ft, not finished floor.

---
Files written: /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/build_results.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/diaph_mt.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/geom.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/opt_cost.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/opt_greedy.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/opt_mix.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/solve.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/sweep.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/sweep2.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/sweep3.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/sweep4.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/test_solve.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/test_ve1.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/write_package.py, /filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/work/write_rest.py