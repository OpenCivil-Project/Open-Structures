# Solid Tet10 verification and engineering limits

## What is independently checked

The solid benchmarks construct conforming Tet10 meshes with a structured
Freudenthal tetrahedralization. They do not call the production Gmsh mesher.
Surface loads use a separately implemented six-point, degree-four Dunavant
triangle integration rule. Analytical solutions prescribe stresses or
displacements; no OpenCivil frame or OpenSees prediction is used as truth.

Voigt order is `[xx, yy, zz, xy, yz, xz]`. Strain shear entries are engineering
shears `gamma_ij=2*epsilon_ij`; stress shear entries are physical tensor shear
stresses. Therefore `stress @ strain` is the tensor contraction/work density.
The strain tensor must halve the shear entries before principal strains are
computed. Principal stresses use the unhalved physical stress shear entries.

For barycentric coordinates `L1,L2,L3,L4=1-L1-L2-L3`, corner shape functions
are `Li*(2*Li-1)` and midside functions are `4*Li*Lj`. Internal edge ordering
is `01,12,20,03,13,23`. The Jacobian is
`J=dN_dnatural @ coordinates`; Cartesian gradients are `solve(J,dN_dnatural)`.
Four integration points integrate degree-two polynomials exactly on the
reference tetrahedron, which suffices for straight-sided elastic Tet10
stiffness. Curved geometry and nonlinear response require an integration-order
convergence study; positive Duffy product rules are supplied for that purpose.
Taking `abs(detJ)` alone does not establish validity. The new geometry module
certifies a consistent nonsingular mapping over the reference tetrahedron.

At an integration point the small-strain nonlinear equations are
`strain=B@u`, `stress=material(strain,committed_history)`,
`f_int += B.T@stress*dV`, and `K_t += B.T@D_algorithmic@B*dV`.
Material state is accepted only after a converged global increment. A failed
iteration or rejected line-search trial must not advance damage or plasticity.

## Analytical continuum acceptance tests

`tests/test_solid_benchmarks.py` contains the following checks.

| Benchmark | Independent reference and acceptance |
|---|---|
| Uniaxial tension | `u=(sigma/E)*(x,-nu*y,-nu*z)`, free lateral Poisson contraction, exact end-traction resultant and strain energy. Displacements: relative `2e-10`, absolute `2e-12`; resultant absolute `1e-9`. |
| Uniaxial compression | Same analytical solution with negative stress and Poisson expansion, same tolerances. |
| 3D elasticity | Arbitrary combined hydrostatic/shear constant strain. Reference tensor stress `lambda*trace(eps)*I+2*mu*eps`; exact energy contraction times volume. Solved interior displacements relative `2e-10`, absolute `3e-14`. |
| Cantilever bending | Exact 3D pure bending with `nu=0`, `u=(-k*x*y,k*x*x/2,0)`, `sigma_xx=-E*k*y`, fixed root and linear end traction producing `M=EI*k`. Displacements relative `3e-10`, absolute `3e-12`; exact energy `EI*k*k*L`. This is an end-moment benchmark, not a transverse-tip-force beam approximation. |
| Nearly incompressible patch | Uniaxial analytical stress solution at `nu=.4999`, with free lateral contraction. This verifies constitutive/assembly conditioning for constant strain only. |
| Distorted mesh | Affine oblique 48-element mesh and constant strain; exact displacements, constitutive stress, energy multiplied by the determinant of the geometry transformation. Absolute displacement tolerance `5e-14`. Curved single-element tests are in `test_solid_tet10.py`. |
| Nonuniform incompressible locking probe | Exact divergence-free cubic displacement `u=(x*x*y,-x*y*y,0)` on a unit cube. Exact continuum energy contraction is `88*mu/45`. Its Tet10 nodal interpolant develops spurious volumetric strain and excessive bulk energy at `nu=.4999`. The test detects the known limitation; it does not count as acceptance of a locking-free formulation. |

The Tet10-specific patch, shape-function, stiffness, curved-geometry and
quadrature tests are in `tests/test_solid_tet10.py`. Constitutive integration
tests are in `tests/test_solid_materials.py`. Global equilibrium, rollback,
reinforcement compatibility and result-storage tests are in the focused
nonlinear solid test modules. Refer to the final execution summary for the
commands that actually ran; existence of a test is not evidence of a pass.

The benchmark suite executed successfully using the existing build environment
outside the restricted shell filesystem sandbox:

```powershell
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_benchmarks.py -v
```

