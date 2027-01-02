# OpenCivil features for RC column cyclic validation

Survey date: 2026-11-08. Read-only software review completed before further building or tuning. This is the feature menu for the PEER campaign; the Gill 1/2/3 examples are usage examples, not the feature boundary. **Not used by Gill** is stated throughout. Availability is distinguished between the automatic OpenSees adapter, native solver, UI-only fields, and inactive settings.

The review covers every Python file in `core/opensees_port/`, the material UI and generated model panel, Mander calculations, load cases/protocols, native fibers/hinges, and force/history export. Source references identify files, classes/functions and checked locations. Runtime catalog inspection imported definitions only; no model analysis ran during the survey.

**Important corrections:** Circular columns and circular hoop/spiral confinement already exist. Bond slip, steel buckling, fatigue, rupture and pinching already exist. Native custom fibers represent arbitrary per-fiber coordinates/areas/materials; automatic OpenSees rectangular/circular restrictions must not be called software-wide missing features. Earlier specimen `build_status.txt` notes are provisional preflight findings. Do not silently approximate an unavailable geometry or loading feature.

The latest campaign limits are 25 trials or 30 minutes per specimen, 10 minutes per individual analysis, compact curve/metrics/model outputs, and keep/discard based on full-path **force-curve error <=20%**. Report dissipated-energy error alongside. Missing source values remain missing. See [the build-guide supplement](MODEL_BUILD_GUIDE_FEATURE_SUPPLEMENT.md) and [PEER source conventions](PEER_SOURCE_FORMAT.txt).

## Material emitter function lookup

Every catalog law and parameter is listed below. This lookup identifies the actual function for each option in `core/opensees_port/os_materials.py`.

| Option | Emission / automatic-parameter function | Gill usage |
|---|---|---|
| Concrete04 | `_c04` | Gill1/2 |
| Concrete01 | `_c01`, `_c01_auto` | **Not used** |
| Concrete02 | `_c02`, `_c02_auto` | **Not used** |
| ConcreteCM | `_ccm`, `_ccm_auto` | **Not used** |
| Concrete06 | `_c06`, `_c06_auto` | **Not used** |
| ConcreteD | `_cd`, `_cd_auto` | **Not used** |
| Concrete07 | `_c07`, `_c07_auto` | Gill3 |
| ReinforcingSteel, GA/DM buckling, fatigue, isotropic hardening | `_rs` | Law used; all these optional additions **not used** |
| Steel02 | `_s02`, `_hardening_auto` | **Not used** |
| Steel01 | `_s01`, `_hardening_auto` | **Not used** |
| Steel4 | `_s4`, `_hardening_auto` | **Not used** |
| SteelMPF | `_smpf`, `_hardening_auto` | **Not used** |
| Hardening | `_hard`, `_hardening_auto` | **Not used** |
| ElasticPP | `_epp` | **Not used** |
| Hysteretic | `_hyst` | Longitudinal law **not used**; separate shear springs use Hysteretic |
| Parameter resolution | `resolve_params` | Used through conversion |
| MinMax rupture | `emit_material(..., rupture=True)`; called by `NonlinearSectionBuilder._emit_material` | **Not used** |
| PathIndependent memory removal | `NonlinearSectionBuilder._emit_material` in `os_nonlinear.py` | **Not used** |
| Bond_SP01 | `bond_slip_params`, `NonlinearSectionBuilder.build_slip_section` in `os_nonlinear.py` | Used |
| Series shear Hysteretic | `NonlinearSectionBuilder.derive_shear_spring`, `.shear_spring_params`, `.build_shear_material`, `.add_shear_spring` in `os_nonlinear.py` | Used; nonzero damage options **not used** |



# Automatic OpenSees implementation

Read-only source survey, 2026-11-08. This fragment covers every Python source in `core/opensees_port/`, the material dictionaries actually imported with `.agent/runtime312/python.exe -B`, and the original Gill 1/2/3 `.mf` settings. No analysis or model generation ran during this survey. Availability below means implemented in this OpenCivil adapter; it does not establish that a particular specimen can be matched. Limits of the automatic OpenSees converter are **not** limits of the full native OpenCivil solver. Earlier `build_status.txt` records are provisional converter preflight findings, not final specimen discards.

## Files and roles

| File | Implemented role |
|---|---|
| `OS_OP.py` | Native JSON conversion; supports nodes, elastic springs, diaphragms, frame geometry, loads, Linear Static, Modal, and chained Nonlinear Static; results/CSV writer. |
| `os_nonlinear.py` | Automatic rectangular/circular fiber sections; Mander core/cover contexts; longitudinal material selection; Lobatto/HingeRadau; Bond_SP01 slip and pinched shear springs. |
| `os_materials.py` | Seven concrete and eight steel catalog models, parameter resolution, MinMax rupture, material preview strain histories and uniaxial tester. |
| `os_capabilities.py` | Engine-switch hysteresis backup/restore and unsupported curve/hysteresis labels. |
| `load_protocols.py` | Absolute displacement or load-factor target generators and exact target-step count. |
| `os_curve_metrics.py` | Existing branch comparison, repeated-cycle energy/stiffness/zero-crossing metrics, ranking, parameter sweep. |
| `os_drift_events.py` | Committed-state drift decomposition and seven strain-threshold events. |
| `os_hinge_results.py` | Actual OpenSees integration-point positions/weights, section M-curvature histories, fiber stress/strain snapshots. |
| `os_force_recovery.py` | Live-domain split-member forces and OpenCivil force-diagram recovery; final/saved-state selection. |
| `harness.py` | Diagnostic `run_case`: read/deep-copy MF; optional OpenSees/material/native-NL/builder/shear overrides; returns mm/kN history, info, converter, model. Hard-coded historical paths are not a portable application interface. |
| `Example_File.mf` | Forty-node, 51-element elastic frame example with rectangular sections and no reinforcement. Saved cases also include RSA/Buckling, but their presence does not add runner implementations to this folder. |
| `Example_File_MODAL_results.json` | Existing modal output artifact; no executable feature. Large artifact contents were not scanned. |

## Concrete material menu

