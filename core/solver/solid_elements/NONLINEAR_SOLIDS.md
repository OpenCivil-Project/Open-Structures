# Nonlinear Tet10 solids

Use the existing editable beam/frame model, sections, reinforcement assignments
and loads. In the desktop choose **Run Solid Analysis (Beta)**, select a saved
static case, preview the Tet10 mesh, select a continuum material law and run.
The mesh is analysis data; the original beams remain editable. Ordinary Run
Analysis continues to use the original frame solvers. Solid results are saved
as `<model>_<case>_solid_results.json`, preserving global frame results needed
by the existing elastic submodel workflow.

## Geometry and integration

Tet10 retains the validated quadratic barycentric functions and engineering
shear B matrix. Voigt order is xx,yy,zz,xy,yz,xz; strain shear is gamma=2epsilon,
stress shear is tensor shear. Corners are L1,L2,L3,L4; edges01,12,20,03,13,23.
Raw Gmsh midsides8/9 are swapped into this ordering. Cached raw-order meshes
require remeshing. Singular/folded quadratic reference mappings are rejected
using full-domain Bernstein bounds, not hidden by absolute determinants.

The four-point rule is exact for affine elastic stiffness. Positive Keast14
is exact through degree5; Duffy product rules support higher-order studies.
A pure-bending patch passes, but the displacement formulation can still
volumetrically lock in nonuniform nearly incompressible deformation. No
unverified B-bar/EAS/mixed reduction is applied.

## Equilibrium and geometric nonlinearity

Small strain: epsilon=B u, f_int=integral(B.T sigma), K=integral(B.T D_alg B).
Existing case P-Delta or Corotational settings select the continuum
**total-Lagrangian** formulation, not a frame hinge or frame geometric kernel:

```
F = I + grad_X(u)
E = (F.T F - I)/2
f_int = integral(B_G.T S) dV0
K = integral(B_G.T D_alg B_G + kron(gradN.T S_tensor gradN, I3)) dV0
sigma_cauchy = F S_tensor F.T / det(F)
```

Materials receive engineering-Voigt Green-Lagrange strain and return
second-Piola stress. Output records identify these measures and retain both
reference and Cauchy stresses. Reference-strain steel plasticity is not a
multiplicative finite-strain plasticity model. The legacy support-cap penalty
links are linear kinematic relations; assess them for appreciable rotations.
Inverted/collapsed trial deformations are rejected during backtracking.

Newton checks force equilibrium and displacement corrections; failed trials
never commit. Cutbacks preserve only accepted states. `frame_case.py` reads
existing case loads, iterations, tolerances, increments and saved-state settings.
Displacement control solves for the actual load multiplier lambda while
imposing c.T u=q_target. c is the work-conjugate existing joint section-load
vector. Bordered fallback permits a limit-point tangent when the augmented
system is well posed. Path fraction and lambda are distinct results.
Chained displacement-control cases restore concrete/fracture and steel point
histories, actual baseline external forces and absolute control displacement.
Unsupported chained load control, geometry changes and nonstatic cases fail
explicitly. Failure retains the last accepted state with incomplete status.

## Existing loads and section reinforcement

[FRAME_LOAD_TRANSFER.md](FRAME_LOAD_TRANSFER.md) documents exact section-resultant
transfer from existing joint forces/moments, member point forces/moments and
uniform/partial/piecewise-linear distributed force/moment records. Existing
Local/Global directions, offsets/cardinal positions, projection and case factors
are preserved. This is resultant load introduction, not a contact/indentation
model. Curved sections and unsupported load records are rejected explicitly.
Self-weight uses the application's weight density (N/m3), without another
gravity multiplier; loads regenerate idempotently.

`frame_reinforcement.py` reads existing beam/column section bar assignments,
shared column layout and saved bar areas/materials. Longitudinal bars are
embedded with perfect bond and no independent displacement DOFs. Reference
axial small strain is t.grad(u).t. For geometric analysis the axial Green strain
is (|F t|^2-1)/2; force/material and geometric tangents derive from that energy.
Straight bars are clipped exactly into hosts with shared-face counting once.
No transverse tie steel, confinement, bond slip, hooks or aggregate interlock
is inferred. Steel volume is additive; host concrete volume is not removed.

## Constitutive choices and spatial fracture

Existing E/nu records remain elastic by default. Three-dimensional J2 steel
uses a radial return and isotropic hardening. The local ConcreteDamage3D law
provides irreversible tensile/compression damage from spectral strain energies
and characteristic-length exponential softening, with explicit ft/fc/Gf/Gc.
It does not reuse a uniaxial hysteretic law as a general3D law and has no concrete
plastic strain/confinement or experimentally calibrated cyclic hysteresis.

Spatial **AT1 phase-field fracture** is a separate option, using
PhaseFieldMaterial3D and PhaseFieldSolidSolver. It minimizes the coupled energy

```
Pi = integral(g(d) W+(strain) + W-(strain)) dV0 - external_work
     + 3 Gc/8 integral(d/l + l |grad_X d|^2) dV0
g(d) = (1-k)(1-d)^2 + k
0 <= d_committed <= d <= 1
```

Tet10 displacement couples to continuous Tet4 barycentric phase on the same
corner mesh. The current tensile energy drives a bound-constrained quadratic
phase minimization. Fixed-phase Newton and phase minimization alternate until
mechanical equilibrium, phase change and independently checked phase KKT all
pass. Both fields and steel histories commit only then. No local tensile
damage is added to this spatial law. It describes a regularized fracture
band; it supplies no explicit displacement discontinuity/contact surface.
Under negative-definite strain the compression branch recovers elastic
stiffness while the irreversible phase does not heal. Lateral tensile strain
in uniaxial compression can still activate the spectral tensile branch.

Gc (J/m2) and l (m) must be selected explicitly and independently checked.
For nu=0 the homogeneous tensile onset obeys
ft^2=3 E Gc/[8 l (1-k)]; strength and length are coupled. The maximum corner
edge must not exceed l by default. Mesh/quadrature convergence and calibrated
material data remain essential; bypassing the resolution check is explicitly
recorded as unresolved and does not establish accuracy.

## Results and verification

JSON retains quadrature tensors/weights, internal histories, accepted states,
actual external forces and control multipliers, reinforcement and phase corners.
The viewer browses accepted states, plots stress/principals/damage and displays
the corner-interpolated phase and a labeled regularized fracture isosurface.
That surface is a display threshold, not an observed physical crack.
Integration-point records remain authoritative for stresses.

See [VERIFICATION.md](VERIFICATION.md) and [IMPLEMENTATION_REPORT.md](IMPLEMENTATION_REPORT.md)
for tests actually run, experimental comparisons, changed files and limitations.
The earlier GillNo2 local-damage experimental comparison FAILED and remains
unvalidated. AT1 energy consistency and crack-profile checks alone do not
establish calibrated RC structural/experimental accuracy.
