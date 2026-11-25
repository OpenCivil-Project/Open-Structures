# OpenSees confined concrete calculators

Concrete materials offer Mander, Modified Kent-Park (Scott, Park & Priestley,
1982), and Saatcioglu-Razvi (1992) in the single dropdown beside **Parametric**
when the engine is OpenSees. The native Mander picker is hidden in this view.
**Confined Core Strain Limit** selects **Automatic from confinement model**
or **User value**; it does not select another confinement model.
User Defined and conversion remain disabled with OpenSees.
The native solver continues using its existing Mander implementation.
Saved files without `os_confinement_model` default to Mander.

`os_confinement.py` implements the equations supplied and authorized by the
project owner on 2026-11-13. Inputs and returned strengths use Pa; lengths
use metres and areas m2. Empirical coefficients involving strength use MPa.
Compression magnitudes in the calculator are positive; `concrete04_params`
converts them to negative OpenSees stresses and strains.

## Geometry

Column cores rebuild separately from each section's reinforcement; the
material's geometry snapshot is used by its preview. Cover and beam concrete
keep the existing unconfined properties. Rectangular dimensions `bc`, `hc`
are perimeter tie centerline distances (`b/h - 2*clear_cover - tie_diameter`).
The existing record's x/y counts follow the section builder's mapping.

The geometry editor exposes the actual tie layout. **Advanced tie geometry...**
opens a transactional modal for hoop coordinates, supported-bar numbers and
steel-ratio scaling. Cancel preserves the parent inputs. Main dialogs retain
the layout selector, button and calculator-specific applicability note.
Mander visibly ignores explicit paths/support stations. MKP disables SR support
controls; circular geometry disables polygon/support controls. For plain rectangular
ties, x legs have length bc and y legs length hc:

```
rho_x = nx * As / (s * hc)
rho_y = ny * As / (s * bc)
rho_s = rho_x + rho_y
```

OpenSees accepts finite real-valued effective leg quantities >= 2. Only the
plain rectangular directional steel ratios use those real values. Mander
support-gap effectiveness and automatic SR support stations keep their existing
integer geometry logic, with the equivalent rounded to the nearest integer
(`round`, half values to even). Integer records reproduce their existing values;
native Mander retains its original integer path. Explicit hoop paths and RO
steel geometry still determine their own volume without adding declared legs.
The general reinforcement and confinement dialogs show this convention.
Diagonal-tie 3.4 is an equivalent-steel convention, approximately
`2 + sqrt(2)` rounded to one decimal, rather than 3.4 physical supports.
The importer retains the reported 3.4 exactly; shear inputs retain their
existing physical-leg convention.

Rectangular-plus-octagonal ties (RO) are reconstructed as one outer rectangular
hoop plus an inscribed octagon through the second and penultimate face stations.
The horizontal face uses `num_long_y`, and the vertical face uses `num_long_x`,
matching the actual OpenSees fiber-bar layout. Three bars on each face give
a diamond inside the rectangle. RO's declared tie counts describe supported
bars; they are not extra straight steel legs.

Interlocking ties (RI) require the actual closed hoop paths because crossing-leg
counts do not specify hoop widths, overlaps, or total steel length. **Edit hoop
geometry** opens a coordinate table and drawing; supplied templates are editable
proposals that must match the user's reinforcement. Existing paths are preserved.
The optional advanced text input is the same geometry in JSON. Every path closes
automatically and includes every actual physical hoop, including the outer hoop
when present. Coordinates start at the core lower-left corner, inside bc/hc.

For polygonal hoops, a segment of length L and unit tangent n contributes
`As*L*(n tensor n)/(bc*hc*s)` to the directional steel ratios. Thus:

```
rho_x = As * sum(L*cos(theta)^2) / (bc*hc*s)
rho_y = As * sum(L*sin(theta)^2) / (bc*hc*s)
rho_s = As * sum(L) / (bc*hc*s)
```