Selection is `material.nonlinear.os_concrete_model`; law parameters are `nonlinear.os_params`. Context supplied by `concrete04_params` is `fpc,epsc0,epscu` (compression negative), `Ec`, positive `fct`, and tensile endpoint `et`. Context comes from the existing Mander control points for unconfined cover and geometry-derived confined core. The same selected law is emitted separately for both roles.

All stresses/moduli are Pa and all strains dimensionless. `auto` means a formula using this context, not an invented specimen measurement. Sources: `os_materials.py:43-156`, `os_nonlinear.py:167-207,509-525`.

| Concrete law | All exposed parameters and literal/automatic defaults | Behavior and original Gill use |
|---|---|---|
| `Concrete04` | `ft=auto(fct)`; when explicitly overridden, tension endpoint becomes `11*ft/Ec` | Popovics/Mander compression with cutoff at `epscu`, tension decay. Used Gill 1/2. Gill 1 has empty `os_params`; Gill 2 overrides `ft=2123313.4483631947`. |
| `Concrete01` | `fpcu=0.2*fpc`, `epsU=epscu` | Kent-Scott-Park compression, residual tail, no tension. Not used by Gill. |
| `Concrete02` | `fpcu=0.2*fpc`, `epsU=epscu`, `lam=0.1`, `ft=fct`, `Ets=ft/max(et-ft/Ec,1e-9)` | Concrete01 plus linear tension softening and unloading parameter. Not used by Gill. |
| `ConcreteCM` | `xcrn=2.3`, `rt=1.2`, `xcrp=10000`, `ft=fct` | Chang-Mander cyclic response; compression shape derived `Ec/(Ec-fpc/epsc0)`. Does not take `epscu`. Not used by Gill. Legacy `cm_xcrn/cm_rt/cm_xcrp` feed this law unless `os_params` overrides them. |
| `Concrete06` | `n=Ec*epsc0/(Ec*epsc0-fpc)`, `k=0.67+abs(fpc)/1e6/62`, `alpha1=0.32`, `ft=fct`, `et=fct/Ec`, `b=4`, `alpha2=1` | Thorenfeldt/Popovics-Collins cyclic law with tension decay; does not use `epscu`. Not used by Gill. |
| `ConcreteD` | `ft=fct`, `et=2*fct/Ec`, `alphac=1`, `alphat=1` | Damage-based concrete; tensile peak strain must exceed `ft/Ec`; no crushing-strain cutoff. Not used by Gill. |
| `Concrete07` | `ft=fct`, `et=fct/Ec`, `xp=2`, `xn=2.3`, `r=Ec/(Ec-fpc/epsc0)` | Chang-Mander monotonic/cyclic law; no crushing-strain cutoff. Used Gill 3 with `ft=1526584.4228210899`; other law-specific parameters default. |

Material-level context controls also include `E,fy(=fc),nu/G`, `eps_c0`, `eps_cu`, `final_slope_mult`, and `core_eps_cu_mode="Mander"/"User"`; User uses `-abs(core_eps_cu_user)`. Default nonlinear data in `core/properties.py` is `eps_c0=.002`, `eps_cu=.005`, `final_slope_mult=-.1`, core mode Mander, User cutoff `-.035`. Original Gill concrete `eps_cu=.008`, `eps_c0=.002`, core mode Mander; all have independently stored E. `epscu` does not control ConcreteCM/06/07/D, even though monitor thresholds still record it. Do not treat a monitor “spalling/crushing” threshold as a real stress cutoff for those laws.

`DEBUG_CORE_EPSCU` is a module debug override, not a saved-model/menu parameter. `describe()` prints the label “Concrete04” for a context even when its emitter selects a different law; read `os_concrete_model` to establish the actual material.

## Steel/rebar material menu

Selection is `nonlinear.os_steel_model`; parameters are `nonlinear.os_params`. Context is `fy,fu,Es,esh,eu,Esh,P`. Rebar uses `rebar_eps_sh/rebar_eps_su/rebar_parametric_model`; other steel uses `steel_eps_sh/steel_eps_su` with Simple backbone. The existing converter fits Esh to the stored Park/Simple hardening branch and reports the fit error. Source: `os_nonlinear.py:215-253`.

For every ordinary automatic fiber section, `rebar_params` is called before material selection and requires `fy>0,E>0,fu>fy,eu>esh`. Therefore a catalog law such as Steel01 which needs only fy/Es at its emitter still cannot bypass missing fu through this adapter. This is an adapter restriction, not proof that the native solver cannot use a simpler steel backbone.

Define automatic hardening ratio `b=max((fu-fy)/max(eu-fy/Es,1e-9)/Es,1e-4)`. Sources: `os_materials.py:158-273`.

| Steel law | All parameters and defaults | Original Gill use |
|---|---|---|
| `ReinforcingSteel` | `buckle="None"` (`None/GA/DM`); `lsr=6`, `beta=1`, `r=.8`, `gama=.5`, `alpha=1`; `fatigue=false`, `Cf=.26`, `alpha_f=.506`, `Cd=.389`; `iso=false`, `a1=4.3`, `limit=.01` | All Gill longitudinal bars; empty `os_params`, so buckling, fatigue, and isotropic options are off. |
| `Steel02` | `b=auto`, `R0=18.5`, `cR1=.925`, `cR2=.15`, `a1=0`, `a2=1`, `a3=0`, `a4=1` | Not used. Smooth Menegotto-Pinto/Bauschinger response and optional isotropic hardening. |
| `Steel01` | `b=auto` | Not used. Bilinear kinematic hardening. |
| `Steel4` | `b=auto`, `R0=20`, `r1=.9`, `r2=.15` | Not used. Kinematic Menegotto-Pinto implementation. |
| `SteelMPF` | `b=auto`, `R0=20`, `cR1=.925`, `cR2=.15` | Not used. Symmetric yield/hardening emitted. |
| `Hardening` | `b=auto`, `H_iso=0`, `H_kin=b*Es/(1-b)` | Not used. Independent isotropic/kinematic moduli; literal H_kin overrides its automatic value. |
| `ElasticPP` | No law-specific parameters; yield strain is `fy/Es` | Not used. Elastic/perfectly plastic. |
| `Hysteretic` | `s3_ratio=1`, `e3_mult=1.5`, `pinchX=1`, `pinchY=1`, `damage1=0`, `damage2=0`, `beta=0` | Not used. Trilinear symmetric steel envelope with independently available pinching, ductility/energy damage and stiffness degradation. |

