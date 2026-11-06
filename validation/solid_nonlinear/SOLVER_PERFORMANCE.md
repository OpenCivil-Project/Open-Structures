# Solid continuum solver performance refactor

Status: complete. All four performance stages are committed, large-workload
measurements are complete, and the fixture-controlled full solid suite passed
270 tests with no skips. The 48 protected frame/node-order checks also passed.
The raw full run's three pre-existing local-model expectation failures were
reproduced against original code and are documented below. This report records
a performance-only change against
the original solver at `ab4567432a7b4ebab83052c32eeba4da01768c00`.

The final real-beam TL/keast14 assembly fell from **59.747 s to 2.929 s
(20.40x)** on the unchanged fixture freshly meshed at 0.15 m, with 4,018 Tet10
and 2,780 embedded steel segments. The 4,998-element synthetic TL/keast14
assembly fell from **90.573 s to 3.421 s (26.48x)**. The measured benefit combines
lazy diagnostics, eliminating duplicate Newton assemblies, batched material
integration and chunked element/bar mechanics. The final three-step
displacement-control benchmark took 0.400918 s original and 0.075021 s selected,
a 5.34x cumulative speedup.
Both used iterations `[3,4,4]`, three accepted steps and zero rejected attempts.
The stage 4 eight-case fixture report and actual meshed-beam check measured zero
relative differences in all reported numerical fields.

## Numerical contract and original oracle

The required relative norm bounds are 1e-10 for element/assembly stiffness,
internal force and trial histories, and 1e-9 for full-run displacements, reactions
and load multiplier. Newton iteration counts, accepted/rejected steps, errors,
quadrature, tolerances, tangents, line search, cutbacks and commit/rollback
semantics must remain unchanged. All arithmetic uses the existing float64 NumPy
precision. No material or modelling changes are part of this work.

The baseline was recorded and committed as `720c827` before production edits.
`tests/fixtures/solid_performance/original_arrays.npz` contains global K/f and
displacements for eight straight/curved, small-strain/total-Lagrangian,
virgin/damaged ConcreteDamage3D cases with embedded steel and keast14 integration.
`original_records.json` stores their trial histories, complete element/bar result
records, short-run outputs and provenance. Geometry and displacement seeds are
fixed. These fixtures are immutable during the refactor.

Scalar `ConcreteDamage3D.integrate`, `J2Steel3D.integrate`,
`NonlinearTet10.evaluate`, `TotalLagrangianTet10.evaluate` and
`EmbeddedBarSegment.evaluate` remain available as the reference APIs. The
original fixture records SHA256 digests of their ASTs; regression tests compare
the current bodies against those digests. Additional imports and neighboring
fast methods can change file hashes without changing these scalar bodies.
`tests/solid_performance_real_support.py` reads the original Newton module from
the immutable Git revision for driver comparisons; it does not substitute the
new driver into the original reference.

## Changes by stage and file

