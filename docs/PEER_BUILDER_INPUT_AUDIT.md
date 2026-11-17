# PEER builder input audit — 2026-11-14

2026-11-15 update: the earlier missing-longitudinal-fu rejection documented below
is superseded by the [exact yield-plateau convention](LONGITUDINAL_STEEL_MISSING_FU.md).
Measured-fu conversion and existing models remain unchanged. See the
[bounded re-screen](PEER_MISSING_FU_RESCREEN.md) for the affected records.

Report only. No analysis parameters, materials, source specimens, trials or saved
results were changed. The separate reference-curve correction changes reference
data derived for comparison only. Values below are physical values with stated
units; they are not requirements to hardcode display units.

The ordinary OpenSees builder preserves measured strengths, dimensions, load and
reference pairs, but it supplies many unmeasured constitutive and numerical
choices. Its separate tuner can select those choices against the test curve.
Native routes are audited separately below; they did not produce this B7 curve.

**1. B7 confinement-scale provenance**

`rho_s_scale=1.2` is an earlier curve-fitting trial, not a builder default or a
recent UI edit. Evidence: [B7 trials log](<../validation/peer/Sakai et al. 1990, B7 (Rectangular)/model/trials/trials_log.csv>)
and [winning trial 0024](<../validation/peer/Sakai et al. 1990, B7 (Rectangular)/model/trials/v2_trial_0024.mf>).

| Retained step | Choice | Source/evidence |
|---|---|---|
| V4 baseline | Fiber size ratio 12; earlier default 16 | `build_peer_models_v4.py:24`, explicit numerical baseline |
| Trial 0008 | Steel02 | Material-family trial |
| Trial 0016 → 0017 | Lobatto → three points | Integration/point-count trials |
| Trial 0020, parent 0017 | rho_s_scale 1 → 1.2 | Log explicitly records changed parameter/value; curve error 36.242810% → 34.562535%, energy error 31.505084% → 27.471490% |
| Trial 0022, parent 0020 | Bar slip enabled | Optional mechanism trial |
| Trial 0024, parent 0022 | Shear spring enabled | Winner: historical curve error 14.065379%, energy error 9.599672% |

The first November 14 snapshot in `MODEL_best_v2.mf.history.sqlite3` equals the
entire trial-0024 JSON. Subsequent saves add normal serialization fields/drop
`peer_validation` and change reference styling; actual analysis inputs remain
equal to trial 0024. No later material/analysis tuning is evidenced. The historical
score used support moment/L (Feff), not the corrected FH/base-shear comparison.

**2. Ordinary OpenSees builder: measurements and adjustments**

Source modules: `validation/peer/build_peer_models.py:143,250,281`,
`build_peer_models_v2.py:148,249,356`, `core/opensees_port/os_nonlinear.py`,
`core/opensees_port/os_materials.py`, `core/mander_model.py`.