ReinforcingSteel GA emits `-GABuck(lsr,beta,r,gama)`; DM emits `-DMBuck(lsr,alpha)`. Fatigue emits `-CMFatigue(Cf,alpha_f,Cd)`; isotropic hardening emits `-IsoHard(a1,limit)`. These features **exist** and must not be called missing merely because Gill did not enable them. Longitudinal `lsr` is a supplied parameter; the catalog default does not automatically become measured tie-spacing/bar-diameter.

Default nonlinear rebar strains are `.015/.090`; other steel `.015/.110`, with stored `steel_eps_rupture=.170`. Original Gill longitudinal hardening onset is `.008` and ultimate `.09`. `os_rupture=true` wraps **any** steel law with `MinMax`, limits `-eu,+eu`; default false and false in all Gill. Stored `steel_eps_rupture` does not supply that wrapper's limits. Tie material E/fy/fu/hardening/ultimate strain feed Mander confinement; separate cyclic tie/spiral fibers are not emitted, so tie material catalog choices/buckling/fatigue do not directly simulate hoop failure in this automatic column section.

## Hysteresis labels, wrappers, and material previews

`os_capabilities.py` marks Pivot, BRB Hardening, Degrading, and User Defined curve mode unsupported for OpenSees. Engine switching backs up those hysteresis labels, applies Takeda, and restores labels on return to native.

Actual `_hyst_plan` behavior is more specific than the names: concrete Takeda/Concrete use the chosen concrete law's built-in cycles; rebar Kinematic uses its chosen steel law; Elastic wraps the emitted material in `PathIndependent` and removes path memory. Rebar Takeda maps to ReinforcingSteel kinematic with a warning; Isotropic does not automatically enable `-IsoHard`. Unsupported mappings warn and fall back. Gill has Takeda labels but actual ReinforcingSteel built-in rebar cycles; no PathIndependent wrapper.

`os_materials` also supplies `strain_history(peaks,steps_per_leg=40)`, concrete `cyclic_history(comp_levels,tension=0,steps_per_leg=60)`, `monotonic_history(end,n=400)`, and `run_uniaxial(emit_fn,strains)` returning strain/stress/ok. These are existing material-preview/testing routes, not specimen data generators.

## Sections, confinement, quadrature, and springs

Automatic nonlinear section conversion supports rectangular columns, circular columns, and rectangular beam reinforcement. Columns use one longitudinal diameter/material, one clear cover, perimeter-face counts or one circular ring. Beam reinforcement has independent top/bottom bar sizes/counts and cover fields, but one longitudinal material. Other elastic section types may still run elastically. Unsupported nonlinear conversion stays elastic **with warnings**; that is not a successful RC trial.

Sources: `os_nonlinear.py:116-165,350-478,530-573`; native schemas `core/properties.py`. `HingeProperty.fibers`, `frame_hinges`, and their assigned custom fiber lists are not read by this OpenSees converter. Native custom-fiber paths are a separate survey topic. Mixed bars, octagonal/hollow sections, and unequal covers are converter limits; do not finalize them as missing across all OpenCivil.

Core confinement is rebuilt from section reinforcement, not copied from the material's saved Mander snapshot: dimensions, outside-tie clear cover, tie diameter/pitch, leg counts, longitudinal counts/diameters, `tie_layout` (`rect`, `rect_octagonal`, `rect_interlocking`), circular spiral/hoop choice, `rho_s_scale`, tie fy/fu/E and hardening strains. Missing tie nonlinear data uses the existing ultimate-strain fallback, with warning. Fractional leg counts are cast to integers by Mander/shear routines; they are not preserved as equivalent diagonal-leg area. All Gill use Mander core; Gill 1 saved rect, Gill 2 rect_octagonal, Gill 3 rect_interlocking; no circular/spiral specimen is exercised by Gill.

Fiber cells: target size is maximum section extent divided by `fiber_size_ratio` (default16). Rectangle patches use rounded subdivisions with two through thin column cover. Circular patches have **fixed32 sectors** and adaptive radial divisions (cover minimum2, core minimum4). Every longitudinal bar becomes one fiber. Bars do not replace their surrounding concrete area. Section torsion is elastic GJ and shear uses elastic GA aggregators. Automatic fiber sections read raw dimensions/properties; standard section A/I/As/J modifiers passed to the elastic fallback are not applied to their fiber geometry/GA/GJ.

`Lobatto` uses configurable `n_int_pts` (default5). `HingeRadau` uses its fixed quadrature; changing n_int_pts does not change the active hinge rule. The same fiber section is used at both ends and interior. Manual hinge length or automatic `min(.2*(fu/fy-1),.08)*L`; with bar slip off, the adapter automatically adds `.022*fy[MPa]*db` strain penetration to automatic hinge length. With slip on it omits that addition. Manual large hinge lengths with a slip spring can double-count rotation and cause a warning. `forceBeamColumn -iter` is builder property `(50,1e-12)`, not an ordinary saved MF menu field. All Gill active cyclic integration is HingeRadau; Gill 1 manual Lp=.096m, Gill 2/3 automatic; ratio16 throughout.

**Bond slip:** `bar_slip` creates a support-end coincident `zeroLengthSection` only when exactly one member end is translation-fixed. Every longitudinal bar uses `Bond_SP01`; automatic yield slip follows the existing Zhao/Sritharan formula from db/fy/fc. Exposed `slip_b=.3`, `slip_R=.5`, `slip_sy_mult=1`, `slip_su_mult=35`. Concrete options: `full` uses normal member strain units in the unit-gauge spring; `scaled` converts strain endpoints by Lsp and moduli by 1/Lsp; `stiff` uses compression-only ENT with Ec/Lsp. `Lsp=max(.022*fy[MPa]*db,.001m)`. All Gill enable bar slip. Gill 1 uses full; Gill 2/3 scaled; Gill 3 yield-slip multiplier .75, others1. Sources: `os_nonlinear.py:256-266,582-665`; `OS_OP.py:1027-1095`.