| Stage | Commit | Files and behavior |
| --- | --- | --- |
| Baseline | `720c827` | `tests/solid_performance_support.py`, `test_solid_performance_oracle.py`, original NPZ/JSON fixtures and `benchmark_solver_performance.py` freeze scalar outputs and provide repeatable measurements. |
|1: lazy records | `69da8e2` | `nonlinear_element.py`, `total_lagrangian.py` and `embedded_reinforcement.py` add `evaluate_trial()` alongside unchanged scalar `evaluate()`. `trial_response.py` defers point dictionaries, principal values, von Mises and TL Cauchy/deformation records. `result_snapshots.py` and `nonlinear_solver.py` retain independent accepted numerical snapshots while formatting public records on access. `solid_main_engine.py` selects saved states without formatting histories that will be discarded. |
|2: Newton reuse and assembly maps | `d9f24db` | `nonlinear_solver.py` reuses the complete accepted candidate assembly at the next Newton iteration, caches free masks/free-tangent maps and fixed CSC assembly indices, and scatters element forces in one bincount traversal. Invalid/rejected candidates keep the original exceptions and backtracking decisions. Public map mutations fall back to the original assembly checks. |
|3: batched material integration | `69a41da` | `materials.py` adds neighboring `integrate_batch()` entry points. `material_batch.py` supplies array-backed ConcreteDamage3D, J2, elastic and axial-steel integration with stacked spectral rotations using the original multiplication association. `material_trial.py` preserves original per-quadrature kinematics/accumulation while batching material points. `nonlinear_element.py` and `embedded_reinforcement.py` add `evaluate_batch_trial()` entry points; TL inherits the Tet10 entry point. `nonlinear_solver.py` dispatches eligible built-ins to it. Method guards and state fingerprints preserve custom hooks and direct history edits. |
|4: batched Tet10/bar mechanics | `bbabb43` | `batch_assembler.py` evaluates eligible elements and embedded bars in chunks of 256, gathering displacements and stacking cached geometry/history arrays. `nonlinear_solver.py` dispatches the batch evaluator, preserves separate continuum response stiffness, accumulates bars in original per-host order and scatters all forces in original element-then-bar order. `material_batch.py` preserves floating plastic tangents for public integer coefficient/matrix edits; `material_trial.py` replays scalar behavior for unsupported interpolation shapes. `test_solid_batch_assembly.py` and `test_solid_batch_edges.py` compare mechanics, records, history isolation and errors to the scalar oracle. `solid_performance_support.py` records separate fast-helper source hashes. |

Stage 1 public mapping/list/result output remains compatible with the viewer,
solid_result_io and saved history selection. Snapshots preserve the displacement,
material histories and response data of the accepted state without reevaluating
against later committed histories. Custom material hooks keep scalar behavior.

The final fast assembler groups compatible kinematics, quadrature and materials,
then evaluates F, Green-Lagrange strain, B, stress/tangent, internal force and
material/geometric stiffness across each chunk. Matrix products retain the
original operand association. A short loop over quadrature points retains the
original addition order while each operation evaluates all elements in the
chunk. Geometric stiffness fills the three component-diagonal blocks directly
instead of allocating an `np.kron` result for every point. Embedded-bar
small-strain and TL mechanics use the same approach, including the original
stretch norm and separate material/geometric additions.

Packed point histories use contiguous arrays and mutation-sensitive caches;
dict conversion occurs at public state/record boundaries. Each response holds
only its own state/output slices, without a parent stress/tangent batch.
Committed responses and deferred saved states remain independent of later trial,
history, parameter or geometry edits. Existing capture/restore/signature code
continues to receive the original dict histories.

Unsupported arrays, overridden hooks and exceptional inputs replay the complete
original scalar element-then-bar evaluation order. This preserves the first
error type/message, including invalid committed histories preceding later
element inversion, characteristic-length checks and collapsed TL bars. Legal
public mutations such as shortened quadrature weights, unsigned DOF maps and
negative bar-host aliases retain the scalar behavior through fallback.

The initial stage 2 CSC cache accumulated duplicate stiffness entries in input
order. Although assembly differences were tiny, the actual beam's rigid-link
penalty amplified them into a 3.59e-9 relative reaction difference, exceeding the
1e-9 full-run requirement. The cache was corrected to reproduce the original
SciPy COO-to-CSC sorted duplicate accumulation order. The repeated actual-beam
check then reported 0.0 differences for displacements, reactions, external loads
and lambda. The acceptance criterion was not relaxed.

## Stage measurements

Times are non-gating wall-clock measurements on the existing Windows build
environment, NumPy 1.26.4. They are observations on this machine, not a universal
runtime guarantee. The original and optimized paths are measured side by side.
No BLAS/thread setting or numerical option is changed by the benchmark.

| Measurement | Original selected path before edits | Stage 1 selected | Stage 2 selected | Stage 3 selected | Stage 4 selected |
| --- | ---: | ---: | ---: | ---: | ---: |
| Six-element TL/keast14 assembly, ms |73.693 |96.113 |75.567 |26.950 |6.484 |
| Three-step displacement-control driver, s |0.386467 |0.679402 |0.202426 |0.100716 |0.129686 |

The initial baseline and stage 1 logs used short individual-call samples and show
substantial scheduling/noise variation, including slower selected measurements.
They are retained as the actual historical measurements. Ratios between those
runs cannot isolate an implementation effect. From stage 2 onward, each element
sample averages enough calls to span roughly 0.1 s before the median is taken;
final side-by-side large-workload measurements are the primary performance
evidence.

