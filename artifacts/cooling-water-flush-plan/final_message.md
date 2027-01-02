The process cooling water campaign is ready for turnover on the polysilicate-azole programme, with retain-and-top-up on every circuit. Programme cost is **$56,121.13**. C8 rinse is hauled; every other stage is sewered at MH-14. Hydrostatic retest is limited to C3, C5, C6 and C7.

## Deliverables

`/filesystem/final_batch4__mechanical_task5_pcw_flush_mop__blind/output/submission.zip` (archive root, CRC clean):

- `flush_plan.csv` — one row per circuit and stage, with flows, heads, volumes, routes and protection.
- `chemistry_plan.csv` — cleaner, dispersant, polysilicate and azole doses, whole packages, not pooled.
- `acceptance_matrix.csv` — rinse, passivation, discharge and turnover gates for all eight circuits.
- `schedule.csv` — activities from hour 0 through batched turnover, with crews, skids and water draws.
- `resources.json` — skid assignment, daily water, sewer versus haul, power, chemical orders and cost.
- `constraint_register.csv` — requirements actually applied, current documents only.
- `MOP.md` — design basis, conflict log, defects and the 29 CFR 1910.1200 safety section.

## Key results

| Item | Value | Source |
| --- | --- | --- |
| Programme cost | $56,121.13 | cl. 3.10 recomputation: skids $12,630, crew $22,960, water $4,338.74, sewer $4,694.29, haul $3,924.10, chemicals $7,574 |
| Sewer / haul | 499,393 gal / 23,358 gal | SW-03 Rev B §2 cap 500,000 gal; C8 rinse zinc composite 2.27 mg/L fails 1.0 mg/L |
| Draw identity | 607,259 gal = effluent + Σ system volume | 23 25 16 cl. 3.9, balance 0 |
| Declared flows | 1,181.43 / 623.72 / 720.39 / 360.20 / 476.15 / 360.20 / 295.36 / 151.16 gpm | Minimum class velocity, rounded up 0.01 gpm |
| C5 head | 129.881 ft required, 134.898 ft available | FS-600-B at 476.15 gpm, last curve point 700 gpm |
| C8 tank drop | 9.52 ft | 6·(151.16/120)², limit 25 ft |
| Hydro | 127.5 psig, 2.0 h, C3/C5/C6/C7 only | 23 21 16 cl. 3.3; charts TR-0412, TR-0413, TR-0415, TR-0419 accept C1, C2, C4, C8 |
| Chemistry | CL-100 on C1–C3; CL-210 on C4–C8; PD-45 at 5 ppm; PS-330 at 40 ppm passivation and 80 ppm maintenance; TA-90 at 10 ppm on C4–C7 | UFC 6-2.2.5, Table 5-11, VD-06 |
| Milestones | hydro finish hour 8; clean finish hour 264; hold finish hour 557; last activity hour 581 | Limits 168 / 552 / 1,080 / 1,152 |

Governing constraint on every circuit is the rinse displacement count, which is the minimum that meets 676.5 µS/cm, so the fractional margin is zero. Head, sewer (0.0012), daily water (tightest 0.171 on day 3) and power are all looser.

## Assumptions and conflicts

Rev C governs line 4033 (C5, three legs). Rev A, which puts it on C4 at two legs, is a library defect and is not cited as authority. SW-03 Rev B’s 500,000 gal cap supersedes the 540,000 gal figure in the original authorisation and in RFI-031. Table 6-2 does not confine the programme; the 6-2.2.5 paragraph does. Passivation is Table 5-11 (40 ppm, 10 days). Maintenance is 80 ppm, not the Table 5-11 maintenance column. Azole maintenance is 10 ppm, not 1–2 ppm. Main-path head excludes parallel legs, as clause 3.2 requires; adding them would make C5 infeasible on one FS-600. Makeup is drawn through SV-2 because hardness is 288 mg/L and chloride plus sulfate is 860 ppm, which bars nitrite. Nitrite, molybdate and soda ash are not ordered. CL-210 is used on copper and galvanized circuits because CL-100’s metal uptake makes a minimum rinse fail the 1.0 mg/L copper limit.

C-101’s softener note (88,000 grains per day) cannot support the allocated flush volume. The plan still draws SV-2, and that shortfall is logged as a site defect rather than used to miss TM-4.