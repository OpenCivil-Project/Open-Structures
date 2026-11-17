# Sakai et al. 1990, B7: reference correction and collapse investigation

2026-11-14. No material, section, element or analysis parameter was changed.
The implemented feature changes only the derived reference curve for comparison.
Physical units below state the reported quantities; the editor honors its selected
units and does not hardcode specimen values or display units.

**1. Reference correction**

Reference Curves → Import/Modify now has an optional switch next to the reference
force inputs. It is visible only for the exact P-D label `Feff provided`.
The reference stores `p_delta_label`, `axial_load_N`, `Lmeas_m`, raw arm values,
the explicitly chosen arm unit and configuration, plus correction switch states.
The general `peer_validation` block also round-trips unchanged and is never
applied to analysis. Units/sign/scale conversion occurs
before the signed row-by-row correction `FH = Feff − P·Δ/Lmeas`. Raw columns remain
unchanged; analysis forces remain unchanged. Modify, undo/redo and project save/load
preserve the settings without compounding the correction.

B7's linked record supplies P = 2176 kN and Lmeas = 500 mm, so P/Lmeas =
4.352 kN/mm. These values are read from the record, not embedded in the feature.

| Reference metric | Correction off: Feff | Correction on: FH |
|---|---:|---:|
| Peak positive force, kN | 363.010 | 351.564 |
| Peak negative force, kN | −405.080 | −387.411 |
| Dissipated energy, dialog filtered closed cycles, J | 4765.154 | 4765.154 |
| Dialog filtered cycle-work total including final open push, J | 6876.164 | 6452.709 |
| Full-history signed path work including final open push, J | 6901.904 | 6478.449 |
| First closed approximately ±5 mm cycle secant stiffness, kN/mm | 60.587 | 56.235 |
| Second closed approximately ±5 mm cycle secant stiffness, kN/mm | 52.176 | 47.824 |

The conservative PΔ correction has zero net work around a closed cycle, so closed
cycle dissipation is unchanged. Secant stiffness drops by P/Lmeas. Open terminal
work changes and is not counted as closed-cycle dissipation.
The dialog's cycle table applies its default minimum-amplitude filter, excluding
25.740 J of initial small-amplitude work from the displayed total. The two total
rows distinguish that displayed sum from integration of every recorded pair.

Verification: 29 focused unit/UI/persistence tests passed. A temporary B7
save/reload preserved all analysis inputs against baseline serialization and left
the original model unchanged. The editor was visually inspected offscreen.

**2. Actual displayed run and section localization**

The matching saved run used **forceBeamColumn with three-point Lobatto**, not
HingeRadau. Its Cyclic case used **Large Displacements / Corotational**, including
P-Δ, after the constant axial preload. Bar slip and shear springs were active.
All 1449 recorded steps were accepted/converged; that establishes numerical
equilibrium, not physically valid material strains.

The integration positions are 0, 250 and 500 mm, with weights 83.333, 333.333 and
83.333 mm. An assigned HingeRadau hinge length is inactive for Lobatto. The bottom
83.333 mm integration weight governs the localized end response in this run.

| Step | Control displacement, mm | Integration point | Axial strain ε0 | Curvature κz, 1/m | Curvature κy, 1/m |
|---|---:|---|---:|---:|---:|
| 1243 | 6.004773 | Bottom | −0.007342398 | −0.114942 | −1.010097e−13 |
| 1244 | 6.007699 | Bottom | −0.8080699 | −0.1478945 | −8.177133e−13 |
| 1243 | 6.004773 | Middle | −0.0003979748 | −0.00120123 | 8.814053e−16 |
| 1244 | 6.007699 | Middle | −0.0003982276 | −0.0000415114 | −2.963297e−13 |
| 1243 | 6.004773 | Top | −0.0003536706 | 1.053836e−8 | 1.732012e−15 |
| 1244 | 6.007699 | Top | −0.0003539235 | 5.002089e−10 | −6.52955e−13 |

At step 1244 the extreme core strain is −0.820164343: axial strain contributes
−0.8080699 and bending approximately −0.0120944. About **98.5% of its magnitude
is axial**. The other two points retain small strains. This is axial runaway
localized at the bottom point, consistent with the suspected post-crushing
equilibrium search.

**3. Concrete cutoff and longitudinal-bar equilibrium**

The core uses Concrete04. Its compression stress becomes **zero beyond εcu**;
there is no residual compression plateau. At step 1244 the unchanged-parameter
diagnostic replay recovered zero stress in every core and cover concrete fiber.
The four longitudinal bars then carried approximately **2176.106 kN** in
compression. Their roughly 1.9 GPa stresses follow the unbounded Steel02
strain-hardening branch and are not physically credible bar capacities.