**Shear spring:** independent in-series zeroLength with symmetric Hysteretic shear in both transverse directions; axial/rotational Elastic rigidity1e12. `shear_spring` requires `shear_stiffness,alpha,pinchX,pinchY,damage1,damage2,beta,e3_mult`. `N` defaults0 with warning; scaling factors `k0_scale/Vy_scale` default1. Auto rectangle k0=GA/L, cracked stiffness from transverse steel truss, Vy=ACI Vc+Vs. Circular auto shear is not implemented. `shear_spring_params` always performs that auto derivation and overwrites Vy; literal `k0`/`Vy` fields are not honored by the current emitter. Use actual scale factors when describing implemented choices. The eight required fields have no adapter-level defaults; GUI supplies them. Gill supplies cracked, alpha=.01, pinchX/Y=.5, damage1/2=0, beta=0, e3_mult=3, scales1 and actual axial N. Thus pinching exists; its damage options are present but inactive in Gill. Sources: `os_nonlinear.py:703-776`.

## Converter geometry and supported loads

`OS_OP.py` supports nodal forces/moments, full-span UDL in Global/Local systems with projection, exact interior point forces/moments by member splitting, and trapezoids approximated with eight slices per control interval. Selfweight is gross-area*rho*WeightModifier*pattern multiplier/case scale in global -Z. Geometry supports node restraints/active DOFs, offsets, rigid end zones, local beta/section theta, X/Y/Z rigid diaphragms, and block-coupled global6x6 elastic joint springs. Translation/rotation spring cross-coupling is dropped with warning. Member releases work elastically and are ignored with warnings in nonlinear conversion. Ground imposed displacement collection is limited to Linear Static restrained DOFs; the generic unsupported-load checker still reports its type. Tendons/cables/area/slab/link entries and auto-lateral patterns are skipped with warnings.

## Results and existing comparison facilities

`run_opensees_nonlinear_static` writes native-shaped JSON and history CSV, full accepted `u_m,V_N,base_reaction`; V is negative base reaction in the controlled DOF. Returns true even after an early stopped final case: inspect `failed_steps`, `relaxed_steps`, warnings and full target coverage. Warnings from elastic fallback/monitor belong in results; builder material/confinement warnings are also sent to the progress callback.

`os_hinge_results` records actual integration-point geometry, seven-significant-digit section/fiber outputs, and light section deformation [eps,kz,ky]/force [P,Mz,My] histories. Full fiber snapshots are thinned to approximately150; light histories are captured each accepted step **when Multiple States is enabled**. Final State Only still has the complete top force-displacement history but does not collect that per-step light section record.

`os_drift_events` computes total=slip+shear+flexure from committed nodal displacements/rotations. Events: tension yield, compression yield, hardening, cover peak, cover ultimate/spalling threshold, core ultimate/crushing threshold, bar ultimate. They are model strain events, not experimental observations or automatically enforced failure mechanisms.

`os_force_recovery` reads actual local axes/end forces of every split solver beam before domain wipe and reconstructs force diagrams with load jumps and both end moments. Standard ElasticTimoshenkoBeam emission omits its geomNonlinear flag; its response remains geometrically linear even if a PDelta/Corotational transformation is selected, per the recovery module's documented limitation. ForceBeamColumn does retain its second-order response.

The existing `os_curve_metrics.compare` reports branch-interpolated force NRMSE/peak errors, repeated-cycle loop energy, secant stiffness, residual displacement and zero-displacement force. Reversals below2% maximum displacement are filtered; repeated positive peaks must be within10%; energy is evaluated only on those repeated-amplitude cycles. It reports extrema/displacement completion and a weighted score. `sweep` runs a Cartesian grid and ranks scores; this does **not** inherently enforce one-parameter-at-a-time trials, full-path completion, the user's20% keep threshold, or trial CSV logging. Its branch NRMSE uses only overlapping sampled ranges; coverage must gate any specimen acceptance. These available metrics differ from the newly added PEER full chronological target matcher and must be named explicitly when choosing later tuning metrics.

PEER's source `Feff=Mbase/L` and “Shear provided” must be compared with their respective observables, never silently interchanged. Base moments in the adapter are summed about the global origin, including support-position force moments; choose a consistent origin or obtain the local support moment for Feff. Original Gill controlled-force histories are base shear.


# Material UI, confinement and native fibers

Read-only source survey, 2026-11-08. No analysis or model construction was run for this survey. The seven-concrete/eight-steel catalog inventory was also read through `.agent/runtime312/python.exe -B`; this imported definitions only. Existing Gill 1/2/3 JSON files were read without changes. This fragment must be incorporated into `SOFTWARE_FEATURES.md`, which must be read before further building/tuning.

## Material dialog and actual engine mappings

`app/dialogs/material_dialog.py:108` provides **Steel, Concrete, Rebar, Tendon, Other**. Identity controls are name, type, display color, and Rebar grade. Analysis inputs are E, Poisson ratio, and unit weight; G is derived as E/(2(1+nu)). Specified/expected strengths are Fy/Fu/Fye/Fue, with concrete Fy interpreted as fc. Concrete hides tensile Fu/Fue; expected strength controls are enabled for Concrete/Rebar as appropriate. Input force units are N/kN/kgf/Tonf/kip; length units m/cm/mm/ft/in. These are dialog-local display conversions; stored mechanics remain SI. Numeric editor defaults are UI defaults, not specimen measurements.

Advanced nonlinear and damping dialogs are enabled only for Concrete/Rebar/Steel. Selecting Tendon/Other clears their nonlinear/damping data in this editor (`_on_type_changed:342`). Material manager supports Add/Modify/Delete; those actions were not used.

`NonlinearMaterialDialog:1747` contains these controls:

| Control | Choices/fields | Actual mapping and Gill usage |
|---|---|---|
| Hysteresis name | Elastic, Kinematic, Takeda, Pivot, Concrete, BRB Hardening, Degrading, Isotropic | Gill materials store Takeda. Native fiber cyclic memory activates only the Takeda mask; the other native names do not select separate implemented cyclic laws in `FiberSection`. OpenSees has its own selected catalog law. |
| Drucker-Prager inputs | Friction angle, dilatational angle; disabled for Rebar | Stored material fields; the inspected uniaxial beam/fiber emitters do not consume them. Do not infer a beam concrete Drucker-Prager implementation from the visible fields. |
| Curve definition | Parametric or User Defined; Convert To User Defined | All Gill use Parametric. Native honors populated user strain/stress points. OpenSees explicitly disables User Defined material curves and changes loaded ones to Parametric. |
| Concrete backbone | Mander (Exact); eps_c0, unconfined eps_cu, final slope multiplier | Gill use Mander-derived section properties with Concrete04/07. Native material backbone uses the stored Mander object. OpenSees rebuilds column confinement from reinforcement. |
| Rebar backbone | Park or Simple; eps_sh and eps_su | Gill use Park. OpenSees fits ReinforcingSteel hardening to that branch before catalog emission. Simple is unused in Gill. |
| Steel backbone | Simple; eps_sh, strain at maximum stress, rupture strain | Gill have an unused Steel S275 material with no nonlinear data. Native steel backbone includes the separately stored rupture strain. OpenSees MinMax instead uses its context eu. |
| Core ultimate strain | Mander energy balance or negative User value | Gill use Mander, not User. OpenSees UI enables this override only for Concrete04/01/02; Concrete06/07/CM/D do not use that crushing cutoff. |
| User table | Number of points, editable Strain/Stress/Point ID, pinned key points, Order Rows, plot, copy, CSV/Excel exports | Entirely unused by Gill. Native sorts user points by strain and preserves stable order of equal-strain rows; malformed rows are skipped with fallback if fewer than two remain. |
| Preview | Native stress/strain plots; OpenSees single-material cyclic preview, concrete core/cover/both, optional monotonic envelope | Preview is a material test, not proof of specimen accuracy. No preview analysis was executed here. |

The explicit OpenSees restrictions are `core/opensees_port/os_capabilities.py:14`: Pivot, BRB Hardening, Degrading and User Defined curve mode are unsupported. Engine switching backs up unsupported hysteresis names and uses Takeda, restoring names on return to Native. `os_nonlinear._hyst_plan:79` supplies more precise semantics: concrete Takeda/Concrete use the catalog material's built-in unloading/reloading; Elastic adds **PathIndependent**. Concrete Kinematic/Isotropic produce a fallback warning. Rebar Kinematic uses the catalog law; Elastic adds PathIndependent; Rebar Takeda defaults to ReinforcingSteel kinematic response. Selecting the generic Isotropic name does **not** enable ReinforcingSteel isotropic hardening; that requires its catalog `iso` option. Catalog selections and generic hysteresis labels are distinct.

`MaterialDampingDialog:715` exposes modal ratio, viscous mass/stiffness coefficients, hysteretic mass/stiffness coefficients, and conversion through period/frequency. The UI identifies modal use, direct-integration time-history use, and steady-state/power-spectral-density use respectively. These are not a substitute for RC cyclic material dissipated energy in a quasistatic PEER test.

## Mander confinement options and material source

`ManderDataDialog:1096` has Unconfined, Confined Rectangular, Confined Circular Hoop, and Confined Circular Spiral choices. Source can be an existing concrete frame section or User Defined. Confinement steel can be bar catalog size or directly entered area. Rectangular inputs independently set x/y leg counts and centerline widths and longitudinal x/y face counts/size. Circular inputs set hoop centerline diameter, longitudinal bar count/size or total longitudinal area. General inputs are transverse yield stress and pitch; section-source mapping imports the actual tie material's fu/E/hardening/ultimate strains. Current `ManderConfinementData` also stores `tie_layout` and `rho_s_scale`.

`core/mander_model.py:239` distinguishes circular hoop and spiral effectiveness, including reinforcement ratios and spacing. `rectangular_confinement:276` handles direction-dependent lateral pressures, a rectangular-plus-octagonal smeared tie calculation, and rho_s_scale; the interlocking layout uses the ordinary supplied leg-count branch. The rectangular multiaxial strength surface accounts for unequal lateral pressures. `calc_mander_eps_cu:529` solves confined ultimate strain from concrete energy and the tie steel's own energy; absent required tie material inputs trigger the documented fallback rather than measured values. These equations are existing modeling features. Their computed values must remain labeled model assumptions.

All Gill are rectangular ties with rho_s_scale=1. Gill 1 uses `rect` despite RO source metadata; Gill 2 uses `rect_octagonal`; Gill 3 uses `rect_interlocking`. Circular hoop/spiral, arbitrary user confinement geometry/area and rho_s_scale calibration are unused in Gill. In the automatic OpenSees column route, the saved material Mander snapshot is rebuilt **per section** from reinforcement; directly changing its saved user geometry would not tune that route.

## Automatic OpenSees section mesh and beam plasticity

`core/opensees_port/os_nonlinear.py:350` accepts reinforced **rectangular column**, **circular column**, or **rectangular beam** sections. It requires concrete section material and nonlinear longitudinal material. Standard columns support one longitudinal bar size/material, one clear cover, rectangular face counts or one equally spaced circular ring. Rectangular beams use top/bottom bar sizes/counts and covers, with the whole concrete section unconfined; circular beam design is rejected. Conversion failure warns and leaves the element elastic; it must not silently be scored as a nonlinear replication.

Columns have confined core/unconfined cover, individual rebar fibers and elastic shear/torsion terms. Core boundary is the tie centerline; bar centers are cover+tie diameter+half longitudinal diameter from the surface. OpenSees patches retain gross concrete area under bar fibers; the native property-preserving mesh instead removes steel area/inertia from its core.

`build_section:530` uses max(section extent)/fiber_size_ratio as target cell size, rounding division counts. Rectangular thin cover has at least two subdivisions. Circular patches use 32 angular sectors with adaptive radial divisions (at least four core/two cover radial divisions). Fiber Size Ratio UI range is 1-999; Lobatto integration count range is 2-20. Gill uses ratio16; other densities are unused.

The actual nonlinear member emission is **forceBeamColumn**, with internal local iteration `(50,1e-12)`; the inspected OpenCivil nonlinear emitters do not offer dispBeamColumn or a displacement-based plasticity selector. Two integration routes exist:

- **Lobatto**: distributed section integration across the member, using n_int_pts.
- **HingeRadau**: end lengths Lp, same nonlinear section at both ends **and in the interior**, fixed hinge quadrature. The UI's “elastic-like interior” wording does not mean an independently elastic interior section is emitted. `n_int_pts` does not change HingeRadau quadrature.

Automatic Lp is min(0.2*(fu/fy-1),0.08)*L. With base slip off, the converter also adds 0.022*fy(MPa)*db; with slip on, that penetration contribution is modeled separately. A positive user hinge_length overrides the automatic choice. Gill cyclic targets all use HingeRadau (Gill1 Lp0.096m; 2/3 automatic). Their AXIAL blocks contain Lobatto, but the chained runner builds the domain using the target cyclic case's HingeRadau settings. A true cyclic Lobatto/Gauss-count sweep is therefore unused in these examples.

Existing additional deformation mechanisms are substantial:

- **Bond_SP01 base slip** uses zeroLengthSection fibers at supported column ends. slip_R, slip_b, slip_sy_mult, slip_su_mult are exposed; literature yield slip depends on measured db/fy/fc. Concrete in that zero-length section may be `stiff` ENT compression-only Ec/Lsp, `full` member concrete, or `scaled` member concrete with strain coordinates times Lsp and modulus divided by Lsp. Gill1 uses full, Gill2/3 scaled; stiff is unused in their cyclic targets. Gill3 already changes slip_sy_mult to0.75.
- **Series shear/slip spring** uses a pinched symmetric OpenSees Hysteretic zeroLength with rigid remaining DOFs. Auto k0/Vy derivation is implemented for rectangular sections only, using GAs/L and ACI Vc+Vs, with cracked truss stiffness or uncracked stiffness. UI exposes N, k0_scale, Vy_scale, alpha, pinchX/Y, damage1(ductility), damage2(energy), beta(unloading), e3_mult. Gill all use cracked spring, unit scales, damage1=damage2=beta=0; nonzero damage and alternate stiffness/scales are unused. The converter's current shear_spring_params re-derives auto values then scales them; its legacy `k0`/`Vy` keys are not direct user numeric overrides there.

The case UI (`load_case_dialog.py:219`) also exposes NormDispIncr/NormUnbalance/EnergyIncr, Newton/ModifiedNewton/NewtonLineSearch/KrylovNewton/BFGS/Broyden, tolerance/iterations, optional tolerance relaxation and ceiling, vertical reaction safety check, displacement single target/history table, and load-factor history. Numerical controls must not be mistaken for material calibration; relaxed and stopped steps must be reported.

## Native user-defined fibers: important alternative to automatic conversion

`app/dialogs/hinge_dialog.py:441` supports **Fiber P-M2-M3**, Deformation Controlled. Force Controlled is displayed but reverts to Deformation Controlled; axial/shear/moment/interacting hinge types are not selectable. Length can be relative to assigned clear member length or absolute. Assignment (`assign_frame_hinge_dialog.py`) has relative distance0-1 and Add/Replace/Delete controls. Native `hinge_loader.py:130` uses only the first hinge per member; splitting a member into separate members is an existing modeling alternative when more hinge regions are needed.

The **User Defined fiber table is implemented**. Each fiber has independent area, coord2, coord3 and existing material name; positive-area/coordinate editor bounds and preview exist, but fibers are not snapped to or constrained by a section polygon (`FiberLayoutDialog:829`). Thus arbitrary asymmetric/mixed-size/mixed-material reinforcement and concrete quadrature for octagonal/hollow/unequal-cover sections can be represented by explicitly supplied fibers. Whether the PEER metadata specifies enough geometry to do so is a separate data sufficiency question. These capabilities are **native-only and entirely unused by Gill**. “Not supported by automatic OpenSees RC section conversion” is not the same as “missing from OpenCivil.”

The Calculate helper (`generate_property_preserving_fibers:320`) is limited to rectangular sections with rectangular/no reinforcement. It creates individual bars plus a nine-fiber confined core and eight-fiber cover ring, preserving each region's area and second moments. Cover material may be explicit or an automatic derived unconfined twin. Generated fibers switch the GUI to User Defined for editing. Native solver uses populated fibers regardless of the old `fiber_option` label; it does not regenerate an empty Default From Section definition. User-defined mesh density/arrangement is therefore adjustable by adding new fiber-table entries in a new model; it is not an OpenSees fiber_size_ratio control.

`core/solver/linear_static/fiber_section.py:67` accepts each fiber's own nonlinear material, including User Defined strain/stress backbones, Mander, Rebar Park/Simple and Steel Simple. Actual cyclic memory is `Takeda` only (`FiberSection:254`); other names follow their stored backbone. The OpenSees catalog fields are not emitted by this native route. Native Takeda unloads with the initial side tangent, retains residual strain, and reloads toward the opposite previous peak/first kink. The source records limited validation for partial cycles and growing excursions; that limitation must be retained when interpreting a PEER fit.

`hinge_element.py` implements a mixed **force-based/flexibility finite-length hinge**: five basic forces plus three section deformations, elastic member flexibility plus hinge correction, forward section evaluation, damped Newton/continuation and consistent tangent. It is not a distributed-forceBeamColumn Gauss integration. Shear/torsion remain in the elastic member; the native fiber section integrates only N/M2/M3. The small residual stiffness floor is adjustable per case; changing it is a recorded numerical choice, not experimental damage data.

Native `nonlinear_engine.py:928` **already supports a full chronological displacement history** through `nl_params.disp_history` or the case History Table block, including reversals and continuation. Cyclic hysteresis requires populated Takeda fibers, **Hinge Snap=No**, and **P-Delta**; Large Displacements does not apply the native fiber-hinge correction/memory. Multiple States with max_saved_states<=0 retains the full native curve. There are event stepping, cutback, hinge snap scope, stop-on-fiber-failure and residual-stiffness controls. Gill uses the OpenSees engine, no native hinge_properties or frame_hinges, and none of this alternative route.