| Input or operation | Default / B7 actual | Origin and application |
|---|---|---|
| fc, longitudinal fy/fu, transverse fy/fu | B7 99.5; 339/512; 774/857 MPa | PEER measurements; no strength multiplier retained in B7 |
| Axial P | B7 2176 kN | PEER measurement, nodal fz=−P; V3 allows signed tension |
| Dimensions/L | B7 250×250 mm; 500 mm | PEER width/depth and L-Inflection; equivalent cantilever, no physical-configuration or Lmeas rescaling |
| Cover | B7 30.5 mm | Equal directional rectangular covers required; circular hoop-centre cover converted to outside-tie cover by subtracting dt/2; no fitted cover factor |
| Longitudinal area/placement | B7 four D19, πd²/4 each | Area from nominal diameter, symmetric evenly spaced perimeter/ring layout; no fitted area factor |
| Concrete/bar area accounting | Gross concrete patches plus bar fibers | Ordinary OS patches do not subtract longitudinal-bar holes; native route does subtract them |
| Ties | B7 D5 at 30 mm, reported shear legs 2 | First diameter/spacing read; one leg count copied to both directions; no independent second-direction measurement |
| Hoop sets/wide region/reported rho | B7 sets 2, wide sets/spacing 0, rho .005 | Present in source text; not applied structurally |
| rho_s_scale | 1 / **1.2** | Explicit trial parameter multiplying both directional ratios and total confinement ratio; B7 trial 0020 |
| Geometric confinement ratio | B7 .0142282276 → .0170738731 | D5 area, 30 mm spacing, 184×184 mm hoop-centre core, 2+2 legs, then ×1.2; not PEER .005 |
| εc0, cover εcu | .002, .005 / same | Unmeasured baseline strain choices |
| Popovics r and Ec | r=2; Ec=r/(r−1)fc/εc0; B7 99.5 GPa | Derived from assumed r/εc0, not measured modulus; changing either changes Ec |
| Concrete law/hysteresis | Concrete04/Takeda / same | Chosen catalog law; OpenSees uses its built-in cyclic rules |
| Core endpoint mode | Mander auto; User value −.035 inactive | Energy calculation from confinement and chosen tie curve; optional manual endpoint input |
| final_slope_mult | −.1 / inactive | Accepted by builder; unused by automatic OS control-point context |
| Steel E/εsh/εsu/backbone | 200 GPa/.015/.09/Park / same | Assumed material context; OS tie strains inherit these longitudinal trial choices |
| Longitudinal catalog law | ReinforcingSteel / **Steel02** | B7 catalog-family selection in trial 0008 |
| Steel02 hardening | b=.0097955948134 | From measured fy/fu plus assumed E/εsu; no direct manual b override retained |
| Steel02 cyclic constants | R0=18.5,cR1=.925,cR2=.15,a1=a3=0,a2=a4=1 | Catalog defaults; no B7 override |
| Steel fracture | os_rupture=false / same | No active MinMax cutoff; εsu=.09 derives hardening rather than limiting Steel02 |
| Catalog override dictionaries | Empty / empty | Any allowed catalog key can be supplied explicitly; full catalog defaults/requirements in capability inventory |
| Bar slip | Off / **on** | Trial 0022, not a PEER measurement |
| Bond b/R/sy_mult/su_mult | .3/.5/1/35 / same | Assumed coefficients multiplying empirical slip formula |
| Bond sy/su | B7 .344115930/12.044057554 mm | Zhao–Sritharan empirical sy; su=35sy |
| Slip concrete | stiff / stiff | ENT compression-only spring, Ec/Lsp; not core-crushing concrete |
| Lsp | max(.022fy[MPa]db,1 mm); B7 141.702 mm | Formula assumption; scaled mode multiplies strain coordinates by Lsp and divides modulus by Lsp; full mode reuses member strain law |
| Shear spring | Off / **on** | Trial 0024, not a measured envelope |
| Shear stiffness mode | cracked / same | Chosen cracked/uncracked model |
| Shear α/pinchX/pinchY/damage1/damage2/β/e3_mult | .01/.5/.5/0/0/0/3 / same | Assumed cyclic envelope parameters; third displacement=e3_mult×second, third force adds α×kcr×increment |
| Shear stiffness/strength scales | k0_scale=1,Vy_scale=1 / same | Explicit multipliers applied to derived stiffness and strengths |
| Shear capacity | Vc=.17(1+N/(14Ag))√fc·b·d; Vs=Avfyt d/s | ACI nominal-capacity convention with consistent conversions; d=h−cover−dt−db/2, legs=max(direction counts,2); not fitted test strength |
| B7 shear outputs | Vc=303.031996,Vs=207.698544,Vy=510.730540 kN | Formula inputs from source geometry/strengths and assumed moduli |
| B7 shear stiffness | kunc=4318.576389,kcr=53.6688745 kN/mm | kunc=GAs/L; kcr=min(AvEsd/(2sL),kunc); source winner's resolved parameters |
| Shear auxiliary clamps/rigidity | Vcr≤.999Vy; rigid directions 1e12 | Implementation assumptions, not PEER values |
| Integration/member count | HingeRadau/one / **Lobatto three points/one** | Element/quadrature choice; point count selected by B7 trials |
| Hinge length | 0 means automatic / inactive | With slip-parameter context: kL, k=min(.2(fu/fy−1),.08); add .022fy[MPa]db if separate slip absent. Without that context: .08L. B7 estimates 40 mm with slip or 181.702 mm without, neither used by Lobatto |
| Fiber size ratio | 16 originally; V4 12 / 12 | Numerical baseline; B7 ratio 24 trial was not retained |
| Fiber subdivision/local iteration | Rounded cell counts; minimum cover subdivisions 2, circles 32 sectors; forceBeamColumn 50/1e−12 | Converter numerical conventions |
| Geometry | Large Displacements / same | Corotational transformation, includes P-Δ |
| Global solver | Newton, NormDispIncr1e−8,200 iterations | Numerical baseline choices |
| Step size/axial steps | min(.00025,max(L×1e−4,.00001)) m; B7 .00005 m; axial 10 | Numerical subdivisions, not source sampling changes |
| Relaxation/safety | On, ceiling1e−5; safety on | Numerical fallback/check; displayed B7 run used no relaxed steps |
| ν/density/selfweight | Concrete .2,steel .3; density/selfweight 0 | Chosen defaults; no unreported selfweight load |
| Section modifiers/shear areas | All modifiers 1; rectangular As=5A/6 | Analytical/model assumptions; elastic member shear/torsion aggregators GAs/GJ |