Nine tests passed (6.617 seconds in the recorded focused run). Seven exercise
analytical continuum/locking behavior; two verify experimental source integrity
and execution of the explicitly limited comparison. Those last two passing
software checks do not establish experimental prediction accuracy.

The initial local-solid increment was checked independently before the desktop
workflow correction. The current focused execution ledger is below. Removed
native-patch/GUI tests are excluded. Older saved 500-assertion validation claims
are not reused as current evidence. The experimental diagnostic checks software
reporting and explicitly records a failed physical comparison.

## Experimental reinforced-concrete comparison

The local PEER specimen record for **Gill et al. (1979), No.2** contains 628
actual displacement/force pairs. Its source is:

Gill, W.D.; Park, R.; Priestley, M.J.N., *Ductility of Rectangular Reinforced
Concrete Columns With Axial Load*, University of Canterbury Report 79-1,
February 1979, 136 pages. The metadata record is version 1 (April 8, 2003).

`validation/solid_nonlinear/gill_no2_source.json` records the data and metadata
SHA-256 hashes, measured specimen properties, and the four comparison points.
The original publication was not newly retrieved. The source header does not
declare units; the mm/kN interpretation is consistent with the local companion
model and metadata and must be checked against the publication before
engineering certification. Companion frame-model `*_history.csv` and
`*_results.json` files are numerical results and are excluded as experimental
references. Gill No.1 `force_disp.txt` is a metadata duplicate, not a curve.

The executed initial-elastic reinforced continuum comparison uses a 1.2 m
half-specimen cantilever with a 550 mm square section, 12 longitudinal 24 mm
bars, perfect bond, and the reported 2,680 kN axial load. The concrete modulus
`4700*sqrt(fc[MPa]) MPa` is an empirical estimate, not a measured modulus;
steel modulus is assumed 200 GPa. The 6x2x2 mesh contains 144 Tet10 elements,
325 nodes, and 204 automatically clipped embedded-bar segments. Steel volume
is additive. The computed work-conjugate tip stiffness is **404.874 MN/m**.

| Measured displacement (mm) | Measured shear (kN) | Predicted elastic shear (kN) | Relative force error |
|---:|---:|---:|---:|
| 0.49068 | 147.75 | 198.664 | +34.46% |
| 0.95682 | 249.48 | 387.392 | +55.28% |
| 1.98720 | 388.76 | 804.566 | +106.96% |
| 3.45920 | 537.72 | 1,400.541 | +160.46% |

The uncracked baseline is too stiff and diverges from the observed softening.
No modulus, geometry, or tolerance was adjusted to conceal that discrepancy.
The machine-readable executed report is
`validation/solid_nonlinear/gill_no2_elastic_comparison.json`.

A material audit rejected the original effective-stress spectral damage split:
frozen unequal damage at nonzero Poisson's ratio gave nonconservative multiaxial
cycles. It is replaced by an energy-consistent strain spectral split. The
historical force-controlled diagnostic is retained only in
`validation/solid_nonlinear/archive/gill_no2_superseded_stress_split_comparison.json`
and is explicitly excluded as verification of the current source. The corrected
material's current displacement-controlled comparison is described below.

The corrected study holds `nu=.2` and the same geometry, reinforcement, modulus
estimate and axial load. Axial preload is applied first, while the loaded face's
lateral translation is held at zero. The reported four measured lateral
deflections are then imposed uniformly on that face; its longitudinal and
out-of-plane DOFs remain free. Concrete uses the energy-consistent strain
spectral split with estimated `ft=.3*fc^(2/3) MPa`, assumed `Gf=100 N/m` and
`Gc=15000 N/m`. At `nu=.2` these are uncalibrated coupled multiaxial energy
parameters, not validated uniaxial envelopes. Compression can activate the
transverse tensile-energy branch. No parameter is fitted to the curve.

| Measured displacement (mm) | Measured shear (kN) | Computed reaction (kN) | Outcome |
|---:|---:|---:|---|
| 0.49068 | 147.75 | 199.037 | Converged; +34.71% force error |
| 0.95682 | 249.48 | — | Requested displacement not reached |
| 1.98720 | 388.76 | — | Requested displacement not reached |
| 3.45920 | 537.72 | — | Requested displacement not reached |

The first target is still elastic with zero tensile/compression damage; its free
DOF residual norm is `4.262e-9 N`, below `0.007435 N` tolerance. During the second
target, Newton backtracking fails after 21 accepted states and 20 rejected
attempts. The last accepted state is displacement **0.556231 mm** and lateral
reaction **225.558 kN**. All three later requested targets are explicitly
unreached; `all_targets_converged:false` is retained. The unchanged options use
30 Newton iterations and six cutback levels. No convergence or accuracy
tolerance was relaxed.

