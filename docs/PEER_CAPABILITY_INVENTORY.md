# OpenCivil capability inventory for PEER-style columns — 2026-11-14

2026-11-15 update: longitudinal `fu=0` now uses the
[documented exact yield plateau](LONGITUDINAL_STEEL_MISSING_FU.md), retaining
the missing strength and stored catalog selection. Earlier universal `fu>fy`
adapter restrictions below describe the measured-fu/historical route; measured
conversion is unchanged. The [re-screen](PEER_MISSING_FU_RESCREEN.md) reports
the affected reference-only and strict-route populations.

Inventory with general-feature updates below, not a claim that every feature reproduces a specimen.
No analysis parameters or materials changed. No new analyses/campaigns ran for
this inventory. All 16 catalog emitters were checked with a recording stub only.
Subsequent feature verification used only fixed Gill 3/B7 regression replays;
see [regular octagonal sections](OCTAGONAL_SECTIONS.md),
[reference conversions](REFERENCE_FORCE_CONVERSION.md) and
[validity diagnostics](FIBER_VALIDITY_DIAGNOSTICS.md). Original eligibility
matrices remain snapshots and were not silently regenerated.

**Supported** means implemented in the stated route; **Partial** means the stated
restriction or missing automatic mapping applies; **Not supported** means that
capability is absent from the inspected app route. OpenSees itself offers more
than this app exposes. Native custom fibers are a separate route and do not
instantiate the OpenSees catalog. Files below are relative to the repository.

For the provenance/default audit see [PEER_BUILDER_INPUT_AUDIT.md](PEER_BUILDER_INPUT_AUDIT.md).

**1. OpenSees concrete material catalog — complete list**

Shared context notation: `f` is negative cover fc or calculated core fcc; `e0`
is negative chosen cover peak strain or calculated core peak strain; `ecu` is
chosen cover endpoint/calculated core endpoint; `E` is the chosen/derived modulus.
`ft0` is empirical tensile strength, and `et0=11ft0/E`. `e20` is the independent
confinement strain at 20% strength, when provided. PEER measures fc, not these
complete material definitions. The builder fills the missing quantities using
geometry, Mander calculations and assumed strain/modulus inputs; catalog
override dictionaries default empty. Original PEER builder selects Concrete04.

| Status | Catalog entry | Required/emitted parameters and current defaults | What PEER builder fills | File/module |
|---|---|---|---|---|
| Supported | Concrete04 | `f,e0,ecu,E,ft,et`; ft=ft0,et=et0. Explicit ft override recalculates et=11ft/E. Compression stress becomes zero beyond ecu. | Measured fc; derived fcc/core strains, assumed cover strains/E, empirical tension. | `core/opensees_port/os_materials.py:44,110`; context `os_nonlinear.py:179` |
| Supported | Concrete01 | `f,e0,fpcu,epsU`; fpcu=.2f, epsU=e20 if available else ecu. No tension; assigned E not emitted. | Same strength/strain context; residual ratio is assumed. | `os_materials.py:53,115` |
| Supported | Concrete02 | `f,e0,fpcu,epsU,lam,ft,Ets`; .2f,e20/ecu,.1,ft0,ft0/max(et0−ft0/E,1e−9). | Same context; residual/unloading/tension are chosen/formula values. | `os_materials.py:59,121` |
| Supported | ConcreteCM | `f,e0,E,rc,xcrn,ft,ft/E,rt,xcrp`; rc=E/(E−f/e0),xcrn2.3,ft0,rt1.2,xcrp10000. No ecu argument. | Strength and derived peak/modulus; default shape coefficients. | `os_materials.py:70,129` |
| Supported | Concrete06 | `f,e0,n,k,alpha1,ft,et,b,alpha2`; n=Ee0/(Ee0−f),k=.67+abs(f)[MPa]/62,alpha1.32,ft0,et=ft0/E,b4,alpha2=1. No ecu argument. | Context plus formula/default exponents; no measured shape/damage parameters. | `os_materials.py:79,137` |
| Supported | ConcreteD | `f,e0,ft,et,E,alphac,alphat`; ft0,et=2ft0/E,alphac=alphat=1. No ecu argument. | Strength/modulus context plus assumed damage/tension parameters. | `os_materials.py:98,149` |
| Supported | Concrete07 | `f,e0,E,ft,et,xp,xn,r`; ft0,ft0/E,xp2,xn2.3,r=E/(E−f/e0). No ecu argument. | Context plus default shape coefficients. | `os_materials.py:88,157` |
| Partial | ConfinementEnvelope | Full calculated strain/stress envelope arrays, emitted as ElasticMultiLinear. No extra catalog controls. Reversible, zero hysteretic dissipation. | Builder can select it and calculator samples envelope; reference feature rather than a dissipative cyclic model. | `os_materials.py:107,165`; `os_nonlinear.py:247` |

