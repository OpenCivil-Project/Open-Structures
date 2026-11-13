# OpenSees elastic frame buckling

Choose **OpenSees** in Analysis Options, create a **Buckling** load case, select
the reference load patterns and factors, and run the case. Prior static results
are not required. The same case works in a batch run, through `oc.solve(case)`,
and in an exported OpenSees Python folder.

The result contains positive critical load multipliers and arbitrary-amplitude
mode shapes. A factor of 4 for a sole 100 kN compressive reference load means a
400 kN elastic critical load. Every selected reference load scales together.
Mass Source is irrelevant to this analysis. Shapes are not actual displacements.

## Controls and scope

- **Number of modes** requests the lowest positive finite factors. If fewer are
  available, the result records the actual count and an analysis note.
- **Eigenvalue tolerance** controls the checked equilibrated eigenpair residual.
  Default: `1e-9`.
- **Segments per Frame Member** subdivides only the analysis copy. Default: 8;
  use a positive integer. Increase it and compare factors to check convergence.
  Interior member-load positions also become analysis nodes.

The backend supports global elastic flexural buckling of Timoshenko frames,
including elastic section modifiers, active DOFs, support restraints, converted
joint springs, releases, linear rigid offsets/end zones and diaphragms. Internal
mesh shapes remain visible even when both original member ends are fixed.
Original node tables and editable model geometry retain their identities.

This is not a nonlinear collapse, imperfection, local section/bar buckling,
warping/torsional buckling, or shell/solid buckling calculation. Native Wagner
torsion is not reproduced. Rigid offsets use the existing converter's linear
kinematics; diaphragm-slave offset arms use its elastic stiffness approximation.
Cables, tendons, slabs/area elements, links, active auto-lateral patterns and
unconverted loads are rejected. Varying/partial member loads with rigid end zones
are rejected; other varying member loads retain the converter's piecewise-constant
approximation. Unselected unsupported load patterns do not enter the reference case.

Assembly, constraint projection and the eigenvalue solver use sparse matrices
without an imposed equation-count cutoff. Storage grows with mesh connectivity,
sparse-factorization fill and the requested mode vectors. A stable positive
elastic stiffness is required; mechanisms and zero/tensile reference spectra
produce a diagnosed failure instead of SUCCESS with no modes.

## Numerical method

`os_buckling.py` subclasses the existing converter without changing its static,
modal or nonlinear builders. Its reference beams use a Linear transformation
and elastic resisting forces. OpenSees `Linear -initial`, UmfPack and RCM form a sparse
first-order reference solution. Live OpenSees member forces provide the axial
forces for the geometric stiffness. The elastic stiffness K0 and
stress-dependent tangent Kref define:

    K0 phi = lambda G phi, where G = K0 - Kref.

`os_buckling_element_matrices.py` supplies small 12 by 12 elastic and geometric
operators matching the OpenSees ElasticTimoshenkoBeam element. NumPy evaluates
these local operators; COO/CSR assembly retains sparse physical stiffness,
including converted joint springs, releases and elastic penalty arms.
Tension-positive axial forces stabilize members and compression destabilizes
them. The original static restrained/rigid/equalDOF/diaphragm transformation
projects the stiffness into the reduced equations and reconstructs physical
modes. Assembly preserves the live reference displacements and member forces;
it requires no additional OpenSees analysis or domain-state change.

G may be singular or indefinite. After diagonal equilibration and a positive
elastic-stiffness check, SciPy solves `G phi = mu K0 phi` with sparse ARPACK,
retaining positive mu and setting `lambda = 1/mu`. One sparse elastic
factorization is reused throughout the iteration. Every returned pair is
validated against both the equilibrated and original stiffness equations.
Vectors that fail the residual check are refined using the existing factorization,
with a shifted sparse solve when needed. A failed leading mode raises an error;
a failed later mode retains only the validated leading modes and records a note.
Partial ARPACK convergence also records an analysis note.
No global dense stiffness, artificial mass or matrix-text export is used.

Results use the existing `tables.buckling_factors` and original-node `mode_shapes`
schema, identify `info.engine="opensees"`, and retain `buckling_mesh` for internal
mode display. Metadata records reference loads, segmentation, actual equation and
mode counts, normalization, residuals, sparse assembly/factorization diagnostics,
formulation and conversion notes. JSON is streamed to avoid a second full result
string in memory. Canvas-owned mesh indexes and member geometry caches avoid
repeated whole-mesh searches; vectorized Hermite interpolation and packed curve
arrays support mode and scale changes without changing saved results or models.

Frame force diagrams, Matrix Spy and the free-body inspector use the saved
first-order reference forces at load multiplier 1.0. They label this state
explicitly. Selecting or scaling a buckling mode does not change these forces;
the normalized mode has arbitrary amplitude. Original-node reference
displacements and reactions are saved separately from the selected mode shape.

## Verification

Focused synthetic tests cover Euler pinned/pinned, fixed/free and fixed/fixed
columns; both bending planes; subdivision convergence; load scaling and signs;
arbitrary IDs/active DOFs; springs, releases, principal rotation, rigid offsets
and diaphragm reconstruction; reference-state preservation; failed/unsupported
inputs and cases beyond the former equation-count cutoffs. Independent checks include oblique/horizontal
members, mixed nodal/member/selfweight loads, Greenhill selfweight convergence,
and reference factors below one.

Worker, case persistence, scripting API, internal mode display, portable export
and existing static/modal/nonlinear export checks are in `tests/test_opensees_*`.
Sparse-solver tests also check large sparse pencils, factorization reuse,
indefinite geometric stiffness and partial convergence. Display checks cover
mode/scale cache reuse, result replacement, unchanged JSON, a single mesh-index
pass across many members, and agreement with the scalar Hermite interpolation.
The native solver and existing OpenSees builders are unchanged.