The software diagnostic took **2,238.287 seconds (37.30 minutes)** for 144 Tet10
elements and 325 nodes, establishing a serious practical runtime limitation.
The test passed because it strictly verifies the reached equilibrium and
records the later failure. **The engineering experimental benchmark failed:**
the observed force is overpredicted, and the later deflections cannot be reached.
Successful mathematical energy consistency does not establish accurate RC
physics or sufficient nonlinear path robustness.

The current report is
`validation/solid_nonlinear/gill_no2_displacement_comparison.json`. It records the
constitutive-law revision and material-source SHA-256, exact command and elapsed
test time, source provenance, numerical tolerances, target outcomes and physical
assumptions. The solver's later virgin-tangent rank check does not change this
healthy clamped specimen's equations; this lengthy diagnostic was not repeated.

**Full nonlinear reinforced-concrete experimental validation is not established.**
The half-specimen boundary approximation, unmeasured elastic/softening
parameters, transverse-steel topology, confinement, bond-slip, geometric
effects, and cyclic concrete hysteresis require a separate calibrated and
independently checked specimen reconstruction. The initial spectral damage
material is insufficient to certify the full Gill cyclic response.

## Existing desktop workflow correction

The native-solid desktop hooks/tests in commit7f05871 were removed after the user clarified the required existing editable-frame Solid Analysis workflow. Their historical133-test completion claim does not describe the current implementation. Current actual-menu, case-control, load, reinforcement and fracture verification is recorded below. Ordinary frame Run dispatch remains unchanged.

## Existing editable-frame load transfer

The corrected frame-to-solid workflow is covered independently by
`test_solid_frame_loads.py`: 11 tests passed in 47.151 seconds against actual
Gmsh meshes of ordinary `.mf` frames, using their existing load records.
Uniform and partial piecewise-linear distributed forces, profile jumps,
distributed moments, exact interior point forces/moments, nodal forces/moments,
Global/Local axes, inclined members, offsets, cardinal positions, projection,
self-weight, case factors and selected-submodel exclusions are exercised.
The suite checks force AND moment resultants and exact quadratic displacement
virtual work for single-member distributed loads. Hollow tube and concave
arbitrary section cases also pass; circular/curved load introduction fails
explicitly. Invalid load references and distances are not silently snapped.

The unchanged Gmsh extraction checks passed 2/2 in 0.396 seconds and existing
frame/modal node-order regressions passed 4/4 in 1.057 seconds. No protected
solver source diff was present for these changes. See
[FRAME_LOAD_TRANSFER.md](FRAME_LOAD_TRANSFER.md) for the section traction
formulation, input conventions and limitations. These are load-transfer checks,
not evidence of concrete bending accuracy or physical crack propagation.

## Known numerical and physical limits

- The displacement Tet10 formulation can volumetrically lock as Poisson's ratio
  approaches 0.5 in nonuniform deformation. No B-bar, EAS, selective reduction
  or mixed-pressure capability is claimed. A constant-strain incompressible
  patch alone cannot establish freedom from locking.
- The additional total-Lagrangian continuum option includes objective Green strain and geometric stiffness. Reference-strain material laws are not general finite-strain plasticity. No solid eigenvalue buckling solver is added.
- Concrete uses a limited three-dimensional spectral damage law with separate
  tensile/compressive history and exponential softening. It has no concrete
  plastic strain, confinement failure surface or calibrated cyclic hysteresis.
  Steel J2 plasticity and the embedded axial steel law are separate formulations.
- Crack-band energy regularization controls the monotonic uniaxial energy for
  the chosen characteristic length in the separately verified parameter regime.
  At nonzero Poisson's ratio the energy-split material has coupled tensile and
  compressive branches; Gf/Gc are uncalibrated multiaxial parameters. It does not prove general multiaxial mesh
  objectivity or physical crack-path accuracy. A local damage flag is a numerical
  initiation indicator, not an explicit geometric crack.
- Perfect bond assumes compatible host displacement gradients and omits
  bond-slip. Automatically clipped bars require straight-sided hosts; curved
  hosts need explicitly contained segments. Reinforcement volume is not
  subtracted from concrete, limiting accuracy at high steel fractions.
- Force/displacement-controlled Newton stepping with cutback can handle many
  loading paths but cannot trace every unstable snap-back branch. Failed steps
  must report failure and preserve the last accepted history.