**3. Conversion fits, fallbacks and limits**

| Operation | Value/rule | Source |
|---|---|---|
| ReinforcingSteel law-to-law fit | 81 Park/Simple samples; P candidates .2×1.04^k,k=0…199, then 60 refinements; Esh=P(fu−fy)/(εsu−εsh) | `os_nonlinear.py:271`; fits chosen backbone, not specimen FD |
| Hardening plateau adjustment | εsh≤εy →1.001εy, with warning | Same; not triggered in B7 |
| Steel b lower/denominator limits | b≥1e−4; strain denominator≥1e−9 | `os_materials.py:172` |
| PathIndependent wrapper | Elastic hysteresis choice only | `os_nonlinear.py:610` |
| MinMax wrapper | Optional steel limits ±εsu | `os_materials.py:307`; disabled in B7 |
| Mander gap convention | Tie diameter used as surrogate longitudinal gap diameter; tie-leg counts used in gap sum | `mander_model.py:292`; legacy implementation, not physical D19 gap calculation |
| Mander ratio/effectiveness limits | Circular rho_cc≤.08; rectangle≤.5; ke∈[0,1]; denominator≥1e−6; invalid rho scale falls back1 | `mander_model.py:232,260,315` |
| Confining-pressure limit | Rectangular strength surface limits pressures to chart domain | `mander_model.py:343`; algorithm domain, not tuning |
| Ultimate fallback | 2εc0 if insufficient gain/ratio or tie-curve data missing | `mander_model.py:529` |
| Ultimate integration | Strain step .0001, maximum .30; r clamp[1.05,40], singular fallback4 | Same |
| Concrete tension | ft=7.5√(fc/6894.757)×6894.757 Pa; endpoint11ft/E | `mander_model.py:737`; empirical context |
| Mander RO fallback | Fewer than three longitudinal bars per face → plain rectangular legs with warning | `os_nonlinear.py:153` |
| Debug core endpoint override | `DEBUG_CORE_EPSCU=None` disables it; setting it would replace core endpoint before the User-mode check | `os_nonlinear.py:83,212`; not enabled by PEER builder or B7 |
| Missing strengths | Ordinary OS missing longitudinal fu>fy blocks; absent/invalid tie fu uses0/None sentinel and documented ultimate fallback | `build_peer_models_v2.py:185,368` |
| Material catalog defaults | Residual, unloading, pinching, damage, buckling/fatigue/shape values | `os_materials.py` catalog; not measured PEER data, detailed in capability inventory |

The original builder has no fit to FD internally. The tuner reads the builder's
chosen parameters and scores complete curves. A law-to-law hardening fit and a
test-curve-selected confinement scale are different sources of adjustment.