The seven concrete laws are implemented for valid contexts; PEER material-input
completion remains partial for every law. Concrete01/02 initial tangent is
`2f/e0`, not the assigned E. ConcreteCM/06/07/D have no imposed core-ecu cutoff.
Overriding ft alone does not recalculate auto Ets in Concrete02, or auto et in
Concrete06/07/D; coupled overrides must be supplied consistently. User Defined
OpenSees curve conversion remains disabled/unsupported. The reference envelope
does not make arbitrary user-curve conversion available.

**2. OpenSees steel catalog, options and limits — complete list**

Shared context: PEER provides fy/fu when present; Es=200 GPa, esh=.015, eu=.09 and
Park reference backbone are builder assumptions. `ey=fy/Es`;
`bauto=max((fu−fy)/max(eu−ey,1e−9)/Es,1e−4)`. ReinforcingSteel Esh is a law-to-law
fit to the chosen Park/Simple backbone. The ordinary section adapter requires
fy>0,Es>0,fu>fy,eu>esh before selecting any steel law, including simple laws whose
OpenSees constructor does not need fu. PEER baseline selects ReinforcingSteel.

| Status | Model/option | Required/emitted parameters | Defaults, PEER fill and active limits | File/module |
|---|---|---|---|---|
| Supported | ReinforcingSteel | `fy,fu,Es,Esh,esh,eu` | Measured strengths; assumed Es/strains; Esh fit to assumed backbone. Buckling/fatigue/isotropic options off by default. Own cyclic law; no additional MinMax unless enabled. | `core/opensees_port/os_materials.py:177,224`; `os_nonlinear.py:271` |
| Supported | Steel02 | `fy,Es,b,R0,cR1,cR2,a1,a2,a3,a4` | bauto,R0=18.5,cR1=.925,cR2=.15,a1=a3=0,a2=a4=1. No intrinsic fu/eu cutoff; rupture wrapper default off. | `os_materials.py:192,240` |
| Supported | Steel01 | `fy,Es,b` | bauto. Catalog exposes no isotropic-hardening option. Unlimited postyield branch; wrapper off by default. | `os_materials.py:188,249` |
| Partial | Steel4 | `fy,Es,-kin,b,R0,r1,r2` | Kinematic subset only: bauto,R0=20,r1=.9,r2=.15. Other OpenSees Steel4 options not exposed. | `os_materials.py:197,254` |
| Partial | SteelMPF | `fy+,fy−,Es,b+,b−,R0,cR1,cR2` | fy+/fy− equal; b+/b− equal bauto,R0=20,cR1=.925,cR2=.15. Asymmetric strengths/hardening not exposed. | `os_materials.py:200,260` |
| Supported | Hardening | `Es,fy,H_iso,H_kin` | Hiso0,Hkin=bEs/(1−b) if blank,b=bauto. No fracture unless wrapper enabled. | `os_materials.py:204,269` |
| Supported | ElasticPP | `Es,ey` | ey=fy/Es, symmetric perfect plasticity; no intrinsic rupture. | `os_materials.py:210,276` |
| Supported | Hysteretic | ±points `(fy,ey),(fu,eu),(s3,e3)`,pinchX,pinchY,damage1,damage2,beta | s3_ratio1,e3_mult1.5,pinchX/Y1,damage1/2=0,beta0; symmetry imposed. fu/eu are envelope points, not automatically a fracture cutoff. | `os_materials.py:213,280` |
| Supported | ReinforcingSteel GA buckling | `-GABuck lsr,beta,r,gama` | Buckling selector default None; lsr6,beta1,r.8,gama.5. lsr is not derived automatically from tie spacing/db. | `os_materials.py:180,224` |
| Supported | ReinforcingSteel DM buckling | `-DMBuck lsr,alpha` | Default off; lsr6,alpha1. | Same |
| Supported | ReinforcingSteel fatigue | `-CMFatigue Cf,alpha_f,Cd` | Default false; Cf.26,alpha_f.506,Cd.389. Damage observations may prompt a trial, not measured coefficients. | Same |
| Supported | ReinforcingSteel isotropic hardening | `-IsoHard a1,limit` | Default false; a1=4.3,limit=.01. | Same |
| Supported | MinMax steel strain wrapper | Underlying law, `-min −eu,-max eu` | `os_rupture=false` by default, including B7. Any selected steel law can be wrapped; chosen eu is not a measured fracture strain. | `os_materials.py:307` |
| Supported | PathIndependent wrapper | Underlying law tag | Elastic hysteresis choice; removes path dependence. Default concrete Takeda/rebar Kinematic leave it off. | `os_nonlinear.py:85,610` |
| Not supported | Arbitrary User Defined OpenSees material conversion | — | Disabled; native User Defined/Takeda fibers are a different route. | `os_nonlinear.py:390`; `app/dialogs/material_dialog.py` |

