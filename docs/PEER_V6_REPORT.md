# PEER V6: Near and large misses

The [V6 energy follow-up](PEER_V6_ENERGY_REPORT.md) added #88. The [targeted trials](PEER_V6_TARGETED_REPORT.md) added #22 and #95, bringing the current total to 40 passing records representing 39 distinct measured histories.

**Complete, December 3, 2026.** This review copied **31 V4 passes and five V5 passes** with their winning models, results and source files. It did not solve those models again. It ran **17 fresh trials on 13 specimens**: one pass, eight scored misses and eight timeouts. The total at the end of this review was **37 passing records representing 36 distinct measured histories**. Kanda #48 and #50 have the same displacement and force pairs. V4 and V5 remain intact.

| V6 review group | Eligible records | Work completed |
| --- | ---: | --- |
| Carried passes | 36 | Copied and checked against original file hashes |
| Near misses | 3 | Audited and reran all three; #207 passed |
| Large misses | 32 | Audited all 32; reran 10 to test specific explanations |
| Middle misses | 27 | Deferred, including Sakai B5 #70 at 18.07% force / 12.88% energy in V5 |
| Energy only misses | 10 | Deferred, including Atalay and Penzien #88 |
| No score | 51 | Deferred with the existing V4 attempt statuses |
| **Total** | **159** | Eligible records from the 298 records PEER labels Flexure |

The starting point was the saved V4/V5 attempt with the smallest larger error. For this review a near miss had both errors at most 18%; a large miss had at least one error above 50%. Records whose latest selected fit missed only energy were deferred first. The pass rule stayed at **15% or less for each error**, with full chronological history, verified equilibrium and **90 seconds per recovery rung**. Force error measures the sample-by-sample fit; energy error measures how closely the area of each closed loop matches. A curve can get one right and still miss the other.

[Measured and modeled curves](../validation/V6/v6_review/force_displacement.png) · [All 159 records](../validation/V6/v6_review/results/cohort.csv) · [Carried models and receipts](../validation/V6/v6_review/results/carried.csv) · [Deferred records](../validation/V6/v6_review/results/deferred.csv)

## What ran

Cells show **force error / energy error**. V2 values are the archived scores where available. V4 is the closest saved V4 attempt, which can differ from the V4 selected fit. A timeout has no new score. The sensitivity probes use unmeasured assumptions or different integration and cannot add a pass.

| ID and specimen | V2 | V4 closest | V6 trials in order |
| --- | --- | --- | --- |
| 207 Thomsen and Wallace C2 | — | 15.29% / 14.62% | Add `SaatciogluRazvi`: **14.84% / 14.69%, pass** |
| 24 Tanaka No. 7 | — | 16.25% / 5.72% | Peak concrete strain 0.0025: 16.04% / 5.33%; `Hysteretic` steel on the V4 starting fit: 18.82% / 29.14% |
| 405 Kowalsky and Moyer No. 3 | — | 17.06% / 7.71% | `Steel02`, then `Steel02` with `SaatciogluRazvi`: both timed out on rung 0 |
| 124 Galeota AB4 | 36.37% / 159.66% | 33.79% / 142.33% | 20 mm coupon inputs: 20.10% / 117.12%; add the paper's concrete parameters: 19.03% / 109.33% (sensitivity) |
| 111 Galeota AA3 | 42.49% / 54.01% | 48.87% / 51.41% | 10 mm coupon inputs: 44.35% / 78.59% |
| 126 Galeota BB1 in PEER, BB2 in the history file | 48.13% / 37.85% | 50.55% / 44.31% | 20 mm coupon inputs: 32.28% / 55.51% |
| 310 NIST N3 | — | 35.75% / 162.52% | Model bar coupon inputs, then those inputs with the reported concrete modulus: both timed out on rung 0 |
| 313 NIST N6 | — | 33.65% / 112.33% | Model bar coupon inputs: timed out on rung 0 |
| 153 Sugano UC20H | — | 72.32% / 81.83% | Reduce the derived concrete modulus from 118 to 51.1 GPa (sensitivity): invalid equilibrium on rung 0, timeout on rung 1 |
| 175 Matamoros C10-05N | — | 27.89% / 84.38% | Five to three Lobatto points (sensitivity): 22.12% / 68.67% |
| 181 Matamoros C5-00N | — | 47.37% / 97.89% | Five to three Lobatto points (sensitivity): 53.04% / 214.38% |
| 298 Wong No. 3 | — | 27.54% / 129.23% | Dhakal–Maekawa bar buckling with an assumed unsupported length of one spiral pitch (sensitivity): invalid equilibrium on rung 0, timeout on rung 1 |
| 377 Sritharan IC1 | 25.72% / 70.62% | 33.41% / 133.50% | Replay V2's `Concrete07`, `SaatciogluRazvi` and `Steel02` laws on the V4 model: timed out on rung 0 |

The #207 result is a calibration gain. V4 tried the confinement law separately and missed; adding it to attempt 60 changed the confined core but kept the section and longitudinal steel. V6 matched all 800 samples and 22 measured loops. Force improved by 0.45 percentage points and energy error rose by 0.07. Its early stiffness still overshoots the test. See the [selected model](../validation/V6/v6_review/results/207/V6_selected.mf) and [acceptance receipt](../validation/V6/v6_review/results/207/accepted.json).

## What the audit found

All 35 audited V4 starting models matched the checked PEER fields and history: section sizes, covers, bar counts and diameters, modeled bar locations implied by those fields, reported strengths, axial loads, and force conversion. This checks the transfer from PEER into OpenSees. The original test papers exposed inputs missing from PEER and details the equivalent cantilever idealizes. In 33 of the 35 V4 curves, the first excursion secant was higher than measured; NIST N3 and N6 were the exceptions. The wide range of loop errors and the opposite response to the integration change argue against one stiffness correction for the whole set.