| Stage 2 side-by-side workload | Original, ms/assemble | Selected, ms/assemble | Cumulative original/selected speedup |
| --- | ---: | ---: | ---: |
| Small-strain/four, six elements |17.193 |13.643 |1.26x |
| TL/four, six elements |22.153 |20.329 |1.09x |
| TL/keast14, six elements |74.436 |75.567 |0.985x |
| Small-strain/keast14, six elements |55.194 |47.276 |1.17x |

The stage 2 full-driver comparison of 0.419383 s original against 0.202426 s selected
is 2.07x cumulative. Dividing stage 1's selected 0.679402 s by stage 2's selected
0.202426 s gives 3.36x as a historical incremental ratio; the sampling noise and
different runs prevent treating 3.36x as an isolated stage 2 performance claim.
Every JSON `assembly_speedup` is a cumulative ratio against the preserved
original scalar assembly measured in that same run, not a consecutive-stage
incremental ratio.

| Stage 1 side-by-side workload | Original, ms/assemble | Selected, ms/assemble | Cumulative original/selected speedup |
| --- | ---: | ---: | ---: |
| Small-strain/four, six elements |31.289 |28.549 |1.10x |
| TL/four, six elements |36.628 |40.879 |0.896x |
| TL/keast14, six elements |148.501 |96.113 |1.55x |
| Small-strain/keast14, six elements |76.987 |75.105 |1.03x |

Stage 1's same-run original/selected full-driver ratio was 0.534515/0.679402 =
0.787x. Lazy records removed eager diagnostic work and formatting of discarded
states, but these noisy early measurements did not establish a full-driver
speedup. They are reported as measured rather than replaced with an estimate.

| Stage 3 side-by-side workload | Original, ms/assemble | Selected, ms/assemble | Cumulative original/selected speedup |
| --- | ---: | ---: | ---: |
| Small-strain/four, six elements |47.810 |21.269 |2.25x |
| TL/four, six elements |41.058 |24.950 |1.65x |
| TL/keast14, six elements |75.095 |26.950 |2.79x |
| Small-strain/keast14, six elements |65.876 |14.638 |4.50x |

Stage 3's full-driver side-by-side comparison is 3.98x cumulative. The historical
stage 2/stage 3 selected-driver ratio is 2.01x; the TL/keast14 selected-assembly
ratio is 2.80x. Those are labelled incremental comparisons between separate
stage logs, with the same machine/scheduling limitations noted above. The
individual TL/keast14 element sample was 21.869 ms scalar versus 4.036 ms with
material batching (5.42x), and its variation relative to assembly averages shows
why final large-workload assembly results carry more weight than isolated calls.

| Stage 4 side-by-side workload | Original, ms/assemble | Selected, ms/assemble | Cumulative original/selected speedup |
| --- | ---: | ---: | ---: |
| Small-strain/four, six elements |17.132 |2.885 |5.94x |
| TL/four, six elements |23.950 |3.887 |6.16x |
| TL/keast14, six elements |92.281 |6.484 |14.23x |
| Small-strain/keast14, six elements |153.083 |5.520 |27.73x |

Stage 4's side-by-side full-driver comparison is 3.23x cumulative. The historical
stage 3/stage 4 selected TL/keast14 assembly ratio is 4.16x; the selected-driver
ratio is 0.777x. These separate-run ratios include scheduling and setup noise;
the tiny-driver result does not establish an incremental stage 4 solve speedup.
`PERFORMANCE_STAGE4.json` retains the complete measurements and source hashes.

## Final large-workload measurements

These are median times from three complete original and selected assemblies,
run without concurrent test/benchmark jobs. The synthetic mesh has 4,998 Tet10,
45,009 DOFs and no bars. The real fixture was freshly meshed at an explicit
0.15 m target size and produced 4,018 Tet10, 7,910 nodes, 23,730 DOFs and 2,780
embedded steel segments. Original and selected paths use the same mesh,
displacements, materials, quadrature and bars for each comparison. All three
configurations use ConcreteDamage3D. Setup/meshing time is recorded separately
and excluded from assembly throughput.