**4. Search candidates: not proof a particular model used them**

| Tuner stage | Discrete choices |
|---|---|
| Original OS coordinate search | Slip/shear on/off; r1.5/2/3/4; rho scale.6/.8/1/1.2/1.4; Lobatto/Radau; points3/5/7; fiber12/16/24; εc0.0015/.002/.0025; εcu.0035/.005/.008; Es180/200/220 GPa; εsh.008/.015/.025; εsu.06/.09/.12; slipR.3/.5/.8,b.2/.3/.5,sy_mult.7/1/1.3; NewtonLineSearch/KrylovNewton |
| Later bounded OS search | All eligible catalog laws; buckling DM or fatigue if positive damage observation; εc0.0025; Lobatto points3/7; fiber24; rho1.2; r3; slip on/scaled; shear on/damage2.05; rupture on if fracture observed; then rho.8,r1.5,εcu.008,εsh.008,εsu.12,fiber12,sy_mult.75,slipR.3,k0_scale.7,Vy_scale1.2,pinchX.3,NewtonLineSearch,εc0.0015,Radau |
| Later mesh-policy edits | V4 builder baseline12; tuner V5 pilot12 for dense mesh, alternatives8/18; still bounded and may stop before candidates |

Sources: `tune_peer_models.py:277`, `tune_peer_models_v3.py:378`,
`tune_peer_models_v5.py:145`. Candidates are not calibration bounds and their
presence does not mean all were run. B7's actual retained choices are in table1.

**5. Native alternatives: not applied to B7**

| Adjustment | Default / candidate values | Source |
|---|---|---|
| εc0/cover εcu/r/Ec | .002/.005/2; alternatives εc0.0015/.0025,cover.003/.008,r1.5/3; Ec same r formula | `build_peer_native.py:199,212` |
| rho_s_scale | 1; candidates .8/1.2 | `build_peer_native.py:218` |
| Core postpeak strain scale | 1; .75/1.25/2, stretches compression about unchanged Mander peak and writes User Defined backbone | `build_peer_native_v2.py:60`; circle:219 |
| Steel/tie choices | Es200 GPa,εsh.015,εsu.09,Park; εsh.008,εsu.12,Simple candidates; V2 separate tie strains .015/.09, tie εsu.06/.12 | `build_peer_native.py:183,199`; V2:52 |
| Missing longitudinal fu | Plateau at measured ±fy with chosen E/εsu; no fabricated fu | `build_peer_native.py:183` |
| Hinge ratio | .08; .04/.16/.32/.6/1 | `build_peer_native.py:254` |
| Quadrature adjustments | Net concrete area and inertia preserved after subtracting actual bars; integration coordinates/areas rescaled, actual bars unchanged; area-per-count alias only for rho_cc | `build_peer_native.py:157`; circle:169 |
| Cover/form/phase | Directional rectangle covers; circle hoop-centre geometry; phase0° configurable; hoop/spiral overrides cannot contradict explicit source | `build_peer_native_circular.py:88,94,133` |
| Mesh | Rect divisions3, alternatives2/4/6; circle sectors16, alternatives8/32 | Native builders/tuners |
| Numerical controls | Steps clamp500…5000 from travel/.00025m; NR80,tol1e−5,disptol1e−8,residual1e−8; line search/event off; candidates steps500,NR120,tol1e−4,line search/event on | `build_peer_native.py:199`; `tune_peer_native_history_v2.py:242` |
| History simplification | Optional strictly monotonic interiors removed; reversals/holds and full reference retained | `build_peer_native_history.py:44` |
| Mechanisms | Takeda/Mander/Park/Simple/User Defined; elastic member shear/torsion; no Bond_SP01 or shear-damage spring | Native builder assumptions |

Native tuners change one input relative to the current best parent, so retained
choices can accumulate. Native route selectors add no mechanical scales.
Input validation ranges are permissive software checks, not measured uncertainty
bounds or evidence that a parameter was fitted.
