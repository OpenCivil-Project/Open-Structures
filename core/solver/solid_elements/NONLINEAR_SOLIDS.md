# Nonlinear Tet10 solids

This is a working, **small-strain material-nonlinear** continuum increment.
It is not a validated general reinforced-concrete prediction model. See
[VERIFICATION.md](VERIFICATION.md) for independent checks and experimental
discrepancies, and [MATERIALS.md](MATERIALS.md) for constitutive equations.

## Formulation and audit

The original quadratic barycentric functions, Jacobian gradient transformation,
engineering-shear B matrix and four-point elastic stiffness were correct for
straight-sided Tet10. They are retained. Corner order is L1,L2,L3,L4; midsides
are 01,12,20,03,13,23. Strain/stress order is xx,yy,zz,xy,yz,xz;
strain shears are gamma=2 epsilon, stress shears are tensor components.

Actual Gmsh Tet10 uses 01,12,02,03,23,13, swapping the last two midsides.
The production mesher now normalizes raw Gmsh connectivity with permutation
0,1,2,3,4,5,6,7,9,8. Generated geometry/extraction/patch/rank tests verify this.
Old cached or externally stored raw-Gmsh-order meshes need remeshing or explicit
8/9 conversion; correctly ordered native solid connectivity stays unchanged.

At each integration point:

```
epsilon = B u_e
(sigma, D_alg, trial_state) = material.integrate(epsilon, committed_state, h)
f_int = sum_q B_q.T sigma_q dV_q
K_t = sum_q B_q.T D_alg,q B_q dV_q
```

No geometric stiffness or finite-strain terms are included. Every point owns
its history. Trial element and line-search evaluations leave committed state
unchanged. A converged global increment commits all solid and bar states.
Numerically nonsymmetric material tangents are assembled without symmetrizing.

The four-point rule is degree-two exact, sufficient for affine elastic Tet10.
Positive `duffy3`, `duffy4`, etc. rules support nonlinear/curved integration
convergence studies; their exact polynomial degree is 2n-3. Nonlinear damaged
stress fields require an integration-convergence study for each application.

The cubic determinant is checked with Bernstein bounds over the complete
reference tetrahedron and conservative subdivision. Constant negative
orientation is valid under this coordinate convention. Singular, folded or
uncertifiable mappings are rejected, rather than hidden by abs(detJ).
Curved volumes and body forces are integrated with the actual mapping.

Quadratic displacement represents a pure-bending patch without parasitic
shear. This does not establish locking freedom for every mesh. The ordinary
displacement Tet10 still exhibits volumetric locking in nonuniform nearly
incompressible benchmarks. An unstabilized mean-dilation B-bar has rank at
most 21 instead of 24 and introduces at least three spurious modes; its use
was rejected. No unverified EAS, mixed or selective integration is substituted.

## Equilibrium and load paths

`NonlinearSolidSolver` is independent of all protected analysis solvers. It
eliminates prescribed DOFs, assembles `r=P-f_int`, solves the consistent free
tangent, and backtracks until residual decreases. Both residual and correction
criteria must pass. The force tolerance is `atol + rtol*reference_force`, where
the reference is the maximum norm of external forces, constrained internal
forces and one force unit. Correction tolerance is an absolute length plus
a relative fraction of the global displacement norm. Default units are SI.

Failed increments are bisected along the prescribed path. Failed trial states
are discarded. Exceeding the cutback limit raises `NonlinearConvergenceError`;
its `partial_result` contains only converged substeps and is explicitly marked
incomplete. `failed_attempts` records failures. A new `solve()` starts virgin
history rather than accidentally continuing a previous analysis.

Constant loads and prescribed values scale with the factors. A callback
instead supplies the actual value at a path parameter. Callbacks must start
from zero, so an axial preload followed by constant axial load and lateral
loading can be represented explicitly. Factors may reverse for cyclic paths.
No arc-length continuation is implemented; load-controlled postpeak snapback
can fail and must not be reported as a converged physical response.
The constrained virgin tangent is factored before the path to reject unloaded
mechanisms and orphan DOFs; numerically rank-deficient models fail explicitly.

Existing frame-to-solid meshing and submodel master DOFs remain supported via
the legacy solid-specific 1e14 penalty rigid links. These links are approximate
and can cause conditioning difficulties; verify their compatibility residuals
for any submodel. Native solid meshes need no rigid links or Gmsh.

## Embedded reinforcement

The host displacement is interpolated by Tet10 shape functions. For a bar
direction t, axial strain is `t_i u_i,j t_j`, evaluated along the physical
line using host gradients. Axial force and tangent follow virtual work with
the same strain operator; bar points have independent trial/committed steel
histories. Bond is perfect. There are no independent bar translation DOFs.

Straight bars are split exactly across straight-sided hosts. Shared-face
segments are counted once; gaps outside the solid and overlapping host
interiors are rejected. Curved hosts require explicit contained segments and
host IDs. Steel stiffness/volume is additive: concrete displaced by bars is
not subtracted. This approximation is appropriate only for dilute steel
volume fractions and should be included in model sensitivity checks.

```
bars = [{"id": "bar1", "start": [0, .1, .1], "end": [1, .1, .1],
         "area": 0.0003,
         "material": {"model": "steel", "E": 200e9, "fy": 400e6, "H": 1e9}}]
```

