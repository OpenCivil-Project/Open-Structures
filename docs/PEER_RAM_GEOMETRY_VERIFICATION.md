# PEER actuator geometry and RD confinement verification

Verified 2026-11-14. Application code, models, parameters, metadata and experimental data were not changed. No structural analysis was run. Arithmetic below uses saved first-two-column force–displacement pairs and the constant axial load in each metadata record.

This supplements [the eligibility review](PEER_ELIGIBILITY_REVIEW.md); it does not change any eligibility counts. The 57-record population is **50 decreases-V / Type IV + 7 increases-V / Type III**, all rectangular. “Both arms” means both fields are present, including zero values. The other 24 decreases-V records have the spiral schema’s absent L-Top field and are outside this numerical population.

**Exact manual transcription and figure geometry**

Source: [PEER Structural Performance Database User’s Manual, Version 1.0, January 2004](../Documentation/performance_database_manual_1-0.pdf), Chapter 3.3, printed pp. 11–14 / PDF pp. 16–19. Figure 3.2(c)/(d) is printed p. 12 / PDF p. 17; Eqs. 3.3–3.7 are printed p. 13 / PDF p. 18. Set \(a=L_{\rm Top}\), \(b=L_{\rm Bottom}\), and keep signed \(\Delta\).

\[
\begin{array}{ll}
\text{Printed Eq. 3.3:}&F_H=F_{\rm Rep}+P\,L_{\rm Top}/\Delta,\\[3pt]
\text{Eq. 3.4:}&\displaystyle\alpha=\tan^{-1}\!\left[\frac{\Delta\left((L+L_{\rm Top})/L\right)}{L+L_{\rm Bottom}+L_{\rm Top}}\right],\\[7pt]
\text{Eq. 3.5:}&P_H=P\sin\alpha,\\[3pt]
\text{Eq. 3.6:}&F_H=F_{\rm Rep}-P_H,\\[3pt]
\text{Eq. 3.7:}&\displaystyle M_{\rm base}=F_H L+P\Delta\frac{L_{\rm Top}+L}{L_{\rm meas}}.
\end{array}
\]

The manual defines \(F_H\) as net horizontal force / column shear, \(L\) as shear span, \(P\) as gravity load, and \(\Delta\) as displacement measured at \(L_{\rm meas}\). Its p. 14 L-Top definition is the separation between lateral-force and gravity-load application elevations, appropriate to Type IV. Figure (c) uses the same label for **fixed upper ram-pin separation**; that is a different geometric role.

Figure 3.2(c), **Type III / increases V**: the upper pin stays fixed above the moving loading point. Its nominal vertical separation is \(a\), horizontal separation is \(\Delta\), and
\[
\beta=\tan^{-1}(\Delta/a).
\]
Thus the component magnitude tends to zero as displacement tends to zero. Printed Eq. 3.3 has the ratio inverted relative to this figure. The figure-derived correction is
\[
F_H=F_{\rm Rep}+P_H,\qquad
P_H=\frac{P\Delta}{\sqrt{a^2+\Delta^2}}
\quad\text{if }P\text{ denotes the ram-force resultant}.
\]
If \(P=P_V\) instead denotes its maintained vertical component, then \(P_H=P_V\tan\beta=P_V\Delta/a\). The small-angle correction is \(P\Delta/a\). These are derived interpretations, **not a claim that the printed manual gives a corrected Eq. 3.3**. The 7 Type III calculations use the resultant/sine version. Their L-Bottom values are zero; Figure (c) does not use L-Bottom. The Type III anchor distance does not add a gravity-load height above the column loading point.

Figure 3.2(d), **Type IV / decreases V**: under the manual’s straight-chord extrapolation, the axial-load point’s horizontal offset is
\[
\delta_{\rm top}=\Delta\frac{L+a}{L}.
\]
The lower ram pin is \(b\) below the column base, so the ram’s nominal vertical pin separation is \(L+a+b\). Consequently,
\[
\tan\alpha=\frac{\delta_{\rm top}}{L+a+b},
\]
which yields printed Eq. 3.4. Its signed horizontal component opposes the lateral actuator and is subtracted in Eq. 3.6.

