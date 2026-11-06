# Nonlinear solid implementation report

Delivered a working small-strain material-nonlinear Tet10 continuum increment
with independent 3D constitutive integration, quasi-static equilibrium,
perfect-bond reinforcement and integration-point results. **The full reliable
reinforced-concrete mission remains incomplete:** concrete plasticity,
confinement, general locking resistance, mesh-objective fracture and accurate
experimental cyclic prediction are not delivered.

## Implementation

- Retained the mathematically correct affine elastic Tet10 formulation and
  batch stiffness. Added certified curved mapping validity, integrated volumes,
  body-force consistency, inverse mapping and positive higher integration rules.
  Corrected the production Gmsh-to-internal midside8/9 permutation, verified
  against actual Gmsh-generated geometry rather than assuming its node order.
- Added a six-component, engineering-shear 3D material interface with pure trial
  states, algorithmic tangents and point-owned committed history. Implemented
  isotropic elasticity, J2 steel and axial reinforcement plasticity.
- Concrete is a limited potential-based spectral strain-energy damage model
  with separate tension/compression histories and energy regularization.
  The first effective-stress split was rejected after a closed-cycle energy
  defect was found. The replacement passes potential/tangent/dissipation checks;
  it is not concrete damage plasticity or a calibrated RC cyclic material.
- Added Newton residual/tangent assembly, prescribed displacement elimination,
  backtracking, cutbacks, explicit failure/partial results and nonproportional
  callback paths. Failed trials never commit material history.
- Added host-gradient-compatible reinforcement with independent axial material
  histories, exact line clipping across affine Tet10 hosts, shared-face handling
  and rejection of outside or overlapping host intervals. Steel volume is
  additive and bond is perfect.
- Added native solid analysis-file connectivity and solid-only material
  selectors. Corrected solid load
  rebuild accumulation, single case-factor scaling of self-weight, and sorted
  node indexing. Legacy E/nu solid models retain elastic analysis.
- Preserved point tensors/states, physical integration weights, accepted-step
  histories, reactions and steel response in atomic JSON. Solid viewer supports
  principal/strain/damage fields, quadratic face deformation and bar contours.
  Display smoothing is explicitly distinct from raw results and physical cracks.

## Desktop integration correction

The initial API tests did not verify the complete desktop workflow. The desktop
ignored native solid keys, removed them when saving, displayed only joints, and
sent the model to frame solvers that returned zero/invalid results. Those runs
are invalid. The repaired workflow preserves native connectivity/material/
reinforcement/prescribed fields, displays exterior quadratic faces in the main
canvas and model browser, dispatches normal Run to the native solid solver, and
opens its solid results viewer. Frame solver mathematics remain unchanged.
Wrong-domain and unsupported mixed/modal/geometric/chained cases fail explicitly.
Solid logging no longer retains global stdout wrappers for deleted Qt widgets;
the main window's undo clean-state signal uses its bound receiver for teardown.

New integration source: `app/graphic/solid_render.py`, `app/solid_gui.py`,
`gui_adapter.py`, and `model_persistence.py` (the latter two in this directory).
Necessary shared hooks: `core/model.py`, `core/model_tree.py`, `app/canvas.py`,
`app/main.py`, `app/solver_worker.py`, `app/solver_process.py`,
`app/solver_runner.py`, and `app/dialogs/solid_analysis_dialog.py`.
Tests cover actual model load/save, native canvas geometry, worker/subprocess/
QProcess routing, and a real MainWindow open/save/Run/result sequence. An
explicit Windows OpenGL check captures the visible model and damage viewer.

## Verification actually executed

Existing `.venv-build` Python and dependencies were used. Outside-sandbox shell
approval was required because the sandbox could not read its base interpreter.
No dependencies were installed, releases rebuilt or validation batches regenerated.

| Focused suite | Passing methods |
|---|---:|
| `test_solid_tet10.py` | 17 |
| `test_solid_materials.py` | 26 |
| `test_solid_nonlinear.py` | 18 |
| `test_solid_results.py` | 15 |
| `test_solid_pipeline.py` | 13 |
| `test_solid_benchmarks.py` | 9 |
| `test_solid_gmsh.py` | 2 |
| `test_solid_example.py` | 1 |
| `test_solid_model_persistence.py` | 9 |
| `test_solid_canvas.py` | 11 |
| `test_solid_gui_routing.py` | 10 |
| `test_solid_gui.py` | 1 desktop + 1 explicitly selected native Windows capture |
| Existing `test_solver_node_order.py` | 4 |
| Existing `test_graphics_canvas.py` | 8 |
| Existing `test_frame_load_render.py` | 13 |
| Existing `test_model_history*.py` | 61 |

These 219 focused checks (133 solid including the explicitly selected Windows
capture, plus 86 existing shared/frame regressions) include diagnostic/provenance
software checks; a passing
diagnostic execution does not mean experimental prediction accuracy passed.
The active experimental displacement study is reported separately in
[VERIFICATION.md](VERIFICATION.md). That report records discrepancies and any
unreached targets without fitting parameters or relaxing equilibrium criteria.

Final combined run:

```powershell
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p "test_solid_[!e]*.py" -v
```