PEER builders can select all catalog entries and supply supported override keys;
their automatic filling of required steel behavior is partial. Catalog entries
outside the eight above and unrestricted OpenSees constructor options are not
part of this app inventory. Bond_SP01, ENT and elastic aggregator materials are
mechanism/auxiliary materials, addressed below rather than counted as steel laws.

**3. Confinement models and all nine PEER tie-layout codes**

This table marks full-topology support. Each row also states what the automatic
PEER mapper actually does; an accepted broad description can lose topology.
Paths accepted by the independent calculators are closed physical hoops, share
one size/material/pitch, and must include every hoop. Explicit paths do not
automatically add an outer rectangle. Open U/J anchorage is not represented.

| Status | Model/layout | Current confinement treatment | PEER automatic treatment | File/module |
|---|---|---|---|---|
| Supported | Mander calculator | R/RO layout/count pressure and hoop/spiral circular pressure; ignores explicit paths/support stations. | Default calculator, not swept by historical harness. | `core/mander_model.py:239,276`; `os_nonlinear.py:132` |
| Supported | Modified Kent–Park calculator | Rectangular core only; total actual transverse steel volume and core-width convention; no Mander ke. | Available in current material dialog; PEER builder does not have a confinement-selector parameter. | `core/opensees_port/os_confinement.py:79,321` |
| Supported | Saatcioglu–Razvi calculator | Rectangular directional pressure with support reduction; circular uniform pressure, k2=1. | Same selector limitation in current builder. | `os_confinement.py:120,321` |
| Supported | R: perimeter rectangle | Mander count/ke; MKP volume; SR volume and compatible supported-bar stations. | Description containing rectangular → rect. One reported shear-leg count copied to both directions. | `os_confinement.py:262,286`; mapper `build_peer_models_v2.py:217` |
| Partial | I: interlocking only | No distinct I selector. Mander reduces to count math; MKP actual closed I paths through RI/custom interface; SR additionally needs both face support lists. | Interlocking → rect_interlocking, without distinguishing I from RI; paths not imported. | Same; `reinforcement_geometry.py:106` |
| Partial | RI: perimeter plus interlocking | Mander topology incomplete/count method. MKP supported with every explicit hoop; SR supported with paths plus both face support lists. | rect_interlocking; geometry/support details absent. Current MKP/SR reject incomplete imported geometry. | `os_confinement.py:262,286` |
| Not supported | RU: rectangle plus U-bars | No U anchorage/open-bar confinement model. | May map rectangular wording to rect, losing U-bars. | Mapper above; `os_confinement.py:265` layout gate |
| Not supported | RJ: rectangle with J-hooks | No J-hook anchorage model. Straight schematic cross-ties do not provide it. | May map to rect, losing J details. | Same |
| Partial | RD: rectangle plus diagonal ties | No named RD method. Actual balanced closed diagonals can use MKP/SR custom paths; SR needs supports. Three-by-three RO becomes rectangle plus diamond, a special geometric case. Mander has no general RD-path calculation. | Usually rectangular wording → rect, losing diagonals. | `reinforcement_geometry.py:27`; `os_confinement.py:201` |
| Supported | RO: rectangle plus octagon | Mander legacy analytic length/count treatment; MKP reconstructs actual outer+octagon; SR uses that geometry and inferred supports. Requires≥3 bars per face. Mander unequal-face mapping differs from physical drawing. | Octagonal wording → rect_octagonal; geometry reconstructed from counts. Mander can fall back to rect with warning when counts insufficient. | `mander_model.py:208,327`; `reinforcement_geometry.py:27` |
| Not supported | RIJ: rectangle/interlocking/J-hooks | Closed RI portion can be entered; complete J anchorage topology/mechanics absent. | Interlocking wording → RI category, dropping J. | Mapper/layout gate above |
| Not supported | UJ: U-bars with J-hooks | Open U/J geometry and anchorage mechanics absent. | No matching category → route error. | Same |

Effective confinement rules:

