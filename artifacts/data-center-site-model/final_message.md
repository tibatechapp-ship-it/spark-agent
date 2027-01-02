The campus layout is feasible and is submitted as `submission/model.ifc`. Both halls, the substation, generator yard, cooling plant, berm, and retention basin are placed so that all 17 binding conditions hold, with Phase 1 standing alone. Weighted length is 366.43 (cap 473); Phase 1 is 260.43 (cap 314).

1. Deliverables
- `submission/model.ifc`: IFC4 site model (metres) with seven extruded `IfcBuilding` solids, storeys, `DCD_Layout` identity, and the road, medium-voltage, and graph payload in `DCD_Networks` on `SITE_p6_002`.

2. Key results
- Coverage: 11,775 m² (13.14% of 89,600 m²), cap 13,529.6 m² from brief 2.5. Halls 4,640 m² / GFA 9,280 m² and 4,680 m² / GFA 9,360 m², two storeys, 10 m, floor-to-floor 5.0 m.
- Wetland clearance: structures 12.0 m minimum (DH_P1 to WET1); 6 m road edge 11.0 m to WET1. Buffer is 8 m (brief 4.1, 4.4).
- Generator separation: 33.0 m to the cooling plant (Schedule B 28 m). Access to road centerline: 10.0, 14.0, 12.0, 16.98, 16.98 m (Schedule C 18 m). One entrance at (174, 0).
- Noise: 37.80 dB(A) at R1 and 38.59 dB(A) at R2 in Phase 1; 38.21 and 38.60 dB(A) at full build-out. Limit 42.35 dB(A). The 6 m berm blocks every sampled generator sightline from both receptors.
- Retention: 2,968 m² versus 1,610 m² required (11.8% of 13,647 m² impervious).
- Networks: MV 272.83 m, road 312.00 m. Phase 1 cost 260.43; total 366.43. Source: polyline lengths in `DCD_Networks`.

3. Assumptions
- One `DH_P2`, not two. The brief and the task call for two halls total, and a third 4,500 m² hall breaks the 15.1% coverage cap. `count: 2` is not a storey count.
- Road width is 6.0 m, taken from `docs/example.ifc`; the brief does not state a width. Access is checked to the centerline, which is stricter than the pavement edge.
- Barrier credit is 10 dB once. Source height is the greater of building height and 2 m, at roof level for the halls. Receiver height 1.5 m; eye height 1.7 m. Stormwater basins are not used as screens.
- Impervious area is the roofs of the two halls, substation, generator yard, and cooling plant, plus paved road area. Berm and basin are excluded, matching clause 2.5.
- Clauses 2.1, 2.4, 4.3, 4.5, 6.1, 7.2, and Schedule B H-2/H-3 do not apply to this survey or program.

---
Files written: /app/files/frontier__DCBim__p6_002/build_ifc.py, /app/files/frontier__DCBim__p6_002/verify_layout.py