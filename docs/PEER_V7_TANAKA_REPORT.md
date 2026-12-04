# PEER V7 follow-up: Tanaka No. 7 (#24)

**Complete, December 4, 2026.** One fresh OpenSees solve cleared the 15% limit on both measures: **14.40% force error and 2.08% energy error**. It finished on rung 0 in about 12 seconds, matched all 620 measured samples in order, and passed all 10,268 equilibrium checks, including preload. The saved solve is now accepted as a calibration pass, bringing the [accepted register](../validation/V7/v7_tanaka/results/accepted_index.csv) to **43 of 161 eligible records**. The added flexibility was fitted to the test response; its physical source remains unverified.

| Saved model or trial | Force error | Loop energy error | Initial secant (kN/mm) |
| --- | ---: | ---: | ---: |
| V4 closest to both limits | 16.25% | 5.72% | 140.6 |
| V6 reference fit | 16.04% | 5.33% | 131.4 |
| V7 nominal shear spring | 15.75% | 4.95% | 125.3 |
| V7 assumed footing bond slip | 23.68% | 30.82% | 100.2 |
| **V7 added linear flexibility** | **14.40%** | **2.08%** | **88.0** |
| Measured | — | — | 90.5 |

### What the source confirms

The [Washington archive](https://depts.washington.edu/columdat/rectcol/txfiles/tana90u7.txt) is byte for byte identical to the local PEER record. The [NIST hysteresis plot](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=61) agrees with its force range and loop shape. The [NIST drawing and table](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=18) show a true cantilever with a 1.65 m span, a 550 mm square section, and 2,913 kN axial load. PEER lists the reported forces as net horizontal shear. The sources available for this review provide no separate footing movement, base rotation, or gauge readings for Unit 7. The [original thesis](https://doi.org/10.26021/3137) was identified, but its full text could not be retrieved.

### What changed and what remains

At 138 kN on the first excursion, the test reached **1.525 mm**. The V6 model reached the same force at **1.004 mm**, leaving **0.521 mm** of extra measured movement. The nominal shear spring supplied only **0.068 mm** of that gap. Fitting the missing movement over the first four nonzero samples gave an added series stiffness of **245 kN/mm**, about 12% of the nominal spring's initial stiffness. The trial used the existing spring as a linear surrogate and kept the V6 section, material laws, integration, axial load and displacement history. The same 90 second limit per recovery rung applied.

The added flexibility improved the early slope and the overall loop areas: across eight closed loops, the trial gave **200.27 kJ** versus **201.43 kJ** measured. The first loop still dissipated only **0.46 kJ** versus **1.66 kJ**. Peak strength also remains unresolved: at the two samples where the test reached **−617/+588 kN**, the model gave **−445/+432 kN**. The result shows that extra flexibility improves the fit. It cannot tell us how much came from the rig, footing rotation, anchorage, or the column. Before adopting a physical spring, look for the original gauge layout, footing restraint and bar development, and the measured moment history.

[Curve and loop comparison](../validation/V7/v7_tanaka/curve_comparison.png) · [Trial plan and stiffness calculation](../validation/V7/v7_tanaka/trial_plan.json) · [Accepted OpenSees model](../validation/V7/v7_tanaka/results/024/V7_tanaka_selected.mf) · [Solver receipt](../validation/V7/v7_tanaka/results/024/attempts/001/outcome.json)

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
.\tools\peer_v7_tanaka.ps1 status
```

The trial is complete. If a run is interrupted, `.\tools\peer_v7_tanaka.ps1 run` resumes the same plan.