- **Mander:** R directional rho from legs/At/pitch/core dimensions; RO has a
  special direction-cosine length formula. `fl_i=ke*rho_i*fyh`. ke uses unsupported
  gap and vertical-spacing factors divided by `1−rho_long`; current gap convention
  uses tie diameter as a longitudinal-gap surrogate. Rectangular fcc uses the
  Willam–Warnke surface with pressures capped at .282fc. Circular
  `fl=.5ke*rho_s*fyh`; hoop vertical factor squared, spiral factor linear.
- **MKP:** `K=1+rho_s*fyh/fc`, directly from total steel volume; the rectangular
  implementation uses min(bc,hc) as core width. No effective-pressure/ke step.
- **SR:** `fl_i=rho_i*fyh`; `k2_i=min(1,.26sqrt((dim/s)(dim/sl_i)/(fl_i in MPa)))`;
  `fle_i=k2_i*fl_i`, then face-width weighted mean. Nonuniform supports use the
  largest gap. R/RO compatible support stations derive automatically; explicit
  I/RI needs both lists. Circular `fl=.5rho_s*fyh`,k2=1 for hoop or spiral.
- **Independent custom paths:** each segment contributes steel area×length×squared
  direction cosine/(pitch×core area); directions sum to total volume ratio.
  Invalid/unbalanced polygons are rejected. This geometric extension is not a
  topology-specific experimental validation claim.

Geometry details: [CONFINEMENT.md](../core/opensees_port/CONFINEMENT.md). Current
confinement selectors are Mander, ModifiedKentPark and SaatciogluRazvi. The
historical PEER search predates the additional calculators and did not sweep them.

**4. Reinforcement data**

| Status | Feature | Current app support and automatic PEER mapping | File/module |
|---|---|---|---|
| Supported | Uniform rectangular perimeter bars | Independent face counts, symmetric even spacing, one size/material. PEER standard route fills it. | `core/properties.py:188`; `os_nonlinear.py:516` |
| Partial | Corner/intermediate sizes differ | Ordinary OS column cannot; native custom per-fiber areas and native rectangular PEER builder preserve them. | `app/dialogs/hinge_dialog.py:831`; `validation/peer/build_peer_native.py:135` |
| Partial | Corner/intermediate steels differ | Ordinary OS column cannot; native custom rows/native PEER rectangle use distinct materials. No transfer of OS catalog to native. | Same; `core/solver/linear_static/fiber_section.py:218` |
| Partial | Directional covers differ | Ordinary OS column has one clear cover; native PEER rectangle allows separate directional covers, symmetric opposite faces. | `os_nonlinear.py:516`; `build_peer_native.py:89,135` |
| Supported | Cover convention conversion | Rectangle source outside-tie cover; circle hoop-centre cover → outside-tie cover by dt/2. Actual bar placement adds tie diameter and half longitudinal diameter. | `build_peer_models_v2.py:210,232`; `os_nonlinear.py:520` |
| Supported | Independent effective tie-leg counts | OpenSees accepts real directional steel quantities; support gaps retain nearest-integer geometry. Importer passes reported 3.4 through; native/shear conventions unchanged. | `core/mander_model.py`; `app/dialogs/reinforcement_dialog.py`; `core/opensees_port/CONFINEMENT.md` |
| Partial | Multiple hoops/support stations | Closed same-size paths and optional supported-bar indices; MKP/SR consume geometry, Mander ignores paths/stations. | `core/reinforcement_geometry.py`; `os_confinement.py:201` |
| Partial | Close/wide spacing regions | One size/pitch per section; different manual sections/members possible. No automatic regional import, hoop-set counts or regional evolution. | `properties.py:188`; `build_peer_models_v2.py:214` |
| Not supported | Different sizes/materials on individual hoops in one section | Path schema shares size/material/pitch. | `os_confinement.py:321`; `properties.py` |
| Not supported | Lap-splice splitting/pullout | No explicit splice geometry/failure law; Bond_SP01 is anchorage strain penetration, not splice response. Source comments can block automatic route. | `build_peer_models_v2.py:240`; `os_nonlinear.py:312` |
| Not supported | Tie untying/fracture and evolving confinement loss | No cyclic transverse fibers, failure state or pressure update after hoop failure. Concrete strain limits are different criteria. | `os_nonlinear.py` section construction |
| Partial | Arbitrary bar coordinates/multiple rings | Native custom fibers allow individual coordinates/areas/materials; standard OS columns and automatic PEER circular route use one uniform ring/perimeter. | `hinge_dialog.py:831`; `os_nonlinear.py:516` |

**5. Section shapes and circular confinement form**