| Family | What the evidence says and where to look next |
| --- | --- |
| **Tanaka #24; Kowalsky and Moyer #405** | [NISTIR 5984, p. 11](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=19) confirms No. 7 was a 1.65 m true cantilever. The best V6 trial was still too stiff early (131 vs. 90 kN/mm) and reached about ±514 kN against −617/+588 kN measured. Check support compliance, strain penetration and the documented late bar buckling and tie fracture. #405's V4 model was nearly symmetric (−148/+147 kN) where the test was not (−112/+180 kN); both V6 steel variants timed out. Trace the reversal and check the original octagonal cage and loading protocol before choosing another law. |
| **Galeota** (8 large misses) | [WCEE paper 1390, Figs. 1–3 and Table 2](../validation/V6/v6_review/evidence/Galeota_1996_WCEE.pdf) replaced the guess about missing steel with diameter-specific coupon inputs. Peak strength and force fit improved in several cases, but loop areas improved only in AB4. For AB4, the monitored closed loop was 2.61 kJ measured, 6.33 in V4 and 5.67 with the coupon inputs. The second AB4 trial set the stored modulus to 40 GPa and peak strain to 0.0022; `Concrete01` takes no independent compression modulus. The native change was the peak strain, so the trial did not independently test 40 GPa. The original paper depicts a symmetric, pinned rig with a central stub and allows for bar slip there. It also lists longitudinal ratios of 1%/4% where PEER gives 1.51%/6.03%; reconcile the ratio definition and bar count with the drawings. The #125/#126 files identify BB1/BB2 while the catalog says BB/BB1. Preserve the IDs and confirm the mapping before replacing geometry. |
| **Matamoros** (10) | The unequal covers reach the native steel coordinates. #175 improved on the same solver rung with fewer integration points. For #181 the predicted closed area changed from **0.81 to 59.78 kJ** against **19.02 kJ** measured, and the successful recovery rung changed from 3 to 1. This reveals strong numerical sensitivity. Check the postpeak section response and how the integration represents where yielding concentrates. Keep the paired covers and use a repeatable station and step study before adopting a rule for the series. |
| **NIST N2/N3/N5/N6** (4) | [BSS 166, Tables 4.1–4.2](../validation/V6/v6_review/evidence/NIST2.pdf) supplies strengths, modulus and strain points missing from the PEER longitudinal steel record. V6 used those points with `ReinforcingSteel`; the native hardening shape is an approximation. All three trials on N3/N6 timed out. The saved V4 N3 peaks were close, but cycle 18 measured **1.27 kJ** versus **8.18 kJ** in V4. Both N3 and N6 records document bar and spiral fracture. Check whether the model can reproduce the loss of confinement and strength before extrapolating the coupon change. |
| **Sugano #153; Wong #298** (2) | The [Sugano rig drawing and observations](../validation/V6/v6_review/evidence/Sugano_1996_WCEE.pdf#page=2) show a 900 mm clear length, midheight inflection, parallel stubs and tie fracture. The 450 mm equivalent span is consistent with that rig. V4 used a derived 118 GPa modulus and a confined peak of 217 MPa from its tie model. It predicted about 1.25 MN maximum force versus 0.39 MN measured; the lower modulus probe was inconclusive. Check the confinement rule and stub behavior together with fracture. Wong reached about the right peak force and overpredicted loop energy. The buckling option reached OpenSees, but that trial earned no score. Investigate spiral restraint and confirm the direction history before changing the model. |
| **Sritharan #377** (1) | The last three measured loops lost area (50.76 → 41.50 → 32.17 kJ), while V4 stayed around 142 kJ each. Replaying the V2 laws timed out. The primary reference concerns a column to cap beam connection. Reconstruct that connection and check the measured degradation before further material trials. |
| **Arakawa #333, #337, #338; Lim #303, #304** (5) | These V4 curves generally reach similar peak forces but dissipate too much. #333 has zero axial load, so its 176.8% energy error cannot come from the P–Δ force correction. Check the original hoop paths, support conditions and coupons. No new runs for these five. |
| **Takemura #250; Hamilton #413** (2) | #250's V4 model gave almost no force on much of the later history. Find the onset of the loss of resistance before trying parameters. #413's sole counted loop is **0.0069 J** and covers **0.15%** of displacement travel; its large pulse is outside that loop. Its **18.99% force error** independently misses. Keep the existing scoring rule and flag this protocol when interpreting the energy number. Neither was rerun. |

The remaining 22 large misses have input and cycle audits but no fresh score. Extend a change to sibling specimens after the original test details support it and a representative case completes. The first source correction to pursue is Galeota's specimen mapping, bar layout and stub interface. For NIST and Sugano, start with the reported damage and confinement geometry. Keep the no score and middle groups on the [deferred list](../validation/V6/v6_review/results/deferred.csv).

## Results and PowerShell

[Trial table](../validation/V6/v6_review/results/trials.csv) · [Input audit](../validation/V6/v6_review/model_audit.csv) · [Loop by loop audit](../validation/V6/v6_review/cycle_audit.csv) · [Trial plan and source hashes](../validation/V6/v6_review/trial_plan.json) · [Checkpoint](../validation/V6/v6_review/checkpoint.json)

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
.\tools\peer_v6.ps1 status
.\tools\peer_v6.ps1 run       # Resume only if interrupted
```

The completed run needs no resume. One controller interruption occurred when Windows held a scratch log after the solver had saved a timeout. V6 preserved that timeout and continued with the same plan. Confirmed scores have full history and equilibrium receipts; the timeouts did not enter the pass count.