This independent volume/equilibrium calculation includes diagonal steel once.
It is a documented geometric extension when passed into the supplied confinement
equations; it is not a new experimentally validated law for every hoop topology.
Self-crossing hoops, out-of-core coordinates, zero segments and unbalanced
diagonal shear components are rejected. Separate overlapping hoops are allowed.

These ratios use the transverse steel volume divided by gross core volume.
`rho_s_scale` multiplies areas/ratios; zero explicitly gives zero confinement.
No Mander effective-area factor, pressure cap or longitudinal-area denominator
is applied to either independent calculator.

Modified Kent-Park uses `min(bc, hc)` as the application's core-width
convention in `sqrt(h_core/s)`. The standalone `modified_kent_park` function
accepts the user's chosen h_core directly. This smaller-width selection is
an explicit application convention, not a claim of a universally validated
extension to arbitrary rectangular aspect ratios. Circular substitution is
unsupported. Its empirical denominator must be positive; strength must exceed
1000/145 MPa. Invalid parameters are rejected rather than adjusted.

For SR rectangular confinement, each direction is calculated separately:

```
fl_x = rho_x * fyh;  fl_y = rho_y * fyh
sl_x = (hc - tie_diameter - longitudinal_diameter) / (nx - 1)
sl_y = (bc - tie_diameter - longitudinal_diameter) / (ny - 1)
fle = (fle_x * bc + fle_y * hc) / (bc + hc)
```

Here sl measures supported longitudinal bar centers; extra unsupported bars
do not reduce it. Plain ties infer uniform support stations when face bar counts
are compatible with leg counts. RO supports corner plus second/penultimate bars.
RI and explicit custom paths require the actual supported-bar numbers for both
faces. Inputs are one-based bar numbers in the editor, persisted as zero-based
`tie_supported_x/y`. Both face corner bars must be supported.
For unequal support gaps, sl uses the largest actual centroid gap. This gives
the smallest k2 among those listed gaps, an explicit application convention;
no universal experimental conservatism is claimed.
Catalog diameters are used when available, otherwise equivalent round
diameters are recovered from areas. Unsupported gaps or incomplete geometry
produce actionable input errors rather than substituting plain rectangular ties.
`tie_paths` and supported stations persist in both material preview geometry and
section reinforcement; frame/manual switching preserves them. The editor shows
layout-specific labels and retains disabled User Defined material curves.

SR circular hoops and spirals use uniform pressure `fl = rho_s*fyh/2`,
`rho_s = 4*As/(D*s)`, and k2=1. The calculator assumes transverse steel reaches
its supplied yield stress. It does not model premature tie fracture or a
different confinement factor between hoops and spirals.

## Equations and endpoints

Modified Kent-Park implements K, fcc, peak strain, Zm and both compression
branches exactly as supplied. Its default ultimate strain is the Scott rule
`0.004 + 0.9*rho_s*(fyh_MPa/300)`. The standalone function accepts an explicit
ultimate strain such as 0.04 without changing the envelope. Its 20% residual
onset is `eps20 = eps_peak + 0.8/Zm`; this is distinct from ultimate strain.

SR implements the supplied k2, k1, fcc, peak strain, ascending exponent and
linear descending branch. `eps85 = 260*rho_s*eps_peak + 0.0038` is the strain
at 85% peak strength. The residual onset follows by extrapolation:
`eps20 = eps_peak + (0.8/0.15)*(eps85-eps_peak)`.
The adapter uses this onset as its Concrete04 cutoff convention; SR's equations
do not establish it as physical hoop fracture. `eps85 <= eps_peak` is rejected.

Concrete01/02 receive the calculated peak and 20% residual onset, preserving
the supplied descending slope. Concrete01/02 match the Modified Kent-Park
compression envelope; SR's nonlinear ascending exponent is implemented by
`compression_stress` but is not reproduced by their parabolic ascending branch.
Concrete04 and the other catalog materials use the calculated confinement
properties with their own envelopes and cyclic rules. The preview runs the
actual selected OpenSees material, not the reference equation function.