| Status | Shape/form | Route and limit | File/module |
|---|---|---|---|
| Supported | Rectangular/square gross section with standard ties | Ordinary OS fiber section and native automatic/custom routes. | `os_nonlinear.py:425,516`; `build_peer_models_v2.py:194` |
| Supported | Circular gross section, one longitudinal ring | Ordinary OS and native circular builder. Requires actual circular shape, not just a Spiral dataset label. | `os_nonlinear.py:425,543`; `build_peer_native_circular.py:52` |
| Supported | Regular octagonal gross section | General editor, serialization and OS fibers with circular core and exact outer-cap areas; importer stores regularity/flat-to-flat assumptions. Required cage/FEM inputs must be available; native automatic fibers unavailable. | `core/octagonal_geometry.py`; `core/properties.py`; `os_nonlinear.py`; `build_peer_models_v2.py`; [details](OCTAGONAL_SECTIONS.md) |
| Partial | Square/octagonal gross section with circular spiral core | Regular octagon is supported with circular core/annulus and unconfined outer caps. Square gross sections with circular cages still need custom mapping. | Same files and existing square shape gates |
| Supported | Circular hoop confinement | Mander distinct hoop efficiency; SR uniform pressure k2=1; MKP rejects circular. Manual selector exists. | `mander_model.py:239`; `os_confinement.py:370` |
| Partial | Continuous spiral confinement | Mander distinct spiral efficiency; SR same uniform pressure as hoops; MKP unsupported. PEER broad Spiral tag does not establish fabrication; builder uses acknowledged hypothesis. | Same; `build_peer_models_v7.py:57,104` |
| Partial | Arbitrary/hollow/nonuniform section fibers | Native user fibers possible with supplied geometry; no automatic ordinary OS or PEER mapper. | `hinge_dialog.py:831`; `fiber_section.py:218` |

**6. Elements and integration**

| Status | Feature | Current behavior/defaults | File/module |
|---|---|---|---|
| Supported | Force-based nonlinear member | forceBeamColumn with axial/biaxial fiber section and local iterations50/1e−12. | `os_nonlinear.py:870` |
| Not supported | Displacement-based nonlinear member | No dispBeamColumn emitter or formulation selector in current app route. | `os_nonlinear.py`; `OS_OP.py`; `load_case_dialog.py` |
| Supported | Lobatto | 2–20 points in GUI; normal case default5. Whole-member integration; hinge-length input inactive. | `load_case_dialog.py:238`; `os_nonlinear.py:655` |
| Partial | HingeRadau | Fixed6 points; point-count input disabled. Same nonlinear fiber section at ends and interior; interior is not explicitly elastic despite UI “elastic-like” wording. | `os_nonlinear.py:760,776`; `load_case_dialog.py:320` |
| Supported | Automatic/user hinge length | Zero=auto; with slip-parameter context, k=min(.2(fu/fy−1),.08),Lp=kL; add .022fy[MPa]db when separate slip off. Without that context Lp=.08L. User value overrides. | `os_nonlinear.py:324,768`; `OS_OP.py:1102` |
| Partial | Unequal end hinge lengths | Builder accepts separate Lpi/Lpj; GUI supplies same scalar to both. | `os_nonlinear.py:758`; `OS_OP.py:1102` |
| Partial | Defaults across entry points | Normal case: Lobatto5,slip off,fiber16. Direct enable_nonlinear: Radau/slip on. PEER builder: Radau/slip off,fiber12 in V4+. Target saved case block wins. | `OS_OP.py:1012,1027`; `build_peer_models.py:250`; V4:24 |
| Supported | Point/strain history recording | Actual locations/weights and every accepted-step section d/f when Multiple States requested; fiber snapshots thinned. Hinge length recorded from Radau endpoint weight. | `os_hinge_results.py:108,180` |
| Partial | Native finite fiber hinge | Deformation-controlled P–M2–M3; absolute/relative length. First hinge assignment per member only; manually split for multiple hinges. Native fiber history correction uses P-Delta, not native Large Displacements. | `hinge_loader.py:130`; `nonlinear_engine.py:550` |

The displayed B7 run is forceBeamColumn/Lobatto3. Its 500 mm member has endpoint
weights83.333 mm; that is an integration weight, not an assigned HingeRadau Lp.

**7. Geometry and loading**