| Workload | Mechanics/quadrature | Original, s/assemble | Selected, s/assemble | Original, ms/element | Selected, ms/element | Cumulative speedup |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Synthetic, 4,998 elements | Small strain/four |25.4357 |1.7154 |5.0892 |0.3432 |14.83x |
| Synthetic, 4,998 elements | TL/four |20.7800 |2.0159 |4.1577 |0.4033 |10.31x |
| Synthetic, 4,998 elements | TL/keast14 |90.5728 |3.4206 |18.1218 |0.6844 |26.48x |
| Real beam, 4,018 elements + 2,780 bars | Small strain/four |11.5086 |1.4350 |2.8643 |0.3571 |8.02x |
| Real beam, 4,018 elements + 2,780 bars | TL/four |17.9463 |1.5097 |4.4665 |0.3757 |11.89x |
| Real beam, 4,018 elements + 2,780 bars | TL/keast14 |59.7467 |2.9285 |14.8697 |0.7289 |20.40x |

Assembly ms/element includes sparse scatter, force assembly, and, for the real
beam, embedded bars and rigid-link penalties. It is the amortized selected fast
path rate. The scalar API is intentionally preserved and does not become the
all-element batched assembler. Its separate direct-call samples are:

| Workload | Mechanics/quadrature | Scalar `evaluate`, ms | Lazy `evaluate_trial`, ms | Material-batched `evaluate_batch_trial`, ms |
| --- | --- | ---: | ---: | ---: |
| Synthetic | Small strain/four |4.6321 |1.9932 |1.4766 |
| Synthetic | TL/four |3.1598 |2.7694 |1.9668 |
| Synthetic | TL/keast14 |11.5236 |10.0828 |4.5601 |
| Real beam | Small strain/four |2.8646 |2.0451 |1.3129 |
| Real beam | TL/four |3.3078 |3.2957 |2.1153 |
| Real beam | TL/keast14 |13.4843 |12.8986 |4.0620 |

The final tiny-driver comparison is 5.34x cumulative and keeps iterations
`[3,4,4]`, three accepted steps and zero rejected attempts. Its numerical
differences and all eight frozen assembly K/f/history differences are 0.0.
[PERFORMANCE_FINAL.json](PERFORMANCE_FINAL.json) records full-precision times,
sample counts, mesh/source hashes, original scalar AST hashes and the separate
fast-helper hashes. Its revision field was captured before the stage 4 commit;
the measured source-body hashes match committed stage 4 `bbabb43`. No original
fixture was regenerated for these measurements.

## Actual editable beam and explicit small-step override

The checked-in `tests/fixtures/solid_existing_beam.mf` was meshed using actual
Gmsh at 0.6 m target size: 388 Tet10, 913 nodes and 1034 embedded steel segments.
`real_beam_mesh.npz`/`real_beam_mesh.json` preserve the generated mesh, original
frame raw data, actual loads/supports, bar definitions and saved case options.
The fixture SHA256 is
`0b8b87cb036180ae23dc9590168e2ca4f6837cfed7fb0ff8d1472f6955d37ea8`;
the model file was not modified.

**Explicit performance-only SMALL STEP OVERRIDE:** the numerical oracle uses
two requested factors `[0.5,1]` and final U3 target `-1e-5 m`. It does not execute
the saved path with 1,000 increments or the saved -0.03 m target. Saved Newton options and
control tolerance are retained. The workload explicitly selects local
ConcreteDamage3D while preserving the mesh's existing E/nu and all embedded
steel definitions. Its small target stays on the virgin branch; damaged states
are exercised separately by the assembly and material tests.

The immutable-original run took 117.057 s, accepted both steps with iterations
`[3,3]`, and rejected no attempts. `real_beam_original.json.gz` stores its complete
result plus the original solver source, scalar-method and mesh/source hashes.
After the stage 2 accumulation-order correction, the selected result matched
the original with 0.0 norm differences for u, reactions, loads and lambda.
The selected fixture-test runtime includes setup and full-record comparison;
it is not used as an isolated full-driver speedup measurement.

