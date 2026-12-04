# PEER V7: What moved the closest force and energy misses

**Complete, December 4, 2026.** Five fresh OpenSees trials on three specimens produced four complete, balanced misses and one timeout. This phase ended with **42 of 161 eligible records accepted**, representing 41 distinct measured histories. The follow-up used the saved V4/V6 reference histories and the same acceptance limits: full history in order, verified equilibrium, force and loop energy error each at most 15%, and 90 seconds per recovery rung.

| Specimen | Starting force / energy | Trial | New force / energy |
| --- | ---: | --- | ---: |
| **#24 Tanaka No. 7** | 16.04% / 5.33% (V6) | Nominal series shear spring | **15.75% / 4.95%** |
| #24 | Same | Assumed footing `Bond_SP01`, replacing the empirical penetration term in the hinge length | 23.68% / 30.82% |
| **#52 Kanda 85PDC-2** | 10.12% / 19.96% (V6) | NIST section dimensions and inferred cover | 9.23% / 20.54% |
| **#262 Potangaroa No. 1** | 11.37% / 20.77% (V4) | `Concrete07` with `Hysteretic` steel and 0.06 ultimate strain | 12.72% / 21.75% |
| #262 | Same | `Concrete07` with `Steel4` | Timed out at 90 s on rung 0 |

The four scored trials finished on rung 0 and matched every measured sample: 620 in each Tanaka trial, 1,106 for Kanda, and 1,543 for Potangaroa. The spring, slip and Kanda geometry runs are sensitivity comparisons. Their unverified inputs did not replace the selected scores in the specimen register.

## What the curves show

**Tanaka #24.** The [NIST summary](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=19) confirms the 1.65 m cantilever, section and axial load. The nominal spring reduced the first excursion stiffness from **131.4 to 125.3 kN/mm** against **90.5 kN/mm** measured. The spring's nominal yield was **1,234 kN**, above the recorded peak, and the modeled peaks stayed around ±514 kN against **−617/+588 kN**. The assumed footing slip case got closer on early stiffness (**100.2 kN/mm**). It shortened the effective flexural hinge from **331 to 106 mm** to avoid counting the penetration term twice, and it widened the later loops: **261 kJ** total versus **201 kJ** measured. Check the original Unit 7 displacement gauges, footing and bar development details and the measured moment history before adopting a spring. The full [Tanaka thesis](https://doi.org/10.26021/3137) was identified, but its full text was unavailable from the repository during this review.

**Kanda #52.** The [NIST drawing and table](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=29) give a **250 × 300 mm** section with load along the 250 mm direction. The trial used the 180 × 250 mm inner dimensions as hoop boundaries, giving outside hoop covers of 35 mm in the load direction and 25 mm across it. The OpenSees steel coordinates were checked at all three section stations. The trial kept the PEER diameters, strengths, axial load and the V6 material laws. The wider section improved force, but it made the initial slope even higher (**48.8 versus 38.8 kN/mm**). The modeled areas of the two largest loops moved slightly toward the measured values; several smaller loops were still too wide, so overall energy error went up. The original anchorage detail, exact cover convention and end rotations remain the useful evidence to find. NIST records different anchorage details across this series.

**Potangaroa #262.** The starting fit overpredicted the area of all eight closed loops. The previous `Hysteretic` swap made the large loops too narrow. The steeper 0.06 steel backbone recovered some of that area, but the largest loop still measured **50.86 kJ**, versus **59.19 kJ** in V4 and **38.50 kJ** in this trial. The early stiffness also stayed near **329 kN/mm**, versus **148 kN/mm** measured. Check the original C108 rig and displacement measurement, and compare unloading before and after the reported spalling at about **20 mm**. The Steel4 timeout gave no evidence about its fit.

The lowest effort follow-up is to pin down Tanaka's test setup. The nominal spring reduced the force miss to within **0.75 percentage points** of the limit, but it explained only a small part of the stiffness mismatch and did little for the peaks.

The [separate Tanaka follow-up](PEER_V7_TANAKA_REPORT.md) tested the amount of flexibility implied by the first excursion. Its **14.40% force / 2.08% energy** result was accepted as a calibration pass. The source of the extra flexibility and the peak force mismatch remain open.

## Saved evidence

[Curve and loop comparison](../validation/V7/v7_focused/curve_comparison.png) · [Verified trial scores](../validation/V7/v7_focused/results/verified_trials.csv) · [Trial plan](../validation/V7/v7_focused/trial_plan.json) · [Accepted model index at end of this phase](../validation/V7/v7_focused/results/accepted_index.csv)

The saved footing slip solve completed. The trial worker originally flagged a difference because the same centroid was a tuple before saving and a list in the JSON result. The [verified receipt](../validation/V7/v7_focused/results/024/attempts/002/verified_outcome.json) independently checked the native material, integration and connection data, then scored the saved history. The original worker receipt and log were retained.

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
.\tools\peer_v7.ps1 status
```

This run is complete. `.\tools\peer_v7.ps1 run` resumes this same plan if it is interrupted.