| Status | Feature/test configuration | Generic app capability versus PEER mapper | File/module |
|---|---|---|---|
| Supported | P-Δ | OpenSees PDelta transformation; PEER selectable. | `OS_OP.py:1971` |
| Supported | Corotational/large displacement | Corotational transformation includes geometric effects; strongest setting over continuation chain used. PEER default Large Displacements. | Same |
| Supported | Constant axial preload | AXIAL solved then loadConst; Cyclic uses same domain/material state and retained P. | `OS_OP.py:1579`; `build_peer_models_v2.py:444` |
| Supported | Signed axial force | V3+ parses signed P; nodal fz=−P. Negative P is tension, not clamped. | `build_peer_models_v3.py:24` |
| Supported | Signed displacement-history loading | Chronological absolute targets for one monitored DOF; subdivided by step size. Full-load proportional factor history also exists. | `OS_OP.py:1406,1472` |
| Partial | Simultaneous independent P and lateral histories | Staged patterns/cases exist, but no independent synchronized axial-history/lateral-displacement controller in this static PEER scaffold. | `OS_OP.py` nonlinear chain; builders |
| Supported | Equivalent cantilever scaffold | Fully fixed origin/base, free control top, L-Inflection used. Supports PEER equivalent curves, not necessarily complete physical apparatus. | `build_peer_models_v2.py:395` |
| Partial | Physical double cantilever/double curvature | Generic frame/restraint modeling possible; configuration text does not change automatic cantilever scaffold. No automatic two-end slip/shear insertion. | `OS_OP.py:1060`; builder:395 |
| Partial | Physical double-ended configuration | Nodes/restraints and manual segmentation possible; no PEER configuration-code boundary mapper. | Same; `core/model.py` |
| Partial | Flexible base | Manual elastic joint springs supported; within translation/rotation blocks coupling exists, translation–rotation coupling dropped with warning. PEER compliance not imported/inferred. | `OS_OP.py:194` |
| Partial | Hammerhead/loading assembly | Frame/rigid-link modeling primitives available; no automatic hammerhead geometry/force transformation from record label. | `OS_OP.py` build_model/constraints; builders |
| Not supported | Automatic L-Top/L-Bottom apparatus reconstruction | Fields are not parsed structurally or used for ram/test geometry. | `build_peer_models_v2.py:148`; scraper retains text |
| Partial | Changed axial load after damage | Staged loads possible if values/boundaries supplied. Exact guards reject three known records lacking the required schedule/compliance; not a claim staged loading is absent. | `peer_loading_detail_guard.py:24`; `build_peer_models_v7.py:76` |
| Partial | Axial ram/follower geometry | Corotational members exist; no PEER-specific actuator reconstruction from configuration/arm lengths. | `OS_OP.py`; PEER builders |

**8. Deformation and failure mechanisms**

| Status | Mechanism | Current implementation/limit | File/module |
|---|---|---|---|
| Supported | Axial–biaxial flexure interaction | Common section axial strain/two curvatures; summed concrete/bar stresses carry forces and moments. | `os_nonlinear.py` fiber section; `os_hinge_results.py:180` |
| Supported | Elastic member shear/torsion | GA elastic shear aggregators plus GJ torsion; no nonlinear fiber shear damage. | `os_nonlinear.py:650` |
| Partial | Bar strain penetration/slip | Bond_SP01 zeroLengthSection; empirical sy from db/fy/fu/fc,chosen b/R/sy/su multipliers. Automatic insertion requires exactly one fully translation-restrained end; no general two-ended/joint/flexible-base insertion. | `os_nonlinear.py:312,704`; `OS_OP.py:1060` |
| Supported | Slip concrete choices | Stiff ENT(Ec/Lsp), full member strain law, or scaled nonlinear law. Baseline stiff. | `os_nonlinear.py:704` |
| Partial | Nonlinear series shear spring | Rectangular auto Vc(P)+Vs,uncracked/cracked stiffness,Hysteretic pinching/damage/hardening. Independent local y/z springs; same support-insertion limit as slip. | `os_nonlinear.py:796,840` |
| Not supported | Direct coupled shear–flexure degradation | No law updates shear strength/stiffness using evolving core/flexural damage; spring P input stays supplied constant. Series global equilibrium is not that coupling. | `os_nonlinear.py:796,824` |
| Partial | Drift decomposition | Spring-node relative motions provide slip/shear; flexure=total−slip−shear includes member elastic shear/P-Δ. Not an independent pure-flexure integral/general virtual-work decomposition. | `os_drift_events.py:173` |
| Partial | Damage events | Committed model strain crossings at end integration points, inspected every accepted step; not source-observed damage. Core/cover thresholds and bar yield recorded; bar hardening and ultimate checks tension-only. No physical validity stop from “converged.” | `os_drift_events.py:139,197,219` |
| Supported | Ultimate-strain validity diagnostics | All recorded integration sections: core compression ultimate (sole concrete without core), steel ultimate in either sign. Cover/tension excluded. Permanent marker and default-OFF valid-range metrics; missing frozen inputs leave filtering unavailable. | `core/fiber_validity.py`; [details](FIBER_VALIDITY_DIAGNOSTICS.md) |
| Partial | Failure-label mechanism priority | V6 shear/slip labels may enable hypotheses for rectangles; labels do not supply envelopes/anchorage/damage parameters. | `build_peer_models_v6.py:20` |
| Not supported | Explicit splice/hoop failure interaction | No lap-splice splitting/pullout, tie-untying/fracture or evolving confinement-pressure state. | Section/mechanism construction above |