## Verification and benchmark commands

The recorded stage 4 eight-case maximum relative differences are all 0.0 for
K, f, concrete trial states and embedded-bar trial states. The short-run final
u/reaction/lambda differences are all 0.0 with unchanged `[3,4,4]` iterations.
Focused lazy-response/history and Newton tests check aliasing, saved-state
selection, ordinary/custom hooks, invalid candidate behavior, on/off line
search, load/displacement control and exact sparse/free-tangent data.
Stage 3's material batch suite passed 11 checks in 2.932 s, covering virgin/
damaged and mixed/shear concrete, repeated/zero eigenvalues and trace,
divided-difference thresholds, J2 yielding/admissible histories, axial steel,
custom hooks, invalid-input exception order and complete deferred records.
Observed stage 3 maximum relative differences were 0.0 for concrete, 2.18e-17 for
J2 and 2.84e-17 for element/bar comparisons; the subsequent complete-suite run
observed 8.82e-17 for material-batched element/bar comparisons. The 13 performance regression checks
passed in 10.449 s. Its actual meshed-beam oracle passed in 57.930 s with
unchanged `[3,3]` iterations, two accepted steps, zero rejections and all reported
final u/reaction/load/lambda norm differences 0.0. These are numerical test
results. `PERFORMANCE_STAGE3.json` contains its measured throughput and the
eight-case/short-run zero-difference report.

Stage 4's eight mechanics checks passed, covering straight and randomly curved
Tet10 geometry, virgin/damaged histories, four/keast14 rules, mixed material and
kinematics groups, chunk boundaries, nested state/geometry/parameter edits,
zero/repeated eigenvalues, zero trace, tension/compression/shear and collapsed-bar
thresholds. Concrete continuum/bar K/f tests additionally require bitwise
equality to the scalar products and quadrature additions; broader comparisons
measured a maximum stiffness relative norm of 6.659710679516622e-17 in a mixed-J2
case, with internal force, histories, records and bar stiffness differences 0.0.
The eight-check run took 13.428 s. Ten edge checks passed for first-error
ordering, independent point/record/committed sources, continuum-only response
stiffness, integer plastic tangents and the public-map/interpolation fallbacks.
The 13 performance checks passed with final batch dispatch. The actual-beam hard
oracle passed again with iterations `[3,3]`, two accepted steps, zero rejections
and 0.0 final u/reaction/external-load/lambda differences. Its 93.944 s test
runtime includes setup and complete-record comparison, and is not a throughput
measurement.
Protected final regressions passed separately: 44 frame-load checks in 1.481 s
and four static/modal node-order checks in 0.516 s. Diffs in the protected solver
directories are empty.

| Observed equivalence comparison | Maximum relative norm difference |
| --- | ---: |
| Concrete batch stress/tangent/state/output |0.0 |
| J2 material batch |2.18e-17 |
| Material-batched element/bar mechanics, latest complete suite |8.82e-17 |
| Fully batched element stiffness, broader mixed-material suite |6.659710679516622e-17 |
| Fully batched force/history/record/bar stiffness checks |0.0 |
| Eight frozen global assembly K/f/trial-state cases |0.0 |
| Short three-step final u/reaction/lambda |0.0 |
| Actual beam two-step final u/reaction/external-load/lambda |0.0 |

The largest reported numerical difference across these comparisons is
**8.82e-17**, below the 1e-10 required norm bound. The concrete
golden assemblies and both short full-run final states are exactly equal in the
reported numerical arrays; the equivalence tests retain the stricter original
requirements rather than using benchmark speed as an acceptance criterion.

The unmodified full `test_solid_*.py` discovery ran 270 tests in 665.009 s:
267 passed and three failed in `test_solid_frame_case.py`. That class prefers
the user's existing local `validation/solid_nonlinear/nonlinearstatic.mf` when
present, whereas its assertions expect the checked-in fixture's controls and
loads. The local GRAV case has `max_total_steps`, `min_steps` and
`max_saved_states` equal to 5 rather than the expected 1,000, and the local DEAD
pattern includes an additional joint-2 FZ load of -1 MN (scaled to -2 MN in the
case-factor test) where the test expects pure selfweight.