When measured displacement is at \(L_{\rm meas}\ne L\), the same extrapolation gives \(\delta_{\rm top}=\Delta(L+a)/L_{\rm meas}\). **Eq. 3.4 literally uses L, whereas Eq. 3.7 uses L-Measured.** Figures (c)/(d) explicitly show \(L_{\rm meas}=L\), making the two consistent there. Eight Bayrak records (157–164) have L=1842 mm and L-Measured=1473 mm. The results retain both the printed Eq. 3.4 calculation and the measurement-consistent geometry variant; neither silently replaces the other.

The manual p. 11 says the vertical component “can be approximated as P,” but Eq. 3.5 uses \(P\sin\alpha\). Exact ram-resultant equilibrium would use \(P_V=P\cos\alpha\); maintained vertical-load equilibrium would use \(P_H=P_V\tan\alpha\). The reported results follow the printed sine convention, with that approximation explicit.

**What the moment comparison tests**

The existing campaign builder uses a column of length L-Inflection, prescribes the saved displacement at its top, and applies vertical P at that top. It explicitly performs no L-Measured displacement rescaling: [build_peer_models_v2.py](../validation/peer/build_peer_models_v2.py), lines 392–405 and 446–452. Its usual large-displacement geometry resolves to OpenSees Corotational; P-Delta is another supported transformation. Both campaign builders currently reject ram-force labels. Nothing here represents a rerun or verifies a past ram-labelled simulation.

For that equivalent-column geometry, after resolving the reference to \(F_H\), the vertical-P base-moment benchmark is
\[
M_0=F_HL+P\Delta.
\]
The Type IV Eq. 3.7 **vertical moment-term difference** is
\[
\boxed{\Delta M=M_{3.7}-M_0
=P\Delta\left(\frac{L+a}{L_{\rm meas}}-1\right).}
\]
Its two components are \(P\Delta a/L_{\rm meas}\) from additional load height and \(P\Delta(L/L_{\rm meas}-1)\) from measurement-length mapping. L-Bottom affects the ram angle, but does not independently enter Eq. 3.7’s vertical moment term. For Type III, the actual added-height term is zero; a hypothetical substitution of its anchor distance into Eq. 3.7 is separately labelled **inapplicable** in the CSV.

Under this reduced vertical-P convention, **32 require only comparison-force correction for this issue**: Type III IDs 30–32, 98–101; Type IV IDs 165–174, 187–195, 215–220. Large \(P_H/F_{\rm Rep}\) by itself does not establish a need to change the column simulation: changing the experimental actuator force to net \(F_H\) can make it the correct comparison quantity.

**25 have a further loading/equilibrium or displacement-mapping difference**:

| Cause | Count | IDs | Maximum absolute extra vertical moment |
|---|---:|---|---:|
| Type IV L-Top > 0, L-Measured = L | 17 | 74–87, 102–103, 156 | 21.831 kN·m |
| Type IV L-Measured differs from L | 8 | 157–164 | 77.199 kN·m |

For the first group, a reference-force correction alone leaves the height term absent if the model output is still interpreted as physical column shear. For the second, displacement control/monitor mapping must also be reconciled. Recasting the comparison as a generalized moment-equivalent force could absorb a difference, but that observable would have to be explicitly defined; it would not equal the manual’s net \(F_H\). This classification concerns the ram issue only, not overall specimen eligibility or other physics gaps.

Eq. 3.7 is evaluated **as printed**, not presented as an exact reconstruction of the entire rig. In a literal Fig. 3.2(d) free body where the ram component acts at L+a and the lateral actuator at L,
\[
M=F_{\rm Rep}L-P_H(L+a)+P_V\delta_{\rm top}
=F_HL+P_V\delta_{\rm top}-P_Ha.
\]
The native loading-offset couple \(-P_Ha\) and the \(P_V\simeq P\) convention must be reconciled with the actual rig. The 17 positive-top records have max \(|P_Ha|\) of 0.643–18.366 kN·m under the saved-data geometry. This strengthens the case for reviewing loading geometry before claiming faithful native simulation.

**Numerical results and ratio definitions**

[Full 57-row CSV](PEER_RAM_CORRECTION_57.csv) includes saved-data SHA256 hashes, row counts, maximum displacement and force, angle, force correction, both moment components, and source-row locations. [Compact CSV](PEER_RAM_CORRECTION_57_SUMMARY.csv) contains the principal quantities.