The core user endpoint overrides the automatic cutoff/residual endpoint for
Concrete01/02/04. The UI disables it for the other laws, and stale saved user
values are ignored for independent cores in those laws.
Explicit `os_params.epsU` and `fpcu` take precedence in Concrete01/02.
Bond-slip concrete scales the new residual strain with the other strains.
Existing damage-event tracking continues using the core ultimate/cutoff
metadata (`epscu`); for MKP Concrete01/02 this remains the Scott ultimate
criterion, independently of their residual onset `eps20`.
Portable exports and frozen packaging discover the new module through literal
imports; no additional runtime dependency is required.
Mander retains its established layout/count-based calculation; the added explicit
path/support inputs apply to the two independent calculators.
For OpenSees RO sections, the directional steel calculation uses the horizontal
and vertical face counts from the actual fiber layout. The correction for unequal
face counts does not change Mander effectiveness or the native count convention.

## Offered combinations and envelope mapping

| Calculator | Rectangular/cross-ties | RO | RI | Circular hoop/spiral |
| --- | --- | --- | --- | --- |
| Mander | Existing count method | Existing layout/count method | Existing count method | Existing Mander method |
| Modified Kent-Park | Steel volume | Reconstructed outer + octagon | Explicit closed hoop paths | Unsupported: no supplied circular equation |
| Saatcioglu-Razvi | Steel volume + supported stations | Reconstructed outer + octagon/stations | Explicit paths + both face support lists | Uniform pressure, k2=1 |

Each supported geometry can feed every offered material law. This indicates
implemented compatibility; it does not establish experimental calibration.

| OpenSees law | Confinement mapping |
| --- | --- |
| Concrete01/02 | Peak and residual endpoint; MKP compression matches with auto parameters. SR ascent remains parabolic. |
| Concrete04 | Peak and cutoff; retains Popovics compression and its own cycles. |
| ConcreteCM/06/07 | Peak strength/strain and Ec-derived shape; their own tails/cycles. Require Ec > fcc/eps_peak for independent cores. |
| ConcreteD | Peak properties and native damage-law shape; its own tail/cycles. |
| Confinement reference envelope (reversible) | Full calculated reference compression and native reference tension, piecewise linear; no cyclic damage/dissipation. |

`ConfinementEnvelope` is an opt-in catalog choice backed by OpenSees
`ElasticMultiLinear` (verified with OpenSees 3.8.0). MKP/SR ascending branches
are adaptively sampled to an absolute stress target of 0.0001*fcc, checked
at three interior stations per interval; peak, SR eps85, eps20 and constant
20% tail are explicit knots. A dense independent grid, steep-origin stations
and committed reversals verify the error target for the tested configurations.
SR's supplied ascending equation can have unbounded tangent at the origin;
the first finite interpolation chord is a numerical approximation, not Ec.
Mander uses its unchanged native reference generator at 512 compression
intervals, with no universal interpolation-error claim. The reference option
does not truncate at core epscu; its endpoint is reference metadata. Existing
seven material laws and defaults retain their cyclic semantics.

Requested independent column confinement and reference-envelope sections are
checked on used sections before constructing the nonlinear model. Geometry/
conversion failures stop analysis with the section name; the converter does not
substitute an elastic member for a failed requested MKP/SR section. Portable
runners record the failure and exit nonzero. Legacy Mander fallback is unchanged.

The preview tester imposes strain through a Path/SP constraint on a zeroLength
element and reads its reaction after each committed step. An independent unit
elastic spring supplies a free equation for OpenSees; it does not add stiffness
to the tested material. This handles zero-tangent branches without singular
displacement-control warnings. Concrete01 committed reversals match the
previous tester numerically.

## Reinforcement drawings