An isolated replay with `frame_case.py` and `NewtonOptions` loaded from the
immutable original Git revision reproduced the same three failure IDs and
messages. Running all 11 unchanged frame-case checks with the checked-in
fixture passed. Both model file hashes remained unchanged. These are existing
local-model expectation mismatches, not accepted solver-equivalence changes.
The final full-suite runner using a narrowly scoped fixture selection for this
class passed **all 270 tests in 503.225 s, with no failures, errors or skips**.
It included the explicit two-step real-beam oracle. No test method, saved model
or production case planning was edited. All other test classes retained their
usual input selection, including the local user model where ordinarily used.

`run_performance_regressions.py --fixture-case-plan` temporarily changes only
`ExistingFrameCaseTests.setUpClass` source-file selection to the checked-in
fixture. Every test method and other class retains its usual behavior and model
selection. `--real-oracle` enables the existing two-step oracle flag inside
Python; `--log` writes and mirrors output inside Python, keeping the shell
invocation a plain command.

```powershell
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_performance_oracle.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_lazy.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_performance_storage.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_performance_newton.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_material_batch.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_batch_assembly.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_batch_edges.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p 'test_solid_*.py' -v
.\.venv-build\Scripts\python.exe validation/solid_nonlinear/run_performance_regressions.py --real-oracle --fixture-case-plan --log .agent/solid_full_fixture_regressions.log
.\.venv-build\Scripts\python.exe validation/solid_nonlinear/benchmark_solver_performance.py --repeats 7 --equivalence --output validation/solid_nonlinear/PERFORMANCE_STAGE4.json
.\.venv-build\Scripts\python.exe validation/solid_nonlinear/benchmark_solver_performance.py --repeats 7 --large-synthetic --synthetic-elements 5000 --large-repeats 3 --real-beam --remesh-real --real-mesh-size .15 --equivalence --output validation/solid_nonlinear/PERFORMANCE_FINAL.json
```

The approximately 5,000-element synthetic workload is a conforming 4,998-Tet10
structured block mesh with shared midsides and no bars. The final real workload
freshly meshes the unchanged editable fixture at 0.15 m, matching the reported
slow-analysis context, with all resulting embedded segments. The frozen
0.6 m, 388-element/1,034-bar snapshot is used for the two-step solver equivalence
test; that test fixture mesh does not change the solver's mesh or quadrature
defaults. Both large performance workloads benchmark
small-strain/four, TL/four and TL/keast14, reporting element ms/call plus original
and selected seconds/assemble and assembly ms/element. Large assembly samples
execute complete calls without an extra discarded warmup. `--remesh-real`
rebuilds the actual fixture mesh; `--real-mesh-size` controls that explicit
benchmark mesh size. Original and selected assembly use the same freshly
generated mesh in each comparison. Timings do not set test pass/fail thresholds.

The original condensed SI line-search-on benchmark hit a residual-floor
backtracking failure near tiny displacements, both with extreme strict options
and ordinary default options. That existing behavior was left unchanged. The
Newton on/off equivalence tests use a well-conditioned scaled workload with
the original defaults to check identical decisions. No tolerances, formulation
or failure condition was modified to make a benchmark converge.

## Modelling issues intentionally unchanged

This refactor leaves ConcreteDamage3D as the existing damage model. It does not
add plasticity, confinement, bond slip, ties/hook calibration or resolve general
volumetric locking and nonlinear RC experimental validation. Existing AT1
growth, profile and KKT regression checks passed in the final full suite; its
formulation and propagation behavior remain unchanged. AT1 results remain
diffuse fracture fields; explicit crack faces/contact and a
verified combined AT1+CDP formulation are outside this change. Existing Gill No2
experimental discrepancies remain unresolved. Numerical equivalence to the
original solver does not establish those missing physical capabilities.

No observed behavioral discrepancy has been accepted as part of the refactor.
The transient sparse-order and integer-tangent discrepancies were corrected,
and their regression tests retain the original accuracy criteria. Quadrature,
step defaults, tolerances, convergence/cutback/line-search decisions, material
formulations, commit/rollback semantics and public result formats are preserved.