Consequently earlier automatically generated build_status reasons for mixed reinforcement, unequal cover, noncircular geometry or missing catalog-route inputs are **provisional route/preflight limitations**. They must not become final software-wide discard reasons until the native route and actual source geometry/data sufficiency are assessed. Genuine absent routes in the inspected beam code include displacement-based nonlinear member emission and native non-Takeda cyclic material families; real existing buckling/fatigue/pinching/custom-fiber/history features must be considered before a discard claim.


# Load cases and execution

Read-only source survey, 2026-11-08. No analysis or tuning was run for this fragment. Statements about OpenSees concern that converter/engine specifically; they do not establish overall native-solver section limitations. Existing Gill files and software files remain unchanged. Review the consolidated `SOFTWARE_FEATURES.md` before further modeling/tuning.

## Definitions and execution routes

`core/model.py:3716` defines `OPENSEES_CASE_DEFAULTS`; `LoadCase` follows at about 3767. `StructuralModel.save_to_file` stores type, pattern/factor pairs, `geom_nonlin`, `nl_params`, and `opensees` (about 606 onward). The corresponding loader restores those fields (about 1450). Internal units are SI, regardless of display units.

`app/dialogs/load_case_dialog.py` contains `LoadCaseManagerDialog` (add/copy/modify/delete cases), `LoadCaseDetailDialog` (case type, applied loads, initial/continued stiffness, geometry), `LoadApplicationControlDialog` (loading mode and paths), `NonlinearParametersDialog` (engine-specific controls), and `ResultsSavedDialog` (state retention). Case types exposed are Linear Static, Nonlinear Static, Modal, Response Spectrum, LTHA, and Buckling. A nonlinear-static case applies named load patterns with numeric scale factors; no arbitrary time-series/loading-function selector is attached to this case type.

`core/solver/linear_static/nonlinear_engine.py:791` detects `info.analysis_engine="opensees"` and immediately dispatches to `OS_OP.run_opensees_nonlinear_static`; the native iterative solver below that return does not execute. Thus storing a native field in an OpenSees model does not make it active. `app/solver_worker.py` orders dependencies and obtains prerequisite nonlinear cases (functions near 45 and 99; dispatch near 203/676). `core/api/engine.solve` saves the current model and lacks nonlinear-static dispatch; it is unsuitable for this add-only task.

## Loading modes, histories, and additional cases

| User-facing option | Saved field / implementation | Actual behavior and limits | Gill usage |
|---|---|---|---|
| Full Load | `nl_params.load_application`; OS_OP `run_nonlinear_static_chain` near 1399 | OpenSees LoadControl ramps all new case patterns proportionally. Defaults to factor 1. Native also supports proportional full loading. | AXIAL, ten steps |
| Load Path: Monotonic / History Table | `opensees.load_path_mode`, `load_history`, `load_steps`; dialog `_build_opensees_load_control` near 751 | OpenSees accepts absolute unitless factor targets, including negative factors. Steps per leg = ceil(abs(delta factor)*load_steps). An empty direct-file load history falls back to 1, while UI validates a nonempty history. No independent factor function per pattern within a static case. | Monotonic only; cyclic load-factor option unused |
| Displacement Control | `nl_params.disp_control_node_id`, `disp_control_dof`, `load_application`; OS_OP near 1444 | One monitored DOF. U1/U2/U3 and R1/R2/R3 map to OpenSees DOFs1–6. Missing node rejects the run. Empty case loads produce a unit conjugate load in the selected DOF. | Node2/U1, no explicit lateral load |
| Displacement Path: Single Target / History Table | `opensees.path_mode`, `disp_history`; `nl_params.disp_control_magnitude` | OpenSees history entries are absolute successive targets, starting from zero, not increments. The single magnitude is ignored in History Table mode. `step_size` sets maximum nominal increment; each leg is subdivided to land on its target. Native accepts the same block, or a direct `nl_params.disp_history`, and distributes `max_total_steps` over the whole path. | Full measured histories627/628/701; Single Target unused |
| Paste / Add / Delete / Generate history | dialog `_paste_history`, `_collect_history`, `_generate_history` | UI numeric lists are converted from displayed length to SI and rounded to12 decimals. Native UI requires a nonzero target; OpenSees UI requires a nonempty history. Rotational DOFs are selectable but magnitude/history controls still use length labels and length conversion; rotational entry units need explicit checking. | Saved histories used; method of entering them is not recoverable from MF |
| Zero Initial Conditions / Stiffness at End of Nonlinear Case | `nl_params.continue_from_case`; dialog near 993; OS_OP near 1949 | OpenSees builds one domain and walks predecessor cases; missing/nonlinear-type mismatch or circular chain rejects. Predecessor loads become constant with `ops.loadConst('-time',0)`. Target case fiber/integration settings build the domain for the whole chain. Native carries an explicit prior state; Updated Lagrangian large-displacement continuation is rejected, Corotational continuation supported. | AXIAL starts unstressed; Cyclic continues AXIAL |
| Extra nonlinear cases | same continuation mechanism and per-case patterns | Additional stages may ramp new loads after retaining prior state; they do not prescribe simultaneous independent axial and lateral histories in one static stage. Actual varying axial-load tests require sufficient source histories and a supported strategy; metadata P alone is insufficient. | No extra stages beyond AXIAL/Cyclic |
| Response/time-history/plot functions | root `functions`, `th_functions`, `plot_functions`, `reference_curves` | These lists are not read as nonlinear-static load histories by OS_OP. RSA/LTHA have separate direction/function rows in the load-case dialog. Reference curves support comparison, not excitation. | One spectrum function and one reference curve each; zero th/plot functions; spectrum unused by cyclic run |

`app/dialogs/protocol_dialog.py:16` invokes `core/opensees_port/load_protocols.py`. Available families are Monotonic, Symmetric cycles, Increasing amplitude, Drift-based (ACI374.1), and One-sided cycles. Inputs include target/amplitude/levels, cycles per level, starting sign, height, and drift percentages. The generator returns numbers in the displayed units; the load-case dialog stores SI displacements or unitless factors. These generators are available but do not replace the measured PEER displacement protocol in a replication.

Conjugate/generalized displacement control has a disabled checkbox with a “not implemented” tooltip. The implemented control is one DOF. A nonlinear-static “loading function” consisting of different simultaneous histories for several patterns was not found in the surveyed case schema, UI, or OS_OP runner; static histories are global case-factor or single-displacement target lists.

