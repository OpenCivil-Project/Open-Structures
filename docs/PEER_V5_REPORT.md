# PEER V5 recovery

**Complete: 31 carried passes + 5 new V5 passes = 36 passes.** V5 ran 11 attempts across the seven targets. All five recoveries passed on their first attempt. The two remaining specimens each tried both follow-ups.

The [carried results](../validation/V5/v5_recovery/results/carried.csv) include the selected models, source files, scores, saved solver results and receipts. They retain the original V4 specimen IDs, attempt numbers and file hashes. The [V5 scores](../validation/V5/v5_recovery/results/targets.csv) are separate.

Each trial used the corrected V4 model, full loading history, equilibrium checks and a limit of 90 seconds per recovery rung. Both scores had to be at most 15%: normalized force RMSE and the sum of absolute errors in closed loop areas divided by the total measured loop area. Sakai B5 used three Lobatto points, as in its V4 selection; all other targets kept their V4 baseline integration. V2 scores are shown as recorded. V5 used the compatible V2 material settings and retained the V4 stiffness, reinforcement and connection assumptions.

## What ran

Scores are force error / energy error. Strains are dimensionless.

| ID | Specimen | V2 | V4 selected | Best V5 |
| --- | --- | --- | --- | --- |
| 12 | Zahn #8 | 13.15% / 3.83% | 15.42% / 3.20% | **14.36% / 3.96% (pass)** |
| 14 | Watson and Park #6 | 11.92% / 8.43% | 11.87% / 18.60% | **11.96% / 9.06% (pass)** |
| 70 | Sakai B5 | 12.93% / 13.36% | 31.10% / 21.52% | 18.07% / 12.88% (force miss) |
| 88 | Atalay and Penzien 1S1 | 8.44% / 10.84% | 9.63% / 19.16% | 8.52% / 16.23% (energy miss) |
| 93 | Atalay and Penzien 6S1 | 10.55% / 13.49% | 8.95% / 19.01% | **10.89% / 13.62% (pass)** |
| 348 | Kunnath A4 | 10.11% / 12.22% | 13.96% / 37.38% | **10.01% / 12.69% (pass)** |
| 349 | Kunnath A5 | 11.34% / 3.31% | 13.43% / 24.47% | **11.33% / 3.29% (pass)** |

- **12:** `Concrete07` with peak strain 0.0025, `Mander` and `ReinforcingSteel` passed on the first trial.
- **14:** `Concrete04`, cover endpoint 0.008, `SaatciogluRazvi` and `Steel01` passed on the first trial.
- **70:** `Concrete01`, cover endpoint 0.008, `ModifiedKentPark` and `ReinforcingSteel` scored **18.07% / 12.88%**. Adding a core endpoint of −0.035 scored **19.21% / 12.18%**. Substituting `Concrete02` in the first configuration gave no score: the path reversed before a measured target.
- **88:** `Concrete01`, peak strain 0.0025, cover endpoint 0.008, `Mander` and `Hysteretic` with ultimate strain 0.12 scored **10.24% / 18.43%**. Using 0.06 scored **9.46% / 18.23%**. Keeping the concrete settings and using `ReinforcingSteel` with 0.008 hardening onset and 0.09 ultimate strain scored **8.52% / 16.23%**.
- **93:** `ConcreteD`, `ModifiedKentPark` and `Hysteretic` passed on the first trial.
- **348:** `Concrete07`, `SaatciogluRazvi` and `Hysteretic` passed on the first trial.
- **349:** `Concrete01` with peak strain 0.0025, `SaatciogluRazvi` and `Steel02` passed on the first trial.

## V6 blockers

Sakai B5 is still 3.07 percentage points over the force limit, and Atalay and Penzien 1S1 is 1.23 points over the energy limit. Ang #3 and #4 (IDs 5 and 6) remain blocked by the uneven 120–75–120 mm bar spacing and were outside the V5 run. The [V6 backlog](PEER_V4_HANDOFF.md#v6-backlog-after-the-focused-v5-run) holds the remaining review.

## Status and resume

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
.\tools\peer_v5.ps1 status
.\tools\peer_v5.ps1 run      # Start or resume in the background if interrupted
```

The [checkpoint](../validation/V5/v5_recovery/checkpoint.json) records progress. The [plan](../validation/V5/v5_recovery/recovery_plan.json) records the V2 settings and V4 baselines. Each target has an `attempts.csv` and its solver receipts under `results/<ID>/`.
