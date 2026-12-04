# PEER V6: Two targeted trials and Kanda source check

**Complete, December 3, 2026.** OpenSees ran one new trial each on #22 and #95. Both passed: **38 carried passes + 2 new passes = 40 passing records out of 159 eligible**, representing 39 distinct measured histories. The [combined model index](../validation/V6/v6_targeted/results/accepted_index.csv) links to the saved models, results and receipts.

## The two trials

Scores are **force error / energy error**. Both had to be at most 15%. The trials used the previous V6 models with one input change each and retained the same full displacement history, geometry, loads, integration, equilibrium checks and 90 second limit per recovery rung.

| Specimen | V2 archived | V4 selected | Earlier V6 energy fit | New V6 trial |
| --- | --- | --- | --- | --- |
| #22 Tanaka No. 5 | — | 14.67% / 18.42% | 15.09% / 13.21% | Cover peak compression strain 0.002 → 0.0025 on the `Hysteretic` steel fit: **14.87% / 13.16%, pass** |
| #95 Atalay No. 10 | 11.78% / 16.35% | 12.83% / 18.18% | 12.58% / 15.21% | Steel ultimate strain 0.09 → 0.12 on the `ConcreteD` / `ModifiedKentPark` fit: **12.40% / 14.55%, pass** |

- **#22:** The native cover concrete law changed; the confined core and steel commands stayed the same. Force error fell by 0.22 percentage points. The largest loop still had 35.73 kJ modeled against 43.03 kJ measured. All 589 samples and six closed loops were scored on rung 0. [Selected model](../validation/V6/v6_targeted/results/022/V6_targeted_selected.mf) · [Receipt](../validation/V6/v6_targeted/results/022/accepted.json)
- **#95:** The steel law kept its measured yield and ultimate stresses. The longer strain envelope reduced the hardening slope from 8.72 to 7.28 GPa. Loop 18 rose from 4.47 to 4.66 kJ, closer to the measured 5.38 kJ. Overall energy error fell by 0.66 points. This trial finished on rung 0; the starting fit had finished on rung 1. All 1,623 samples and 19 closed loops were scored. [Selected model](../validation/V6/v6_targeted/results/095/V6_targeted_selected.mf) · [Receipt](../validation/V6/v6_targeted/results/095/accepted.json)

These are calibration passes. The strain settings have not been verified by material tests.

## Kanda #48–53: what the sources say

The [NIST specimen drawing and materials table, printed pp. 21–22](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=29) disagree with PEER XML and the OpenCivil models. The section dimensions are the first discrepancy to resolve because they affect the entire family.

| Input | PEER / OpenCivil | NISTIR 5984 |
| --- | --- | --- |
| Gross section | 250 × 250 mm | **250 × 300 mm** for all six; the load arrow is along the 250 mm dimension |
| Longitudinal cage | Eight 12.7 mm bars, 35 mm clear cover in both directions, ratio 1.62% | Eight nominal 13 mm bars; the drawing shows 180 × 250 mm inner dimensions and the table gives a 1.42% steel ratio. Confirm which lines those dimensions refer to before converting them to cover. |
| #51 longitudinal steel | 374 MPa yield, 494 MPa ultimate, same pair as #52 and #53 | **338 MPa yield** for #51; 374 MPa for #52 and #53. The table does not give ultimate stresses. |
| Transverse bars | 5.5 mm at 50 mm | Nominal 6 mm at 50 mm; #51 is described as deformed and the other five as plain. Hook geometry is marked as assumed in the drawing. |
| Axial load and displacement | 184 kN; 750 mm equivalent span, archived displacement applied as supplied | Approximately 183.9 kN (assumed by NIST for #48, #49, #51 and #52), 750 mm half height. NIST [printed p. 3](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=11) says double curvature data are already reported at half the relative displacement of the end beams, with the shear applied at each end. |
| Anchorage | Equivalent cantilever with no explicit bond interface; the selected models use a positive `CantileverRadau` rule with a 153 mm empirical hinge | Different longitudinal bar anchorage in the three specimens of each series. The exact details and slip response are absent from the NIST summary. |

The NIST dimensions are consistent with its tabulated ratios. Eight nominal 13 mm bars give 1.416% steel in a 250 × 300 mm section. At #51's 24.8 MPa concrete strength the axial ratio is 0.099 with that area, matching NIST, versus 0.119 in the square model. A wider section could change both strength and loop areas; the existing models are already too stiff at the first excursion, so the section check should be paired with a review of end rotation and anchorage before attributing the mismatch to a material law.

All six downloaded [University of Washington histories](https://depts.washington.edu/columdat/datarect.htm) match the local PEER files byte for byte. The three pseudo dynamic histories (#51–53) are distinct, with 1,510, 1,106 and 794 samples. The two static IDs #48 and #50 have different labels but the same 934 displacement and force pairs in both archives. They remain two passing records and count as one distinct history. The [NIST plots](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=73) provide a reference; the original digital workbooks would help resolve the duplication.

**Next Kanda check:** Obtain the original paper and rig drawings for #53 first. The NIST citation is to Kanda, Shirai, Adachi and Sato, *Analytical Study on Elasto-Plastic Hysteretic Behaviors of Reinforced Concrete Members*, *Transactions of the Japan Concrete Institute*, vol. 10 (1988), pp. 257–264. [Japan's National Diet Library holds that volume](https://ndlsearch.ndl.go.jp/books/R100000002-I000000144367-i11689480), call number `Z63-B155`; the paper and original coupon sheets were not available in the sources checked. The paper covers #50 and #53 only, so #51's coupon still needs its own source. Once section orientation and covers are confirmed, isolate the geometry change on #53 before testing anchorage. Its existing V6 material trial improved energy error from 44.09% to 21.38%, which gives a useful comparison. A Kanda solver run was outside this round.

## Status and files

[Trial scores](../validation/V6/v6_targeted/results/trials.csv) · [Trial plan](../validation/V6/v6_targeted/trial_plan.json) · [Checkpoint](../validation/V6/v6_targeted/checkpoint.json) · [Kanda history matches](../validation/V6/v6_targeted/kanda_sources.csv)

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
.\tools\peer_v6.ps1 status targeted
.\tools\peer_v6.ps1 run targeted    # Resume if interrupted; this run is complete
```