| Bar | Section coordinates (y,z), mm | Strain at 1243 | Stress at 1243, MPa | Strain at 1244 | Stress at 1244, MPa |
|---|---|---:|---:|---:|---:|
| 1 | (−80,−80) | −0.016537762 | −357.324 | −0.819901420 | −1941.950 |
| 2 | (−80,+80) | −0.016537762 | −357.324 | −0.819901420 | −1941.950 |
| 3 | (+80,−80) | +0.001852966 | +285.387 | −0.796238305 | −1895.590 |
| 4 | (+80,+80) | +0.001852966 | +285.387 | −0.796238305 | −1895.590 |

Steel02 uses fy = 339 MPa, Es = 200 GPa and
**b = 0.009795594813430723**. Its chosen fu = 512 MPa and εsu = 0.09 determine b;
they are not active stress or strain cutoffs. `os_rupture=false`, so no MinMax
strain wrapper or fracture limit was active. Four nominal D19 bars provide only
approximately 384.5 kN at yield. Numerical equilibrium after concrete loss is
therefore achieved by unlimited bar hardening at excessive compression strain.

These individual bar stresses came from the earlier in-memory diagnostic replay
with unchanged parameters. Its displacement history matched the saved history
within 3.47e−18 m and base forces within 0.000119 N; no specimen/model/results
were overwritten. Section and drift values above/below come directly from the
saved result. No further solve was run to compile this report.

**4. Actual core inputs**

| Quantity | Actual value and source |
|---|---|
| Confinement model | Mander |
| Unconfined fc | 99.5 MPa, PEER measurement |
| Confined f′cc | 113.94094562993592 MPa |
| Core peak strain εcc | −0.0034513513195915495 |
| Core ultimate strain εcu | −0.017214691426520268 |
| Ec | 99.5 GPa, derived from chosen r = 2 and εc0 = 0.002 |
| Tie size / close spacing | D5 / 30 mm |
| Tie legs | Two in each direction; one reported shear-leg count duplicated |
| Hoop-center core | 184 × 184 mm |
| Tie fy / fu | 774 / 857 MPa, PEER measurements |
| Tie Es / εsh / εsu / backbone | 200 GPa / 0.015 / 0.09 / Park, assumed context |
| Geometric ρs | 0.0142282276 |
| Applied confinement scale | 1.2, historical fitted trial 0020 |
| ρs passed to confinement | 0.017073873117335832 |
| PEER reported ρs | 0.005, retained in source text but not used in this calculation |
| Effectiveness ke | 0.33174327992181035 |
| Effective pressures flx = fly | 2.192023212869646 MPa |

The saved trial's core context/emission and pure reconstruction of the current
model agree on the core values. Reconstruction used a recording stub without
creating or solving an OpenSees domain. See the
[input audit](PEER_BUILDER_INPUT_AUDIT.md) for every adjustment and its provenance.

**5. Drift decomposition on the final positive push**

| Displacement, mm | Flexure share | Bar-slip share | Shear-spring share |
|---:|---:|---:|---:|
| 3.993 | 70.02% | 8.29% | 21.70% |
| 4.990 | 77.62% | 5.23% | 17.15% |
| 5.513 | 80.00% | 4.52% | 15.49% |
| 5.999 | 81.86% | 3.94% | 14.19% |

The tab defines flexure as total minus the relative slip and shear-spring
displacements. It includes elastic member shear and geometric effects; it is
not an independently integrated pure-flexure deformation.

**6. Importer retention and evidence**

The scraper retains the readable record in per-specimen `metadata.txt`, including
arm/tie information present there. The campaign builder parses P-D/configuration
text and close-region tie data, but ordinary project save/load drops its general
`peer_validation` provenance block. It does not structurally import L-Top,
L-Bottom or the numeric configuration code; it does not apply hoop-set/wide-region
tie data or the reported transverse ratio. The new reference feature persists
only its three requested specimen values. Full field inventory is in
[the capability tables](PEER_CAPABILITY_INVENTORY.md).

Evidence: [saved B7 result](<../validation/peer/Sakai et al. 1990, B7 (Rectangular)/model/MODEL_best_v2_Cyclic_results.json>),
`info.opensees_drift_history` and hinge section histories;
[trial 0024](<../validation/peer/Sakai et al. 1990, B7 (Rectangular)/model/trials/v2_trial_0024.mf>),
`peer_validation.material_contexts.core` and `material_emission_arguments.core`;
earlier unchanged-parameter bar replay as described above.