**9. PEER importer: read, retained, ignored**

| Status | Record fields | What happens now | File/module |
|---|---|---|---|
| Supported | Full readable record | Scraper stores metadata text/resources per specimen, not raw HTML/configuration attributes. | `validation/peer/scrape_peer.py:84` |
| Supported | Reference specimen metadata/conversion | P-D label, P, Lmeas, L-Inflection, raw arms, explicit arm unit and configuration persist. Feff and eligible III/IV conversions operate on reference data only. | `core/reference_curve.py`; `reference_curve_import_dialog.py`; [details](REFERENCE_FORCE_CONVERSION.md) |
| Supported | Opaque specimen metadata persistence | GUI save/load preserves the entire peer_validation block unchanged, including unknown fields. Stored configuration is not applied to boundary conditions or analysis. | `core/model.py` |
| Supported | Concrete/steel strengths | Reads fc,transverse fy/fu,corner/intermediate fy/fu where available; rejects or uses documented missing-data route. | `build_peer_models_v2.py:170` |
| Partial | Dimensions/bar counts/diameters/directional covers | Reads rectangular/circular values; standard OS rejects mixed bars/steels/unequal covers, native rectangle can preserve them. | Builder:194; `build_peer_native.py:73` |
| Supported | L-Inflection | Used as equivalent cantilever span. | Builder:161,395 |
| Partial | L-Measured in campaign builder | Parsed but not applied to geometry/general campaign persistence; new correction separately persists it per reference. | Builder:162; `reference_curve.py` |
| Partial | L-Top,L-Bottom,configuration | Arms/configuration persist per reference; arm units require explicit choice. No automatic rig or numeric configuration-code reconstruction. | `core/reference_curve.py`; builder/source scraper |
| Partial | Tie type/legs/close diameter and pitch | First values read; broad word mapping octagonal→RO,interlocking→RI,rectangular→R; one leg count repeated both directions. Actual interlocking paths not imported. | Builder:214 |
| Not supported | Hoop-set count,wide-region data,reported tie ratio | External text retained; no regional structured analysis application. | Builder:214 |
| Supported | Chronological first two FD columns | Header/padding handling,count verification/refetch gate; pairs retained without sorting/filling/trimming. Generic curve editor supports selected columns/units. | Builder:84,119; `core/reference_curve.py:36` |
| Partial | Additional FD columns,including axial history | Campaign logs extras but does not drive synchronized P-history from them; reference editor retains selected x/y only. | Builder:84; `OS_OP.py` chain |
| Partial | Failure type/damage observations | Some labels/positive observations prioritize bounded trials; not imposed as material thresholds or source damage markers in solver event record. | `build_peer_models_v6.py`; `tune_peer_models_v3.py:378`; `os_drift_events.py` |
| Partial | Spiral versus hoop fabrication evidence | Broad Spiral category selects a hypothesis; V7 records uncertainty. Explicit native form override must not contradict source. | `build_peer_models_v7.py:57`; `build_peer_native_circular.py:94` |
| Not supported | Splice/eccentric/biaxial/hollow/multiple-ring automatic reconstruction | Comments/shape can block automatic route; native manual geometry may cover some, but no automatic faithful protocol/mechanism mapping. | Builder:240; native metadata gates |

Reference metadata and the opaque campaign-provenance block now round-trip.
Neither applies specimen-specific data automatically to analysis. Existing
eligibility/campaign summaries retain their historical populations and decisions.

**10. Earlier regression/tuning harness**

This was a bounded sequential catalog and coordinate search, not an exhaustive
Cartesian product. Each child changed one effective input relative to a selected
parent, allowing retained choices to accumulate. Candidate presence is not proof
of execution or full catalog coverage. The completed campaign is not restarted.