The repaired desktop increment ran 132 tests in 26.925 seconds: 131 passed,
with the optional native Windows capture skipped in this offscreen combined
run. Its separately selected Windows run passed both desktop checks in
35.576 seconds, and the native example's analytical check passed separately
in 1.214 seconds. Model history (61) and frame/modal node-order (4) regressions
passed in 4.655 and 1.314 seconds; existing graphics (8) and frame-load rendering
(13) regressions also passed. The initial combined attempt exposed a test-only
QCoreApplication/QApplication conflict; retaining a widget-capable QApplication
fixed it without skipping checks. Native model/damage screenshots were captured
with a valid Windows OpenGL context and visually inspected.

The prior experimental reporter's software check passed, but its engineering
benchmark failed; that expensive study was not rerun for desktop integration:
199.037 kN predicted versus147.75 kN measured at0.49068 mm (+34.71%); the next
three targets were unreached. The 144-element run took2,238.287 seconds and
ended after21accepted/20rejected attempts, last displacement0.556231 mm.
This is a convergence, accuracy and practical runtime limitation.

The minimum requested analytical categories are represented by independent
patch, tension, compression, 3D elasticity, end-moment cantilever, nearly
incompressible, distorted geometry, material integration and global equilibrium
tests. The nearly incompressible nonuniform test detects locking rather than
certifying its absence. The published Gill comparison uses local sourced data;
the original publication and inferred data units still need independent review.

Offscreen Qt verification checks actual widget/mesh/selector/rebar data plumbing.
It does not establish visually correct GPU painting on a displayed window.
The existing saved 500 numerical assertions were not rerun: their aggregate
solver-source digest includes changed solid files and is now stale.

## Changed files

All implementation changes are inside `core/solver/solid_elements/`:

| File | Purpose |
|---|---|
| `tet10.py` (new) | Shared kinematics, mapping certificate, integration, body loads |
| `solid_element_library.py` | Tet10 elastic compatibility using verified geometry |
| `materials.py` (new) | 3D/axial material interfaces and constitutive laws |
| `nonlinear_element.py` (new) | Internal forces, tangent and point state management |
| `nonlinear_solver.py` (new) | Independent quasi-static nonlinear equilibrium |
| `embedded_reinforcement.py` (new) | Perfect-bond bars and host clipping |
| `solid_assembler.py` | Package imports and idempotent legacy elastic load build |
| `solid_data_manager.py` | Native solids, material options, ordering and self-weight |
| `solid_main_engine.py` | Nonlinear/native pipeline, consistent failure return, persistence |
| `solid_mesher.py` | Package-safe bridge and correct Gmsh midside normalization |
| `solid_result_io.py` (new) | Atomic JSON, states and point/component recovery |
| `solid_color_mapper.py` | Weighted IP smoothing and quadratic surface facets |
| `solid_results_viewer.py` | Solid-only result selectors, correct units and rebar overlays |
| `MATERIALS.md` (new) | Constitutive derivations, calibration and physical limits |
| `NONLINEAR_SOLIDS.md` (new) | Tet10/Newton/bar equations, API/file use and limitations |
| `VERIFICATION.md` (new) | Analytical tolerances, experimental comparison and limits |
| `IMPLEMENTATION_REPORT.md` (new) | Delivery/file map and execution record |

New verification files: `tests/solid_test_support.py`,
`tests/test_solid_tet10.py`, `tests/test_solid_materials.py`,
`tests/test_solid_nonlinear.py`, `tests/test_solid_results.py`,
`tests/test_solid_pipeline.py`, `tests/test_solid_benchmarks.py`,
`tests/test_solid_experimental.py`, `tests/test_solid_gmsh.py`,
`tests/test_solid_example.py`.

New benchmark artifacts: `validation/solid_nonlinear/README.md`,
`experimental_comparison.py`, `gill_no2_source.json`,
`gill_no2_elastic_comparison.json`, `gill_no2_displacement_comparison.json` and
`rc_tension_patch.mf`, plus the explicitly rejected historical study under
`archive/`. Existing PEER
observations and frame numerical outputs were not modified.

Local ignored `.agent/PROJECT_MEMORY.md` and `.agent/HANDOFF.md` were updated.
They remain untracked as requested.

The supplied RC tension patch runs directly through the native solid pipeline
without Gmsh. It matches the analytical material/steel envelopes and work, with
five accepted states, 24 concrete integration points and maximum displacement
0.0008 m. Its nu=0/homogeneous-field idealizations are explicit.

## Protected systems

No frame, beam, cable, shell, linear-static, modal, response-spectrum, buckling,
general nonlinear-frame, production time-history or OpenSees analysis
formulation source was changed. Protected solver directory diffs are empty.
Necessary shared desktop loading/saving/drawing/dispatch/result hooks are listed
above; frame routing, rendering, node-order and model-history regressions pass.
Unrelated GUI behavior was not refactored.

## Remaining engineering work

1. Select and independently verify concrete plasticity/confinement and cyclic
   laws suitable for RC, rather than promoting this damage research increment.
2. Reconstruct experimental boundaries, units, measured/calibrated materials and
   transverse reinforcement before accepting quantitative specimen predictions.
3. Verify a stabilized mixed/EAS/locking treatment; the simple mean B-bar option
   was rejected because it introduces at least three spurious modes.
4. Establish nonlinear quadrature and mesh convergence, orientation-sensitive
   crack-band behavior and fracture objectivity on independent benchmarks.
5. Address bond-slip, steel Bauschinger behavior, concrete displacement by bars
   and unstable postpeak continuation where the application requires them.