In the full CSV, `max_abs_eq37_extra_moment_vs_current_uDelta_kNm` is the extra vertical moment over the corrected-FH baseline, as defined above; `max_abs_eq37_minus_uncorrected_FRep_current_moment_kNm` compares the resolved moment with `FRep*L+P*Delta`; and `max_abs_resolved_base_moment_minus_FRepL_kNm` compares it with `FRep*L` alone. The last two columns therefore differ by the baseline gravity moment. `literal_eq37_substitution_extra_moment_kNm` and its coefficient are explicitly hypothetical and inapplicable for Type III. All quantities are maximum absolute values over each specimen's available saved path, with kN/mm converted to kN·m by division by 1000.

Because cyclic forces cross zero, \(\max|P_H/V|\) can be enormous or unbounded. The full CSV gives the literal maximum pointwise ratio for both \(V=F_{\rm Rep}\) and \(V=F_H\), including zero-denominator flags. The table below uses the useful amplitude comparison \(R_{\rm Rep}=\max|P_H|/\max|F_{\rm Rep}|\) and \(R_H=\max|P_H|/\max|F_H|\); neither is a pointwise maximum.

Across all 57, \(R_{\rm Rep}\) ranges **0.735%–120.402%**, with the maximum at ID 216. \(R_H\) ranges **0.733%–119.450%**, with the maximum at ID 217. Maximum horizontal ram component is **202.718 kN**, ID 217. Maximum Eq. 3.7 extra vertical moment is **77.199 kN·m**, ID 162; the largest normalization by peak \(|F_{\rm Rep}|L\) is **22.346%**, ID 160. Wight IDs 74–87 have 0.810–1.862 kN·m extra moments (0.992%–2.140% of peak \(|F_{\rm Rep}|L\)); Azizinamini IDs 102/103 have 21.831/18.783 kN·m; Nosho ID 156 has 4.333 kN·m.

These are **available-data maxima**, not extrapolated maxima. IDs 165, 169, 170 and 171 have incomplete saved sources: 1932/1935, 9435/9441, 9438/9441 and 9438/9441 numeric/declared pairs respectively. No rows were invented, no FD files refetched, and no variable axial-load history was inferred. The saved files in this 57-record set contain only displacement and lateral-force columns.

**Original-report units: partial confirmation, with an unresolved arm provenance**

The scrape’s L-Top/L-Bottom lines carry no unit declarations. Interpreting the rectangular arm values as millimetres is the explicit assumption for the 57-record arithmetic; **the exact stored arms were not independently verified for all 57**. The original-report request produced the following evidence:

| Specimen | Scraped arms | Primary source and precise evidence | Verification result |
|---|---|---|---|
| ID 30, Ohno/Nishioka L1, increases V | (3000, 0), units unstated | [Original report](https://www.jstage.jst.go.jp/article/jscej1984/1984/350/1984_350_23/_pdf), Fig. 2, printed p. 139s / PDF p. 3. Drawing has 1600 at the lateral loading height; adjacent prose calls it “160 cm”. Thus drawing dimensions are mm. It also gives 3300 from the support-frame reference to column top and 300 from column top to the lateral loading plane. | Original geometry is on a mm scale, but **3000 was not traced to an explicit pin-to-pin dimension**. Do not identify 3300−300 as that distance: the dimension endpoints do not establish it. Type III L-Bottom is unused by Fig. 3.2(c); the original source does not independently certify the database zero field. |
| ID 369, Lehman 415, decreases V | (absent, 450), units unstated | [Original report, PEER 1998/01](https://apps.peer.berkeley.edu/publications/peer_reports/reports_1998/9801.pdf), Fig. B.2, printed p. 198 / PDF p. 218; Fig. B.4 p. 199 / PDF p. 219. Floor→column base 24 in; floor→lower ram pivot 6.25 in. Therefore bottom offset 17.75 in = **450.85 mm**. Upper pivot is 7 in = **177.8 mm** above the lateral actuator. Between-pivot dimension 120.75 in closes with column height 96 in: 96+7+17.75=120.75. | **Bottom-arm mm scale confirmed**, consistent with nominal scraped 450, with undocumented 0.85 mm rounding difference. Physical upper arm exists but its metadata field is absent. Do not set it to zero. This specimen is outside the 57 both-field population. |

[Detailed decreases-V source check](PEER_DECREASES_ARM_SOURCE_CHECK.md) records the dimensions, endpoints and source hashes. Downloaded originals and inspected figures are retained privately in `.agent/peer_source_units`.

The [original Bett PMFSEL 85-3 report](https://fsel.engr.utexas.edu/pdfs/85-3.pdf), Chapter 3 printed pp. 33–36 / PDF pp. 44–47, and [original Umehara/Jirsa PMFSEL 82-3 report](https://fsel.engr.utexas.edu/pdfs/82-3.pdf), Chapter 3 printed pp. 31–41 / PDF pp. 52–62, describe the fixed upper ram and loading head but do not dimension the axial pin separation in the inspected loading-system drawings. Neither verifies the stored 1683 arm. The tempting 66.25 in ×25.4 =1682.75 mm conversion is **numerical inference**, not a located report dimension.

Bayrak/Sheikh’s [original WCEE 1996 paper](https://www.iitk.ac.in/nicee/wcee/article/11_463.PDF), p. 3 Fig. 1, and Bayrak’s [1999 primary thesis](https://utoronto.scholaris.ca/items/2765ffba-6d3e-4310-bd41-c1ee4c1fbb54), printed p. 91 / PDF p. 115 Fig. 4.8, use metres for the loading frame and mm for specimens. The 1.04+2.01=3.05 m frame distances match 1842+1208=3050 mm numerically, but the reduction to PEER’s equivalent-cantilever arm has not been established. An exact 1208 pin/column-base offset was not found. Wight/Sozen’s primary endpoint returned 403; Nosho’s original SGEM 96-2 report was not located; Mo/Wang and Legeron/Paultre primary articles required restricted access/sign-in. Those arm values remain assumptions in the arithmetic.

**The requested full original-report confirmation for one specimen of each label remains unresolved.** The strongest result is one confirmed decreases-V bottom-arm scale and one increases-V drawing-unit check; these must not be overstated as confirmation of both metadata fields.

Force provenance also needs attention before applying a correction automatically. Ohno/Nishioka printed p. 140s / PDF p. 4 states: “The deviation of axial and horizontal load from true values, which was due to increasing horizontal displacement in column, was modified automatically by computer program.” Bayrak/Sheikh p. 3 says the presented shear and secondary moments were derived from the measured deflected shape. Whether the uploaded PEER FD files retain raw actuator force or a previously resolved force has not been traced back to raw channels. The label-based numerical corrections are therefore **benchmarks under the PEER label**, not authorization to alter curves or apply a second correction.


| ID | Specimen | Type | max PH (kN) | RRep (%) | RH (%) | extra vertical moment (kN?m) | Further mapping |
|---:|---|:---:|---:|---:|---:|---:|---|
| 30 | Ohno and Nishioka 1984, L1 | III | 3.473 | 2.870 | 2.800 | 0.000 | force comparison only* |
| 31 | Ohno and Nishioka 1984, L2 | III | 4.149 | 3.817 | 3.733 | 0.000 | force comparison only* |
| 32 | Ohno and Nishioka 1984, L3 | III | 3.160 | 2.868 | 2.813 | 0.000 | force comparison only* |
| 74 | Wight and Sozen 1973, No. 40.033a(East) | IV | 5.448 | 5.481 | 5.689 | 1.044 | load height |
| 75 | Wight and Sozen 1973, No. 40.033a(West) | IV | 5.464 | 5.393 | 5.605 | 1.047 | load height |
| 76 | Wight and Sozen 1973, No. 40.048(East) | IV | 6.898 | 6.595 | 6.852 | 1.322 | load height |
| 77 | Wight and Sozen 1973, No. 40.048(West) | IV | 7.893 | 8.015 | 8.336 | 1.513 | load height |
| 78 | Wight and Sozen 1973, No. 40.033(East) | IV | 7.592 | 8.057 | 8.381 | 1.455 | load height |
| 79 | Wight and Sozen 1973, No. 40.033(West) | IV | 7.887 | 7.519 | 7.792 | 1.512 | load height |
| 80 | Wight and Sozen 1973, No. 25.033(East) | IV | 4.419 | 5.028 | 5.212 | 0.847 | load height |
| 81 | Wight and Sozen 1973, No. 25.033(West) | IV | 4.230 | 4.535 | 4.678 | 0.810 | load height |
| 82 | Wight and Sozen 1973, No. 40.067(East) | IV | 9.674 | 9.527 | 10.493 | 1.855 | load height |
| 83 | Wight and Sozen 1973, No. 40.067(West) | IV | 9.712 | 9.774 | 10.597 | 1.862 | load height |
| 84 | Wight and Sozen 1973, No. 40.147(East) | IV | 8.325 | 6.951 | 7.463 | 1.596 | load height |
| 85 | Wight and Sozen 1973, No. 40.147(West) | IV | 8.791 | 7.297 | 7.842 | 1.685 | load height |
| 86 | Wight and Sozen 1973, No. 40.092(East) | IV | 8.408 | 6.938 | 7.451 | 1.612 | load height |
| 87 | Wight and Sozen 1973, No. 40.092(West) | IV | 8.663 | 7.157 | 7.659 | 1.661 | load height |
| 98 | Umehara and Jirsa 1982, CUS | III | 4.850 | 1.503 | 1.496 | 0.000 | force comparison only* |
| 99 | Umehara and Jirsa 1982, CUW | III | 4.536 | 1.724 | 1.711 | 0.000 | force comparison only* |
| 100 | Umehara and Jirsa 1982, 2CUS | III | 6.767 | 1.653 | 1.642 | 0.000 | force comparison only* |
| 101 | Bett et al. 1985 , No. 1-1 | III | 1.570 | 0.735 | 0.733 | 0.000 | force comparison only* |
| 102 | Azizinamini et al. 1988, NC-2 | IV | 72.307 | 15.491 | 16.338 | 21.831 | load height |
| 103 | Azizinamini et al. 1988, NC-4 | IV | 62.249 | 12.723 | 13.418 | 18.783 | load height |
| 156 | Nosho et al. 1996, No. 1 | IV | 16.291 | 24.775 | 30.970 | 4.333 | load height |
| 157 | Bayrak and Sheikh 1996, ES-1HT | IV | 40.642 | 27.593 | 29.440 | 31.055 | L-Measured |
| 158 | Bayrak and Sheikh 1996, AS-2HT | IV | 78.431 | 52.542 | 54.964 | 59.957 | L-Measured |
| 159 | Bayrak and Sheikh 1996, AS-3HT | IV | 56.418 | 38.170 | 40.868 | 43.113 | L-Measured |
| 160 | Bayrak and Sheikh 1996, AS-4HT | IV | 79.510 | 53.856 | 61.299 | 60.767 | L-Measured |
| 161 | Bayrak and Sheikh 1996, AS-5HT | IV | 41.578 | 20.848 | 21.685 | 31.770 | L-Measured |
| 162 | Bayrak and Sheikh 1996, AS-6HT | IV | 101.012 | 51.390 | 54.927 | 77.199 | L-Measured |
| 163 | Bayrak and Sheikh 1996, AS-7HT | IV | 60.648 | 35.276 | 38.060 | 46.343 | L-Measured |
| 164 | Bayrak and Sheikh 1996, ES-8HT | IV | 43.535 | 24.462 | 26.061 | 33.265 | L-Measured |
| 165 | Saatcioglu and Grira 1999, BG-1 | IV | 53.604 | 27.540 | 31.663 | 0.000 | force comparison only* |
| 166 | Saatcioglu and Grira 1999, BG-2 | IV | 94.133 | 49.255 | 56.033 | 0.000 | force comparison only* |
| 167 | Saatcioglu and Grira 1999, BG-3 | IV | 58.713 | 35.737 | 39.569 | 0.000 | force comparison only* |
| 168 | Saatcioglu and Grira 1999, BG-4 | IV | 101.581 | 49.138 | 55.789 | 0.000 | force comparison only* |
| 169 | Saatcioglu and Grira 1999, BG-5 | IV | 136.445 | 57.488 | 66.305 | 0.000 | force comparison only* |
| 170 | Saatcioglu and Grira 1999, BG-6 | IV | 134.813 | 60.876 | 71.642 | 0.000 | force comparison only* |
| 171 | Saatcioglu and Grira 1999, BG-7 | IV | 136.445 | 63.327 | 72.260 | 0.000 | force comparison only* |
| 172 | Saatcioglu and Grira 1999, BG-8 | IV | 68.759 | 34.641 | 38.243 | 0.000 | force comparison only* |
| 173 | Saatcioglu and Grira 1999, BG-9 | IV | 137.590 | 62.732 | 71.519 | 0.000 | force comparison only* |
| 174 | Saatcioglu and Grira 1999, BG-10 | IV | 137.590 | 57.818 | 66.854 | 0.000 | force comparison only* |
| 187 | Mo and Wang 2000,C1-1 | IV | 20.894 | 8.358 | 8.596 | 0.000 | force comparison only* |
| 188 | Mo and Wang 2000,C1-2 | IV | 32.195 | 12.032 | 12.491 | 0.000 | force comparison only* |
| 189 | Mo and Wang 2000,C1-3 | IV | 45.153 | 14.790 | 15.508 | 0.000 | force comparison only* |
| 190 | Mo and Wang 2000,C2-1 | IV | 23.077 | 9.303 | 9.594 | 0.000 | force comparison only* |
| 191 | Mo and Wang 2000,C2-2 | IV | 36.602 | 12.814 | 13.320 | 0.000 | force comparison only* |
| 192 | Mo and Wang 2000,C2-3 | IV | 46.864 | 15.127 | 15.934 | 0.000 | force comparison only* |
| 193 | Mo and Wang 2000,C3-1 | IV | 21.873 | 8.665 | 8.951 | 0.000 | force comparison only* |
| 194 | Mo and Wang 2000,C3-2 | IV | 34.609 | 12.252 | 12.728 | 0.000 | force comparison only* |
| 195 | Mo and Wang 2000,C3-3 | IV | 49.391 | 16.315 | 17.258 | 0.000 | force comparison only* |
| 215 | Paultre and Legeron, 2000, No. 1006015 | IV | 101.667 | 82.669 | 93.273 | 0.000 | force comparison only* |
| 216 | Paultre and Legeron, 2000, No. 1006025 | IV | 192.366 | 120.402 | 112.354 | 0.000 | force comparison only* |
| 217 | Paultre and Legeron, 2000, No. 1006040 | IV | 202.718 | 103.958 | 119.450 | 0.000 | force comparison only* |
| 218 | Paultre and Legeron, 2000, No. 10013015 | IV | 58.538 | 52.294 | 60.126 | 0.000 | force comparison only* |
| 219 | Paultre and Legeron, 2000, No. 10013025 | IV | 91.967 | 54.820 | 65.620 | 0.000 | force comparison only* |
| 220 | Paultre and Legeron, 2000, No. 10013040 | IV | 69.539 | 37.589 | 46.483 | 0.000 | force comparison only* |

*Conditional on the reduced vertical-P convention and correct source-force provenance. The table PH uses printed Eq. 3.4 for IV and figure-derived sine geometry for III. For IDs 157?164, measurement-consistent PH maxima are 50.821, 98.049, 70.546, 99.412, 51.993, 126.297, 75.837 and 54.440 kN respectively (approximately 25% larger); these are retained in separate CSV columns.*

**The ten decreases-V records with (0,0) arms**

IDs 165–174, Saatcioglu and Grira BG-1–BG-10, all have L=L-Measured=1645 mm. Substitution into Eq. 3.4 gives
\[
\boxed{\alpha=\tan^{-1}(\Delta/L),\qquad
P_H=P\frac{\Delta}{\sqrt{L^2+\Delta^2}},\qquad
F_H=F_{\rm Rep}-P_H.}
\]
Neither the angle nor force correction is zero, except at zero displacement. The ram spans the column height even when both offsets are zero. Their available-data maximum angles are 1.724°–4.103°, max \(|P_H|\) is 53.604–137.590 kN, and \(R_{\rm Rep}\) is 27.540%–63.327%.

| ID | Specimen | max angle (deg) | max PH (kN) | RRep (%) | residual vs FRep L (kN?m) |
|---:|---|---:|---:|---:|---:|
| 165 | Saatcioglu and Grira 1999, BG-1 | 1.724 | 53.604 | 27.540 | 0.0399 |
| 166 | Saatcioglu and Grira 1999, BG-2 | 3.028 | 94.133 | 49.255 | 0.2165 |
| 167 | Saatcioglu and Grira 1999, BG-3 | 4.051 | 58.713 | 35.737 | 0.2420 |
| 168 | Saatcioglu and Grira 1999, BG-4 | 3.028 | 101.581 | 49.138 | 0.2336 |
| 169 | Saatcioglu and Grira 1999, BG-5 | 4.069 | 136.445 | 57.488 | 0.5671 |
| 170 | Saatcioglu and Grira 1999, BG-6 | 4.069 | 134.813 | 60.876 | 0.5604 |
| 171 | Saatcioglu and Grira 1999, BG-7 | 4.069 | 136.445 | 63.327 | 0.5671 |
| 172 | Saatcioglu and Grira 1999, BG-8 | 4.103 | 68.759 | 34.641 | 0.2906 |
| 173 | Saatcioglu and Grira 1999, BG-9 | 4.103 | 137.590 | 62.732 | 0.5816 |
| 174 | Saatcioglu and Grira 1999, BG-10 | 4.103 | 137.590 | 57.818 | 0.5816 |

Their extra Eq. 3.7 vertical term relative to \(F_HL+P\Delta\) is exactly zero. Relative to raw actuator moment \(F_{\rm Rep}L\), the sine convention gives
\[
M_{3.7}-F_{\rm Rep}L
=P\Delta\left(1-\frac{L}{\sqrt{L^2+\Delta^2}}\right).
\]
Its maxima are only 0.0399–0.5816 kN·m. If P denotes the maintained vertical component and the horizontal component is instead \(P\Delta/L\), that cancellation is exact. Thus zero extra vertical moment does not imply zero shear correction.

**RD confinement effectiveness and fractional legs**

Detailed source trace: [RD confinement verification](PEER_RD_CONFINEMENT_VERIFICATION.md). The PEER mapper maps “Rectangular and diagonal ties” broadly to rectangular confinement; the current campaign importer rejects the 3.4 leg values before construction. Mander separately int-casts leg counts. Do not infer that those rejected specimens were historically analysed with a truncated count.

For ordinary rectangular Mander confinement,
\[
\rho_x=\frac{n_xA_t}{s d_c},\quad
\rho_y=\frac{n_yA_t}{s b_c},\quad
f_{l,i}=k_e\rho_i f_{yh},
\]
\[
k_e=\operatorname{clip}_{[0,1]}\!
\left[
\frac{\left(1-\sum w_i^2/(6b_cd_c)\right)
\left(1-s'/(2b_c)\right)\left(1-s'/(2d_c)\right)}
{1-\rho_{\rm long}}
\right],\qquad s'=\max(s-d_t,0).
\]
The source clamps the denominator at \(10^{-6}\). Current support-gap estimates use the count-derived stations and transverse diameter as a gap surrogate. **There is no RD-specific effectiveness branch.** The same integer counts currently control directional steel quantity and horizontal arching/support-gap estimates; Mander does not use explicit tie paths.

A real-valued equivalent would enter **directional steel quantity** \(\rho_x,\rho_y\), separated from physical integer support stations/coordinates used for effectiveness. For an actual outer square plus midface diamond, the existing directional path-volume convention gives \(n_{\rm eff}=2+\sqrt2=3.4142\), consistent with reported 3.4. That is not 3.4 physical supports. Merely accepting float values in the current shared count would not faithfully represent the topology.

The existing independent MKP/SR paths already sum actual closed segments:
\[
\rho_x=\frac{A_t\sum(dx_k^2/\ell_k)}{sA_c},\qquad
\rho_y=\frac{A_t\sum(dy_k^2/\ell_k)}{sA_c}.
\]
Diagonal paths therefore naturally yield fractional steel equivalents. MKP uses steel volume; SR separately uses actual unsupported support gaps for effectiveness. The nonlinear shear derivation also int-casts the shared counts, so a confinement equivalent must not silently substitute for a physical shear-leg convention.

**Verification performed**

Read manual printed pp. 11–14 and the two force-case figures; checked current importer/scaffold, geometric transformation and confinement sources; independently recomputed the 57 force/angle/moment quantities from saved FD pairs. Seven Type III combined moment entries in this report CSV were corrected to exclude the inapplicable Type IV anchor-height substitution. All 416 metadata hashes and 57 FD hashes matched the previous audited snapshot. No application imports, model generation, solver calls, simulations, parameter edits, dependency installation or test runs were used for this verification.

