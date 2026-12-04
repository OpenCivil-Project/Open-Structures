# PEER V6: Energy misses

The [two targeted follow-up trials](PEER_V6_TARGETED_REPORT.md) are complete. #22 and #95 both passed, bringing the current total to 40 passing records. The follow-up report also records the Kanda source discrepancies.

**Complete, December 3, 2026.** OpenSees ran **14 fresh trials across all 10 energy misses**: one pass, eight scored misses and five timeouts. The 37 previous passes were carried forward without reruns. This round's [accepted model index](../validation/V6/v6_energy/results/accepted_index.csv) has **38 of 159 eligible records**: 31 from V4, five from V5, one from the first V6 review (#207), and one from this round (#88). These represent **37 distinct measured histories** because Kanda #48 and #50 share the same measured samples.

## What ran

Each specimen started from the saved V4 or V5 trial with the lowest energy error among trials meeting the force limit. The run kept the full displacement history, the qualified V4 solver rules, the 90 second limit per recovery rung, and the cutoff of **15% or less on both scores**. Force error is the sample by sample RMSE divided by the measured peak absolute force. Energy error adds the absolute area differences for corresponding closed loops and divides by the total measured loop area.

Scores are **force / energy error**. A dash means no archived V2 score. A timeout gives no fresh score. Changes below are relative to the starting fit. Some V2 models used a shear spring or different hinge integration; the replays kept the V4 rig and integration and tested the material settings.

| Specimen | V2 archived | V4 selected | Starting fit | V6 trials in order |
| --- | --- | --- | --- | --- |
| **#88 Atalay 1S1** | 8.44% / 10.84% | 9.63% / 19.16% | V5 #3: 8.52% / 16.23% | Steel ultimate strain 0.06: **8.13% / 13.70%, pass** |
| #95 Atalay No. 10 | 11.78% / 16.35% | 12.83% / 18.18% | V4 #26: 13.34% / 18.11% | V2 material package (`ConcreteD`, `ModifiedKentPark`, peak strain 0.0025, steel hardening onset 0.008, ultimate strain 0.09): **12.58% / 15.21%**; no concrete tension and earlier steel hardening on starting fit: 12.79% / 17.85% |
| #22 Tanaka No. 5 | — | 14.67% / 18.42% | V4 #54: 14.81% / 18.30% | Cover peak strain 0.0025: 14.47% / 17.80%; `Hysteretic` steel on starting fit: **15.09% / 13.21%** |
| #52 Kanda 85PDC-2 | 11.57% / 18.55% | 9.43% / 28.57% | V4 #25 | `Hysteretic`: 10.72% / 20.75%; add `ModifiedKentPark` and peak strain 0.0025: 10.12% / 19.96% |
| #53 Kanda 85PDC-3 | 9.60% / 21.18% | 10.16% / 44.09% | V4 #26 | V2 `Hysteretic` / `ModifiedKentPark` plus the archived strain settings: 9.87% / 21.38% |
| #51 Kanda 85PDC-1 | 17.92% / 24.71% | 11.82% / 46.77% | V4 #26 | `Hysteretic`, ultimate strain 0.12, using the disputed PEER yield for comparison: timeout on rung 1 |
| #262 Potangaroa No. 1 | — | 11.37% / 20.77% | V4 #5 | `Hysteretic`: 13.45% / 23.52% |
| #264 Potangaroa No. 4 | — | 12.13% / 22.00% | V4 #5 | `Hysteretic`: timeout on rung 1 |
| #351 Kunnath A7 | 13.99% / 19.17% | 14.68% / 35.44% | V4 #5 | `SaatciogluRazvi` with `Hysteretic` and peak strain 0.0025, then the confinement change alone: both timed out on rung 0 |
| #404 Kowalsky and Moyer No. 2 | — | 14.71% / 32.99% | V4 #5 | Steel hardening onset 0.025: timeout on rung 0 |

## What we learned

The geometry, cover, bar layout, material strengths, axial loads and force conversion checked against PEER for all ten starting models. That verifies the transfer into the model; the laboratory boundary conditions and material curves still need independent evidence. Nine starting fits overpredicted total loop area. #95 was the exception: its 36.62 kJ modeled total was only 3.52% below the measured 37.95 kJ, but several individual loops missed in opposite directions.

- **#88:** Reducing the `ReinforcingSteel` ultimate strain from 0.09 to 0.06 kept the same yield and ultimate stresses and increased the native hardening slope from 9.20 to 12.35 GPa. The change brought the modeled total from 19.45 to 19.01 kJ against 17.39 kJ measured. Cycle 17 came down from 2.63 to 2.56 kJ against 2.23 kJ measured. All 1,415 samples matched in order on rung 0 with balanced equilibrium. This is a calibration result; the test does not establish 0.06 as the measured ultimate strain. [Selected model](../validation/V6/v6_energy/results/088/V6_energy_selected.mf) · [Acceptance receipt](../validation/V6/v6_energy/results/088/accepted.json)
- **#22 and #95:** These were the closest candidates for another trial. #22 needed 0.09 percentage points of force improvement, with room on energy. The cover strain change had improved force with `ReinforcingSteel`, so it was combined with the `Hysteretic` fit next. #95's two largest late loops near 50 mm were 5.38 and 5.59 kJ measured against 4.47 and 4.73 kJ in this round's best trial. Its energy score was 0.21 points over the cutoff; the follow-up tested ultimate strain 0.12 on the same `ConcreteD` fit. [Both follow-up scores](PEER_V6_TARGETED_REPORT.md#the-two-trials)
- **Kanda #51–53:** #53 cut its energy error by 22.71 points. #52's best V6 total was only 2.03% above measured, yet its loop error was 19.96%. The [NIST test summary](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=30) documents different bar anchorage among the specimens and lists #51's longitudinal yield as 338 MPa; PEER and the model use 374 MPa. Get the original anchorage details and resolve #51's coupon value before fitting the three as a family.
- **Potangaroa #262 and #264:** The #262 steel swap went from too much total energy (203.68 kJ) to too little (136.10 kJ) against 168.65 kJ measured. It worsened the score, and #264 timed out. Check the recorded spalling and unloading in the larger loops before applying a steel change to the family.
- **#351 and #404:** No new score. #351's large late loop errors coincide with the part of the recorded history where PEER lists damage near 80 mm. Trace the recorded spiral fracture and bar buckling before another confinement trial. On #404, inspect the last three loops at about 258 mm; each has more than 10 kJ excess area in the V4 fit. The PEER effective force conversion matched the source audit.

## Files and PowerShell

[Loop area comparison](../validation/V6/v6_energy/loop_area_errors.png) · [All trials](../validation/V6/v6_energy/results/trials.csv) · [Input audit](../validation/V6/v6_energy/model_audit.csv) · [Starting loop audit](../validation/V6/v6_energy/cycle_audit.csv) · [Trial plan](../validation/V6/v6_energy/trial_plan.json)

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
.\tools\peer_v6.ps1 status energy
.\tools\peer_v6.ps1 run energy    # Resume if interrupted; this run is complete
```