## Geometry, numerical controls, and genuine wiring

| Control | OpenSees wiring | Native path / UI distinction | Gill setting |
|---|---|---|---|
| None / P-Delta / Large Displacements | `run_opensees_nonlinear_static` near1964 chooses Linear/PDelta/Corotational transformation using the strongest geometry in the entire continuation chain | Native uses its own geometry/formulation; UI disables native formulation/Corotational-variant dropdowns under OpenSees | AXIAL saved P-Delta, Cyclic saved Large Displacements; whole chain actually Corotational |
| Native Corotational / Updated Lagrangian and Commercial / Strict Global Equilibrium variant | Ignored by OpenSees | Native `nonlinear_engine` reads formulation and corot_type near846; limitations above apply | Saved Corotational/Commercial values are inactive in OpenSees |
| Convergence Test | `_setup_solution` near1194 calls `ops.test` | UI exposes NormDispIncr, NormUnbalance, EnergyIncr; tolerance dimensions depend on selected test | NormDispIncr |
| Algorithm | `_setup_solution`, `_restore_primary_alg` | UI exposes Newton, ModifiedNewton, NewtonLineSearch, KrylovNewton, BFGS, Broyden; unavailable primary call falls back to Newton. Recovery tries additional algorithms independently | Cyclic Newton / NewtonLineSearch / KrylovNewton |
| Tolerance / Max Iterations | `opensees.tolerance`, `max_iter` | Native `iter_conv_tol`, `max_nr_iter` are separate controls; those native groups are disabled under OpenSees | Cyclic1e-8/1e-10/1e-8;200 iterations |
| Relax tolerance / ceiling | `opensees.relax_on_fail`, `relax_ceiling`; `_last_resort` near1230 | Recovery first tries strict ModifiedNewton-initial, KrylovNewton, NewtonLineSearch, Broyden8; then relaxed Newton/NewtonLineSearch at100x/10000x/1000000x multipliers, capped at ceiling for NormDispIncr/EnergyIncr, or up to10000x for other tests. Approximate steps are recorded. Recovery uses100 iterations strict and50 relaxed, so configured max_iter is not an absolute recovery budget | Gill2/3 explicitly enabled; Gill1 omits fields so current defaults enable relaxation |
| Automatic cutback and limits | `_robust_step` recursively halves; hardcoded max depth6, ladder depth4; planned path limit200000 | Native `auto_cutback`, `min_step_frac`, `max_step_attempts`, `max_total_steps` are not consulted by OpenSees. Native uses those fields through its step controller | Saved native200 total steps does not cap Gill OpenSees histories |
| Displacement Control Tolerance | Ignored; UI explicitly disables it under OpenSees | Native adds an absolute monitored-displacement error gate to residual convergence | Saved1e-6 inactive |
| Native event stepping, lumping tolerance/probes, finite-difference tangent, line search, hinge snap/scope, stop-on-fiber-failure, residual stiffness, continue-after-failure | Ignored by OpenSees because native nonlinear path does not run | Native has active event/cutback/tangent/line-search/hinge behaviors under their applicable geometry/material conditions. Several other UI fields are explicitly marked not wired: max events, use iteration, max constant-stiffness iterations, target-force controls. Do not transplant them as OpenSees tuning parameters | Stored native defaults, including hinge_snap=True, are inactive in the Gill OpenSees run |
| Fiber Size Ratio / Lobatto points / HingeRadau / hinge length | Passed into `enable_nonlinear` and `NonlinearSectionBuilder` | UI correctly disables point count for HingeRadau and enables hinge length only for HingeRadau. Target ratio gives cell size, not total fiber count | Ratio16; HingeRadau; Gill1Lp0.096m, Gill2/3auto |
| Bar-slip section and series shear spring | Target case settings build springs at eligible supported ends, `OS_OP._nl_end_springs` near1057 | Slip concrete stiff/full/scaled, Bond_SP01 pinching/hardening/yield/ultimate multipliers, and shear stiffness/yield/pinching/damage controls are real OpenSees settings. Applicability depends on topology | Both on; Gill1full-slip concrete, Gill2/3scaled; slip yield scale0.75 onlyGill3; shear pinching0.5/0.5 |
| Safety check | In displacement control, vertical reaction compared with starting reaction; drift beyond0.1% stops | Does not represent a measured varying-axial-load protocol | Enabled |

## Result retention, completion, and force conventions

`ResultsSavedDialog` offers Final State Only / Multiple States and maximum/all-step retention. OpenSees reads target `results_saved` and `max_saved_states`; zero means all structural states, positive caps save stride and final selection. Full displacement/base-reaction history is gathered independently of state thinning. Detailed hinge snapshots additionally use an internal150-save stride. `min_saved_states` is not used by this OpenSees path; “save positive increments only” is saved but explicitly not implemented. All Gill models request Multiple States/all steps and save positive-only=True in Cyclic, which does not remove negative branches.

`run_opensees_nonlinear_static` writes JSON and derived `_history.csv`. Its return True and “analysis complete” message can follow an early nonconvergence stop. Check `info.failed_steps`, `relaxed_steps`, warnings, and coverage before accepting a comparison. Last-case failure preserves converged partial results; predecessor failure rejects continuation. A load-controlled last case captures states but does not construct the displacement-history curve used by the displacement-controlled output route.

`OS_OP._base_reaction_vec` sums moments about the global origin, including r×F. Gill bases are translated to x=12m, so raw summed My includes a large axial-force offset moment. A future PEER Feff=Mbase/L comparison must first obtain moment about the specimen base, not divide origin-referenced summed My directly by L. Pure lateral Shear comparison uses the appropriate negative base-reaction component. The source quantity must be selected from PEER P-D metadata; see `PEER_SOURCE_FORMAT.txt`.

## Verification recorded

Read the listed source/functions and all three saved Gill case blocks. Confirmed4 cases each (DEAD,MODAL,AXIAL,Cyclic), only AXIAL→Cyclic participates in cyclic continuation, exact history counts627/628/701, one saved spectrum/reference curve each, and no time-history/plot functions. No GUI execution, model modification, solver run, dependency installation, or git mutation was performed for this survey.