The section preview and OpenSees Hinge Results > Fiber Response share
`core/reinforcement_geometry.py`. Green dashed centrelines show the outer hoop,
the RO octagon, all explicitly defined RI/custom hoops, and located cross-ties.
RO construction also supplies the independent calculators' polygon paths.
The existing confinement equations and material assignments are unchanged.

Ordinary cross-tie positions use compatible uniform face bar/leg counts, or the
existing supported-bar indices for nonuniform stations. Their straight lines are
schematic: hooks and anchorage details are not defined by these inputs. Missing
RI paths or ambiguous stations have a visible note; the drawing does not invent
overlap or additional steel. Explicit paths describe all hoops, so no extra
outer hoop is added. Circular hoop/spiral sections show their transverse
centreline in the section plane, not a three-dimensional spiral pitch.

New results store an analysis-time `reinforcement_geometry` snapshot in each
`info.opensees_hinge_sections` entry, separately from the response histories.
Outline/tie coordinates use centred section-local (2, 3) metres; longitudinal
bar centres come from the actual built `SectionPlan`, with catalogue diameters.
The viewer prefers this snapshot even after model edits or section removal.
Older results use current-model geometry and label that source. The result
overlay is visible by default and has a Show ties checkbox. Recorded concrete
material colours and stress/strain histories remain solver data; these lines
do not introduce transverse-steel fibers or new failure mechanics. Mander still
uses its existing layout/count convention and ignores explicit hoop polygons.

## Evidence and checks

References: Scott, Park & Priestley, ACI Journal 79(1), 13-27 (1982);
Saatcioglu & Razvi, Journal of Structural Engineering 118(6), 1590-1607 (1992),
[DOI](https://doi.org/10.1061/(ASCE)0733-9445(1992)118:6(1590)).
The full primary papers were not independently reproduced during this change;
equation authority is the project owner's supplied formulations.

Geometry/averaging were cross-checked against Campione et al. (2016),
"Efficiency of Stress-Strain Models of Confined Concrete with and without
Steel Jacketing to Reproduce Experimental Results", The Open Construction
and Building Technology Journal 10, 65-86,
[paper](https://openconstructionbuildingtechnologyjournal.com/VOLUME/10/PAGE/65/PDF/),
and the worked wall example in Esneyder Montoya's University of Toronto thesis
[*Modeling of confined concrete*](https://utoronto.scholaris.ca/bitstreams/af6d56e4-851c-47e5-9973-d8df7af8e576/download)
(repository record 2000).
The latter uses later SR equations and is geometry evidence, not a 1992
strength oracle. OpenSees
[`ConfinedConcrete01.cpp`](https://github.com/OpenSees/OpenSees/blob/master/SRC/material/uniaxial/ConfinedConcrete01.cpp)
confirms the Scott endpoint
expression but uses a different full envelope.

Completion verification (2026-11-14) exercises 3 calculators x 8 material
choices x 5 layouts = 120 pairings through the real section builder. 104
supported pairings emit fiber sections, pass committed cyclic zeroLength
histories and complete actual axial frame analyses with one fiber member and
no failed steps; all 16 circular MKP pairings reject explicitly. The seven existing
laws account for 91 supported / 14 rejected pairings. Tests also execute exported
RI cyclic reference-envelope models for all three calculators, including scaled
bond-slip concrete, with numerical parity to the in-app runner. Invalid RI
geometry produces a failure both in app and portable execution.

Verification covers fixed numerical equation values, MPa conversion,
continuity/residual onset, invalid inputs, supported bar spacing, manual and
section parity, two-section isolation, unchanged Mander/cover/beam behavior,
saved data, offscreen UI previews, native OpenSees material responses, slip
scaling, and actual exported nonlinear runs. These checks establish equation
and integration correctness; they do not claim experimental calibration of
every supported section configuration.

```
.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_opensees_confinement*.py -v
.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_opensees_tie_geometry.py -v
.venv-build\Scripts\python.exe validation/validation_mander.py
```
