All three review comments are real. I confirmed them on C-101 Rev 4 and in the workbook logic. The step ended before the package was rewritten, so `output/submission.zip` still has the old C04/C07 overhead alignments, the 45 ft Mission Drive poles, and spare ducts recorded as 0 on the crossings.

What the drawings require:

1. **C06 poles.** Mission Drive is the pavement polygon x = 760–790 ft, y = 90–1300 ft. The span from (510, 270) to (810, 270) crosses it. IEDS Rev 3 §4.9 requires both poles of that span to be 50 ft, not 45 ft. Setting depth is 10% of pole height + 2 ft = 7 ft. The takeoff must use `POLE-50` for those two poles. `POLE-SET` and `POLE-HOLE` stay one each; the hole is priced per each, not per foot. The other C06 poles stay 45 ft. That adds about $613 of material and does not change the recommendation.

2. **C04 and C07 overhead.** The site limit is the closed boundary (0, 0)–(1900, 0)–(1900, 1300)–(0, 1300). The industrial area occupies that entire north edge. The spans and poles at y = 1310 are off the property and cannot be built. Overhead is allowed only outside the industrial area and the crane rectangle, on the property, and only when it is the longest method. The cheapest on-property route that can use overhead only where that is legal is still mostly underground, so overhead is not permitted for C04 or C07. Recommend concrete-encased ductbank for both, and rebuild segments, structures, pulls, takeoff, and the Alternatives row. The bond rate has to be recomputed on the seven recommended designs after that switch.

   - C04 CEDB: north from the CUP east wall, jack-and-bore the rail (2×5 in RGS, 42 in cover, 1 spare), east at y = 1285 (on the property, 25 ft clear of W-3), HDD under Mission Drive at 84 in cover so the water main (top 56 in, OD 12.75 in) has 15 in of separation, and a deep HDD across the channel buffer at 120 in cover. Manholes at (630, 1170), (1050, 1285), (1400, 1285), and (1760, 1260) so no pull exceeds 600 ft.
   - C07 CEDB: north only to (470, 1078), which keeps the 11.33×13.33 ft manhole excavation south of the rail zone, then east, HDD under Mission Drive at 84 in cover with 1 spare, and north at x = 1048 (clear of the storm line at x = 1060) to the pad. Manhole at the (470, 1078) corner because the wall-to-rail gap cannot hold a 25 ft field-bend tangent.

3. **Spare ducts.** UFC 3-550-01 3-11.2.2 continues through the crossing. C01 and C02 HDD are 1×4 with 2 occupied sets, so spare ducts = 2. A 1×2 jack-and-bore or HDD with one occupied duct has spare ducts = 1. The conduit counts in the quotes already match those banks; the workbook field was wrong.

C01, C02, C03, C05, and C06 recommendations do not change: CEDB, CEDB, CEDB, TRAY-EN, and OH.

---
Files written: /filesystem/final_batch4__electrical_task12_conveyance_study__blind/output/build_study.py, /filesystem/final_batch4__electrical_task12_conveyance_study__blind/output/finish_study.py, /filesystem/final_batch4__electrical_task12_conveyance_study__blind/output/make_package.py, /filesystem/final_batch4__electrical_task12_conveyance_study__blind/output/write_deliverable.py