| Status | Harness capability | Actual search/scoring/limitation | File/module |
|---|---|---|---|
| Supported | Original catalog/coordinate search | Eight historical steel and seven concrete laws (ConfinementEnvelope added later); then optional coordinate rounds, default40 trials/120s trial/two rounds. | `tune_peer_models.py:277` |
| Supported | Original physical/model candidates | Slip/shear on/off;r1.5/2/3/4;rho scale.6/.8/1/1.2/1.4;εc0.0015/.002/.0025;εcu.0035/.005/.008;Es180/200/220GPa;εsh.008/.015/.025;εsu.06/.09/.12;slipR.3/.5/.8,b.2/.3/.5,sy multiplier.7/1/1.3. | Same |
| Supported | Original numerical candidates | Lobatto/Radau;points3/5/7;fiber12/16/24;NewtonLineSearch/KrylovNewton. Inactive point/slip choices skipped. | Same |
| Supported | Later bounded search | Shared25 trials/1800s specimen; eventually120s/trial; complete full-curve<5% early stop. Catalog trial then selected strain,confinement,mesh,slip,shear,buckling/fatigue candidates within budget. | `tune_peer_models_v2/v3/v4/v5/v6.py` |
| Supported | Later extra candidates | rho.8/1.2;r1.5/3;εc0.0015/.0025;εcu.008;εsh.008;εsu.12;slip sy×.75/R.3;shear k×.7,Vy×1.2,pinchX.3,damage2.05;DM/fatigue/rupture switches when observations trigger;mesh policies12,8/18. | V3:378; V5:145 |
| Partial | Catalog coverage | Attempts may fail/preflight/time out; budgets/early stop can prevent remaining laws. Current catalog breadth was not historically all executed, and Mander/MKP/SR selector was not swept. | V5 threshold skips; `material_coverage_audits/` |
| Supported | Chronological force score | Matches experimental displacement targets in chronological branches without sorting/extrapolation; RMSE normalized by maximum absolute experimental force. Incomplete paths not scored. | `peer_metrics.py:5`; `peer_metrics_v2.py:6` |
| Supported | Force observable selection | Shear provided→base shear;Feff provided→support moment/L. V3 worker shifts aggregate moment to support first. Historical harness is not changed by the new reference checkbox. | `run_peer_trial_compact_v3.py:83`; `peer_metrics_v2.py:13` |
| Supported | Dissipated-energy score | Absolute closed-loop work between same-direction crossings of initial displacement; terminal open work excluded. Error=abs(model−test)/test. | `peer_metrics.py:59` |
| Supported | Selection rule evolution | Original objective=max(force error,energy error),both≤20%. Later curve≤20% determines eligibility; energy ranks eligible candidates via max errors, then curve. Ineligible rank primarily curve; incomplete last. | `peer_metrics.py`; `peer_metrics_v2.py:48` |
| Supported | Source/provenance protection | One-change parent logs,source hashes,emission records; add-only trials; incomplete-source refetch once,then block; no fabricated measurements. | `tune_peer_models_v3.py`; `build_peer_models_v2.py:119` |
| Partial | Native fallback search | Rect/circle custom fibers with mixed-bar support; Mander/Park/Simple/User Defined/Takeda rather than OS catalog. Hinge ratios.04/.08/.16/.32/.6/1;core-tail×.75/1/1.25/2;tie εsu.06/.09/.12;mesh/history/numerical choices. | `tune_peer_native_history_v2.py:242`; circular equivalent |
| Not supported | Exhaustive independent multivariable optimization | No full Cartesian sweep/global optimizer or guarantee every combination/law ran. | Tuner parent/variant logic |
| Partial | Ordinary OS mixed-bar/unequal-cover/octagonal shape route | Mixed bars/unequal covers still block. Regular octagonal gross sections now map with explicit assumptions and required circular cage inputs. Historical harness routes were not rerun. | PEER builder shape/layout gates; [octagonal sections](OCTAGONAL_SECTIONS.md); native routers |
| Not supported | Faithful automatic nine-layout/open-hook confinement | Broad mapper loses U/J/diagonals/interlocking detail; no relevant topology/anchorage sweep. | `build_peer_models_v2.py:217` |
| Not supported | Automatic test-specific varying-P/ram/splice protocol | Required schedule/geometry/mechanisms missing or not mapped; three exact loading guards identify source insufficiency. | `peer_loading_detail_guard.py`; builder comments gate |
| Not supported | Coupled shear–flexure/hoop-failure sweep | No such constitutive mechanism in current member/series spring route. | `os_nonlinear.py` |
| Partial | Physical validity beyond numerical convergence | Complete/converged branch can contain unphysical strains/steel stress. B7 all-steel post-crush equilibrium is an example; objective alone does not validate physical failure. | `OS_OP.py`; `os_drift_events.py`; B7 investigation |

For B7, the winning historical chain selected Steel02,Lobatto3,rho×1.2,slip on,
shear on; its 14.065379% force/9.599672% energy scores refer to Feff/support
moment-over-L. Current FH-reference/base-shear comparison has different metrics.