## Use

An existing meshed solid data manager can be solved directly:

```python
from core.solver.solid_elements.nonlinear_solver import NonlinearSolidSolver
from core.solver.solid_elements.solid_result_io import save_result

solver = NonlinearSolidSolver(dm, reinforcement=bars, quadrature="four")
result = solver.solve(load_vector=P, prescribed_displacements={dof: value},
                      load_factors=[.1, .25, .5, .75, 1.])
save_result("solid_results.json", dm, result)
```

Assign continuum materials using the explicit `solid_material` dictionary:

```python
material = {"E": 30e9, "nu": .2,
            "solid_material": {"model": "concrete_damage", "ft": 3e6,
                               "fc": 30e6, "Gf": 100., "Gc": 15000.}}
```

`Gc` is an explicit assumed/calibrated compression energy, never an invented
default. Existing E/nu material dictionaries and generic Concrete/Steel or
uniaxial OpenSees selectors remain elastic unless solids explicitly opt in.

The existing solid pipeline also accepts `nonlinear=True`, `nonlinear_options`,
`reinforcement`, `load_factors`, `prescribed_displacements` and `result_path`.
It returns `(success, dm, point_results, displacement)` consistently on success
and failure. Converged reactions and history are in `dm.solid_result`.

Ready-to-run idealized RC tension compatibility example:

```python
from core.solver.solid_elements.solid_main_engine import run_solid_analysis
success, dm, points, displacement = run_solid_analysis(
    "validation/solid_nonlinear/rc_tension_patch.mf",
    case_name="RC_TENSION_PATCH", result_path="rc_tension_results.json")
```

This small native model has six Tet10 elements and an embedded plastic steel
bar. It uses nu=0 and a prescribed homogeneous axial field to verify exact
material/work compatibility; it is not an experimental structural prediction.

Native solid JSON `.mf` analysis files may provide these additional keys:

```
solid_elements: [{id: 1, node_ids: [ten existing node IDs], mat_name: "concrete"}]
solid_analysis: {nonlinear: true, quadrature: "four", load_factors: [.1, .5, 1]}
solid_prescribed_displacements: [{node_id: 12, ux: .001}]
solid_reinforcement: [bar definitions above]
```

Nodes, materials, load_patterns, load_cases and nodal loads use the existing
file format. Native connectivity is loaded before the mesher; Gmsh is not
needed. The desktop loads and saves these keys, draws the exterior Tet10 mesh,
and routes the ordinary **Analyze > Run Analysis** command to the native solid
solver. Existing frame-derived solid models follow the old meshing path.

To run the example in the desktop, open
`validation/solid_nonlinear/rc_tension_patch.mf`, choose `RC_TENSION_PATCH` in
Run Analysis, and click **Run Now**. The model browser shows six Tet10 solids.
The completed run opens the solid results viewer with stress/strain, damage,
principal values, reinforcement stress/strain and deformation scaling. The
example reaches 0.8 mm axial displacement, with five accepted load factors and
24 concrete integration points; it is a prescribed-field compatibility test.
Zero applied nodal loads are intentional here: prescribed displacement drives
the response. The end forces and material histories must be nonzero.

Only native Linear Static and Nonlinear Static cases are supported by the
desktop solid route. Mixed frame/shell/solid analysis, native modal/time-history,
geometric nonlinearity, case chaining and nonlinear load-combination
superposition are rejected explicitly. The GUI preserves native mesh/material/
reinforcement records; dedicated mesh and reinforcement authoring dialogs are
not yet provided. Deformation in the solid viewer is supported; ordinary frame
animation does not animate the solid mesh.

Solid output uses `opencivil.solid_result` schema version 1. Obsolete results
from the frame solver are rejected for native solid models. The solid dialog
uses worker signals for logging and does not redirect global stdout into a
disposable Qt widget. Accepted/rejected load factors emit progress with actual
iterations and residuals. Saving after deleting or renaming a referenced native
node/material is rejected until its solid references are updated.

OpenCivil `rho` is weight density, force/volume. Solid self-weight now uses
consistent shape-function body loads, applies pattern and case factors once,
and regenerates idempotently.

## Results and limits

JSON preserves stress, engineering strain, principal values, internal states,
damage/indicators, physical point coordinates/weights, converged steps,
reinforcement point stresses/strains, reactions and deformed nodal displacement.
The solid viewer displays smoothed integration-point means; these are not
explicit physical cracks. The raw points remain authoritative for verification.

Concrete currently derives stress from separate tensile/compressive spectral
strain energies with irreversible damage and reversible fixed-history
unloading/reloading. A previous effective-stress split was rejected because
unequal damage could create energy in closed multiaxial cycles. The current
potential-based law passes the energy-cycle and tangent checks. Exponential
branch damage is regularized for a specified characteristic length. Exact
uniaxial envelope/work calibration applies at nu=0; nonzero Poisson ratio
couples the branches, and compression may activate transverse tensile energy.
It has no concrete plastic strain, realistic
compression ascending curve, confinement enhancement, bond slip, aggregate
interlock, cyclic calibration or proven general mesh objectivity. Steel uses
isotropic hardening, without the Bauschinger effect. Experimental Gill column
comparison is diagnostic and has material discrepancies; full nonlinear RC
experimental validation remains unmet. Do not use this increment as a certified
design solver.
