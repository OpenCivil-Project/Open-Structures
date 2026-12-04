# PEER V6: Ang specimens with uneven bar spacing

**Complete, December 3, 2026.** OpenSees ran one fresh trial each on Ang No. 3 and No. 4. Both passed on the first solver rung. The [accepted model index](../validation/V6/v6_ang/results/accepted_index.csv) has **40 carried passes plus 2 new passes, for 42 out of 161 eligible records**. The passes represent 41 distinct measured histories.

| Specimen | V2, equal bar gaps | V4 | V6, revised cage | Full history |
| --- | ---: | --- | ---: | --- |
| Ang No. 3, ID #5 | 5.48% / 3.08% | Blocked in preparation | **5.48% / 4.70%** | 598 samples, 10 closed loops |
| Ang No. 4, ID #6 | 7.26% / 7.13% | Blocked in preparation | **7.18% / 9.44%** | 534 samples, 8 closed loops |

Scores are force error / energy error. Both had to be at most 15%. Both runs matched every measured displacement in order and passed the equilibrium checks. Each replayed the V2 material choices on the revised cage (`Concrete02` and Mander, with `Steel4` for #5 and `Steel02` for #6). V6 used the V4 equivalent half specimen, recorded shear and axial load, positive `CantileverRadau` integration with a 278.304 mm empirical hinge and the 90 second limit per recovery rung. V2 used different integration; #6 also used a shear spring in V2. The score changes reflect the full model revision.

## Section geometry and feature

[NISTIR 5984, printed p. 6](../validation/V6/v6_review/evidence/NISTIR_5984.pdf#page=14) gives a **400 × 400 mm** section, **twelve 16 mm longitudinal bars**, and **120–75–120 mm** gaps in one direction. The modeled layout puts those gaps along local 3 and uses equal 105 mm gaps along local 2, which the drawing does not dimension. The 315 mm corner center span agrees with NIST's 34.5 mm clear cover to the longitudinal bar surface. Accounting for the 12 mm and 10 mm ties gives 22.5 mm and 24.5 mm outside tie cover, respectively; the two PEER records give those values in the opposite order. The models retain the reported close tie pitch and idealize the depicted perimeter and two inner hoops. Mander uses the actual clear longitudinal gaps for arching and uses the directional tie quantities for confinement; the model does not resolve hook bends or the change in spacing away from the hinge region.

Before solving, the runner read back all **12 steel fibers at each of the three OpenSees section stations** for both models and checked the coordinates and areas against the transcribed layout. Recorded geometry is in each selected model's `peer_v3.mechanisms.integration.receipts` block.

To enter uneven spacing in OpenCivil, open **Concrete Reinforcement → Longitudinal bars** on a rectangular column with the OpenSees engine selected. Set the bar counts, then enter the center to center gaps in metres, for example `0.120 0.075 0.120` in **Bar gaps along local 3**. Each list applies to both opposite faces, starting at the negative local end, and must sum to the distance between the corner centers. A blank field uses even spacing. The editor saves the gaps with the model and the section preview uses them.

## Saved results

[Ang #5 model](../validation/V6/v6_ang/results/005/V6_ang_selected.mf) · [Solver receipt](../validation/V6/v6_ang/results/005/attempts/001/outcome.json)  
[Ang #6 model](../validation/V6/v6_ang/results/006/V6_ang_selected.mf) · [Solver receipt](../validation/V6/v6_ang/results/006/attempts/001/outcome.json)  
[Trial scores](../validation/V6/v6_ang/results/trials.csv) · [Trial plan](../validation/V6/v6_ang/trial_plan.json) · [Current status](PEER_CURRENT_STATUS.md)

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
.\tools\peer_v6.ps1 status ang
.\tools\peer_v6.ps1 run ang    # Resume if interrupted; this phase is complete
```