- The current 144-element experimental diagnostic needs 37.30 minutes and still
  fails after the first measured deflection. Accepted/rejected-step progress is
  now reported. Faster integration, accepted-state checkpoint reporting, and a better validated path strategy
  remain necessary before large concrete-solid production analyses.
- Integration-point tensors and material histories are primary results.
  Smoothed nodal contours are visualization summaries and must not be used as
  a physical crack reconstruction or substituted for integration-point data.

Protected frame, shell, modal, response-spectrum, buckling, production
time-history, general nonlinear-frame, and unrelated GUI source files must
remain outside this change. Regression outcomes and the precise modified-file
list belong in the final implementation handoff.

## Corrected workflow execution ledger (2026-11-06)

The existing `.venv-build\Scripts\python.exe` was used, without installation,
release rebuilding or validation-batch regeneration. All rows below passed.

| Focused suite | Distinct tests | Recorded execution |
|---|---:|---|
| Combined `test_solid_[!epad]*.py` | 150 | 104.205 s; shape/benchmark/material/element, actual frame loads/rebar/cases, support planes, result IO/viewer and geometric element checks |
| Additional engine nonstatic rejection | 1 | Final engine four-test suite passed in 0.939 s; its other three checks are already in the combined row |
| Ordinary beam fixture grid/load/save/reload | 1 | 0.098 s; user file hash unchanged |
| `test_solid_pipeline.py` | 13 | 0.779 s; retained legacy solid behavior and explicit failures |
| `test_solid_displacement_control.py` | 14 | 5.577 s; true multiplier/control, full Newton without Armijo, limit point, rollback, cyclic steel and guarded persisted continuation |
| `test_solid_dialog.py` | 10 | 60.087 s; actual MainWindow/menu/worker/Gmsh/AT1/result path, saved controls, original editable fields, partial-result labeling |
| `test_solid_phase_field_material.py` | 12 | 0.564 s; potential derivatives, objectivity, engineering shear and closure |
| `test_solid_phase_field.py` | 12 | Focused groups in PHASE_FIELD.md; includes actual 96-Tet10 notch growth, profile mesh convergence, phase KKT, closure, TL quadrature and failure rollback |
| `test_solid_acceptance_case.py` | 1 | Four reduced cases on the unchanged user beam; measured elapsed 808.953 s before final assertions |
| `test_solid_acceptance_report.py` | 1 | 0.031 s; independently compares executed force resultants/baselines with propped Timoshenko theory, without rerunning FEM |
| Protected existing node-order/frame-load/model-history/graphics | 141 | 4 + 44 + 61 + 32 checks, all passed |

This is 215 distinct solid checks plus 141 existing regressions across focused
runs, rather than a claim that the entire application suite ran. Two earlier
GUI reruns timed out at their unchanged 45-second asynchronous wait while a
large beam analysis shared CPU; the final full ten-test GUI run passed. No
physics tolerance was relaxed or failed numerical run reclassified.

Representative commands:

```powershell
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p 'test_solid_[!epad]*.py' -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_displacement_control.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_dialog.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_acceptance_case.py -v
```

The actual editable user beam used 388 Tet10 elements, 913 mesh nodes and 1034
embedded longitudinal segments, with four explicitly requested increments per
case. Its saved 1000 increments per case were parsed and preserved, but were
NOT executed. The four absolute targets -.03,+.03,-.03,+.03 m converged with
zero rejected targets, carrying actual baseline forces through true zero
crossings. Last-state residuals were below 0.00015 N, with control displacement
matching the requested targets. These runs used an elastic host and the saved
axial steel law; they do NOT establish concrete cracking accuracy.

The independent propped-beam reference and measured comparison are recorded in
`validation/solid_nonlinear/EDITABLE_BEAM_REFERENCE.md` and
`EDITABLE_BEAM_RESULTS.json`. First-point force error is about 0.467%; all four
final force errors are about 0.819%, within the independent 3% comparison.
The complete reduced-engine unittest passed in 809.276 s. A new beam-theory
assertion added afterward was checked against the executed report, avoiding
another long FEM run; that full updated test body was not rerun.
The earlier Gill No.2 nonlinear experimental
comparison remains an engineering FAILURE. No calibrated cracked-RC experiment
or generally mesh-converged fracture trajectory is claimed.

Protected solver directories have no source diff. Canvas/model/tree/normal
worker dispatch restore pre-native-GUI behavior; the remaining MainWindow
changes are the solid-dialog lifetime and safe bound undo receiver. The original
ordinary frame load/edit/history/render tests pass. Full modified-file details
are in IMPLEMENTATION_REPORT.md.
