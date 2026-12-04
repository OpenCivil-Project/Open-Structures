# PEER flexure status after V7

**December 4, 2026. V4 through V7 are complete.** The current [accepted model index](../validation/V7/v7_tanaka/results/accepted_index.csv) has **43 calibration passes: 31 from V4, five from V5, six from V6, and one from V7**. This includes the two [Ang specimens with uneven longitudinal bars](PEER_V6_ANG_REPORT.md) and Tanaka No. 7 (#24). The 43 records represent **42 distinct measured histories** because Kanda #48 and #50 share the same displacement and force samples. The [specimen register](PEER_CURRENT_SPECIMENS.csv) covers all 416 source records and gives each ID's status, score, source flags and file paths.

**[V7 focused follow-up](PEER_V7_FOCUSED_REPORT.md).** Five trials on Tanaka #24, Kanda #52 and Potangaroa #262 yielded four scored misses and one timeout. The closest of those trials was the Tanaka nominal shear spring at **15.75% force / 4.95% energy**.

**[V7 Tanaka follow-up](PEER_V7_TANAKA_REPORT.md).** The saved trial with added linear flexibility is the accepted calibration for #24 at **14.40% force / 2.08% energy**. The flexibility was fitted to the first excursion, its physical source is unverified, and the model still underpredicts peak forces.

## Scope and outcome

| Group | Records | Meaning |
| --- | ---: | --- |
| Eligible Flexure | **161** | 43 passed, 67 scored and missed, 51 have no qualifying score |
| Flexure blocked in preparation | **137** | V4 did not solve these; two of the original 139 blocks were cleared in the Ang follow-up |
| Outside the Flexure campaign | **118** | 68 Flexure–Shear and 50 Shear |
| **Source catalog** | **416** | **298** are labeled Flexure |

A pass requires the full measured displacement history in order, verified equilibrium, and **at most 15% on both errors**. Force error is the sample by sample force RMSE divided by the measured peak absolute force. Energy error compares corresponding closed loop areas, adding the absolute differences and dividing by the total measured loop area.

## The 118 eligible records still open

For each of the 67 scored misses, this summary uses the qualified attempt that came closest to meeting both limits: the smallest of the larger errors, with the sum as a tiebreaker. Both scores come from the same attempt. Timeouts and unselected sensitivity trials are excluded.

| Size of miss | Force only | Energy only | Both | Total |
| --- | ---: | ---: | ---: | ---: |
| Near: above 15% through 18% | 1 | 0 | 0 | **1** |
| Middle: above 18% through 50% | 8 | 7 | 19 | **34** |
| Large: above 50% | 0 | 0 | 32 | **32** |
| **Total scored misses** | **9** | **7** | **51** | **67** |

- **Near:** Kowalsky and Moyer No. 3 (#405) is the only remaining near miss, at **17.06% force / 7.71% energy**. Both V6 trials timed out, so its V4 score still stands. Kunnath A6 (#350, 18.01% / 8.74%) and Sakai B5 (#70, 18.07% / 12.88%) sit just above the near cutoff. Sakai is the only archived V2 pass in the current eligible set that still misses.
- **Energy only:** Kanda #51, #52 and #53 (**46.77%, 19.96%, 21.38%** energy error); Potangaroa #262 and #264 (**20.77%, 22.00%**); Kunnath #351 (**35.44%**); and Kowalsky and Moyer #404 (**32.99%**). Their force scores meet 15%. V6 tried all seven, improving scores for #52 and #53. The other 27 middle misses, which all miss force, stayed deferred in V6.
- **Large:** V6 audited all 32 and reran 10; 22 still have only their V4 runs. Start from the source issues in the [V6 review](PEER_V6_REPORT.md#what-the-audit-found), such as Galeota's specimen mapping and cage, the NIST coupon and damage records, and Matamoros's sensitivity to integration.
- **No qualifying score (51):** All had V4 timeouts and rejected candidate settings. For 45, those are the only recorded outcomes; five also produced a path that reversed before the measured target (#105, #109, #112, #114, #115), and #253 had an attempt with no complete closed displacement loop for energy scoring. V6 deferred this group. The other **51** in the table above are scored misses on **both** metrics.

## Irregular longitudinal bars

| Specimen | Archived V2 force / energy (even gaps) | V6 force / energy (uneven gaps) |
| --- | --- | --- |
| Ang No. 3 (#5) | 5.48% / 3.08% | **5.48% / 4.70%, passed** |
| Ang No. 4 (#6) | 7.26% / 7.13% | **7.18% / 9.44%, passed** |

V4 blocked both because it could only place even gaps. V6 used the **120–75–120 mm** centers along local 3 from the NIST figure and verified all steel fiber positions at every native section station before solving. See the [Ang report](PEER_V6_ANG_REPORT.md) for the cover correction, remaining drawing assumptions and saved models. The separate Ang Nos. 1 and 2 (#260 and #261) passed in V4.

Two related records stay separate: Amitsu CB060C (#73) has **74–37–37–74 mm** bar gaps and is outside scope because PEER labels it Flexure–Shear. Lehman 430 (#373) has longitudinal bars bundled in two layers and is blocked in preparation; the axial rig also needs review. Across the 137 remaining preparation blocks, the first recorded reasons are rotating axial load rig (52), section or reinforcement mapping (36), missing or uncertain materials or cover (14), unresolved setup or force convention (14), other supports, anchorage or load history (12), and incomplete or missing measured history (9). A record can have additional blockers.

## What ran and where to start next

The score counts on the **original 159 eligible records** show how coverage changed. The two Ang passes expanded this set to 161 after the targeted phase:

| Snapshot | Passed | Force only miss | Energy only miss | Both miss | No score pair |
| --- | ---: | ---: | ---: | ---: | ---: |
| V2 archive | 27 | 7 | 13 | 31 | 81 |
| V4 selected fits | 31 | 16 | 14 | 47 | 51 |
| V4 with the seven V5 results | 36 | 16 | 10 | 46 | 51 |
| Current results on the original set | **41** | **9** | **7** | **51** | **51** |

V2 uses the archived models and scores; its 81 without a pair include 49 pending, 15 marked unsupported and 17 rejected. V4 selected by the sum of the errors. The current register's method for choosing a miss moved five records from force only to both misses using existing V4 results. For example, Sakai B4 (#69) changed from **35.97% / 12.26%** to **23.42% / 29.19%** because the second attempt's larger error is smaller. That count change reflects which fit is displayed.

| Completed work | New passes | Running total |
| --- | --- | ---: |
| [V4 calibration](PEER_V4_HANDOFF.md) | 31 | 31 |
| [V5 recovery](PEER_V5_REPORT.md) | 5: #12, #14, #93, #348, #349 | 36 |
| [V6 near and large miss review](PEER_V6_REPORT.md) | 1: #207 | 37 |
| [V6 energy trials](PEER_V6_ENERGY_REPORT.md) | 1: #88 | 38 |
| [V6 targeted trials and Kanda source check](PEER_V6_TARGETED_REPORT.md) | 2: #22, #95 | 40 |
| [V6 Ang uneven spacing follow-up](PEER_V6_ANG_REPORT.md) | 2: #5, #6 | **42** |
| [V7 focused follow-up](PEER_V7_FOCUSED_REPORT.md) | 0 | **42** |
| [V7 Tanaka follow-up](PEER_V7_TANAKA_REPORT.md) | 1: #24 | **43** |

V6 ran **35 fresh OpenSees trials on 25 specimens**, yielding six passes, 16 scored misses (three diagnostic) and 13 timeouts. The 36 prior passes were carried over. V6 checked Kanda's sources without running a new Kanda geometry model. Kanda #48–50 retain their V4 calibration passes, flagged because NIST gives a **250 × 300 mm** section and the saved models use **250 × 250 mm**. The source check also flags #51's longitudinal yield discrepancy (**338 MPa in NIST versus 374 MPa in PEER**).

The Kanda anchorage and exact cover, remaining scored misses and cases without a score are deferred.

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
.\tools\peer_v7_tanaka.ps1 status
```

Use `peer_v7.ps1 status` for the earlier focused run or `peer_v6.ps1 status` with `review`, `energy`, `targeted` or `ang` for V6. None needs a restart.
