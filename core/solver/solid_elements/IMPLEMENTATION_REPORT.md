# Nonlinear solid implementation report

The implementation extends the EXISTING frame-to-solid Solid Analysis workflow.
Editable beams, sections, section reinforcement and existing loads remain the
source model. No independent editable solid element, custom reinforcement editor
or ordinary-frame Run dispatch is added. The earlier native-solid GUI additions
in `7f05871` are removed, including their native RC patch. The retained solid
mathematical modules remain useful through the existing mesher and scripting API.

## Implemented

- Validated Tet10 quadratic kinematics, mapping, quadrature and tensor recovery.
- Independent 3D material trial/commit interface, elasticity, J2 steel, local
  spectral tensile/compression concrete damage and axial embedded steel.
- Existing joint, member point and distributed force and moment transfer with exact
  section resultants and polynomial virtualwork; saved directions/profiles,
  offsets, cardinal positions, projection and load factors are reused.
- Existing beam/column longitudinal reinforcement layouts and saved steel
  properties embedded with perfect bond into host Tet10 displacements.
- Independent Newton force equilibrium, actual-load-multiplier displacement
  control, cutbacks, pure trial rollback and accepted-state continuation.
- Existing static case plans/absolute displacement targets/previous-case chains.
- Objective total-Lagrangian Tet10 and embedded-bar geometric stiffness for
  saved P-Delta/large-rotation continuum requests. Stress measures are explicit.
- Spatial irreversible AT1 phase-field fracture using Tet10 displacement and
  continuous corner-linear phase; current tensile-energy minimization and
  independent phase KKT plus full mechanical convergence before commit.
- Saved quadrature/history/phase/reinforcement results, accepted-step browser,
  phase contours and labeled regularized fracture iso-surface; computed band
  extension/compression does not claim an explicit displacement gap.
- Existing Solid Analysis dialog material inputs, saved-case controls, worker
  signal logging, editable-model save, preview and separate solid resultfiles.
- Solid support caps now use actual endplanes instead of a mesh-dependent rigid
  slab; Boolean fragments preserve intermediate joint interfaces. Gmsh sessions
  finalize on failure and do not replace the process signal handler.

## Verification and benchmark limits

215 distinct solid tests and 141 existing regressions passed across the focused
runs recorded in VERIFICATION.md. On the unchanged user beam, all four absolute
targets (-30,+30,-30,+30 mm) converged with 16 accepted steps and no rejected
targets. The reduced run took 809.276 s. Final load magnitudes agree with an
independent reinforced-section propped Timoshenko reference within 0.819%.
This run deliberately used an elastic concrete host; spatial fracture behavior
is independently tested in the phase-field suite. It is not a cracked-RC
experimental accuracy claim or an execution of the saved 1000 steps per case.

Refer to VERIFICATION.md for exact commands and outcomes actually executed, and
PHASE_FIELD.md for AT1 energy, crack-profile/mesh and TL quadrature comparisons.
The real desktop test opens/saves an ordinary frame model and uses its existing
menu, Gmsh, reinforcement, actual solver and viewer. This establishes workflow
compatibility; it alone does not establish concrete flexural accuracy.

The user supplied 12 m nonlinearstatic.mf defines two 6 m beams, actual .3x.6 m
B30x50 section and existing column-layout longitudinal bars, middle GRAV
-100kN, and four chained absolute U3 targets -.03,+.03,-.03,+.03m with P-Delta.
Saved settings request 1000 increments per case. Reduced integration tests must
state their explicit override and must not be reported as 1000-step verification.
The user file is preserved; a minimal ordinary-frame test fixture provides
reproducibility when that local source file is absent.

The previous Gill No.2 experimental local-damage benchmark FAILED: first point
was 34.71% too strong and later targets were unreached. It was not repeated or
reclassified by these changes. AT1 homogeneous onset, profileenergy and actual
notched-field growth establish specific mathematical/numerical behavior, not
calibrated RC experiments, arbitrary mesh-independent crack paths or certified
structural predictions.

## Known limitations

- AT1 produces a diffuse fracture band, not explicit crack faces or contact.
  Compression closure uses the spectral strain split; friction, aggregate
  interlock and arbitrary transverse tensile contact states are absent.
- Concrete plasticity, confinement, compression failure surfaces and calibrated
  cyclic hysteresis remain unavailable. Local compression damage and spatial
  tensile fracture are separate alternatives, not a combined verified CDP law.
- Existing longitudinal steel is supported; ties, hooks and bond slip are not
  automatically included. Isotropic steel hardening omits Bauschinger behavior.
- The fused/fragmented host mesh has one continuum material. Heterogeneous
  concrete/structural-steel host domains fail explicitly instead of silently
  using the first material. Reference-strain steel is not finite-strain plasticity.
- Legacy linear support-cap penalty kinematics and conditioning require checks
  when rotations are appreciable. Displacement Tet10 can volumetrically lock.
- AT1 length/strength are coupled, mesh resolution is enforced by default, and
  TL/nonpolynomial integration still needs application-specific convergence.
- Staggered AT1 convergence finds a stationary constrained solution; no global
  minimum/path uniqueness is guaranteed. Unstable snapback may still fail.
- Chained Full Load continuations and nonstatic continuum cases are rejected.
  Large 3D meshes with many fully saved states can be expensive in time/memory.

## Files changed by the correction

Solid sources: solid_data_manager.py, solid_mesher.py, solid_load_transfer.py,
frame_reinforcement.py, frame_case.py, nonlinear_element.py, nonlinear_solver.py,
embedded_reinforcement.py, total_lagrangian.py, phase_field_material.py,
phase_field_solver.py, phase_field_visualization.py, tet10.py, solid_main_engine.py,
solid_result_io.py, solid_results_viewer.py. Documentation: this report,
NONLINEAR_SOLIDS.md, VERIFICATION.md, FRAME_LOAD_TRANSFER.md, PHASE_FIELD.md,
and validation/solid_nonlinear/EDITABLE_BEAM_REFERENCE.md, EDITABLE_BEAM_RESULTS.json
and editable_beam_reference.py.

Existing GUI: app/dialogs/solid_analysis_dialog.py; app/main.py retains only
SolidAnalysisDialog lifetime and safe bound undo callback. app/canvas.py,
app/solver_worker.py,app/solver_runner.py,app/solver_process.py,core/model.py and
core/model_tree.py restore their pre-native-GUI behavior. Removed modules:
app/solid_gui.py,app/graphic/solid_render.py,solid_elements/gui_adapter.py,
solid_elements/model_persistence.py, their native-GUI tests and nativepatch.

Tests cover existing frame loads/rebar/cases, actual desktop flow, augmented
control, geometric elements/bars, supports, phase constitutive/global behavior,
quadrature and resultdisplay/persistence. Protected frame/beam/cable/shell,
linear-static/modal/RSA/buckling/generalframe-nonlinear/time-history/OpenSees
analysis mathematics are unchanged. See final verification for regression
results and source-diff checks before relying on this statement.

## Complete correction file list

- `app/canvas.py`
- `app/dialogs/solid_analysis_dialog.py`
- `app/graphic/solid_render.py`
- `app/main.py`
- `app/solid_gui.py`
- `app/solver_process.py`
- `app/solver_runner.py`
- `app/solver_worker.py`
- `core/model.py`
- `core/model_tree.py`
- `core/solver/solid_elements/IMPLEMENTATION_REPORT.md`
- `core/solver/solid_elements/NONLINEAR_SOLIDS.md`
- `core/solver/solid_elements/VERIFICATION.md`
- `core/solver/solid_elements/embedded_reinforcement.py`
- `core/solver/solid_elements/gui_adapter.py`
- `core/solver/solid_elements/model_persistence.py`
- `core/solver/solid_elements/nonlinear_element.py`
- `core/solver/solid_elements/nonlinear_solver.py`
- `core/solver/solid_elements/solid_data_manager.py`
- `core/solver/solid_elements/solid_main_engine.py`
- `core/solver/solid_elements/solid_mesher.py`
- `core/solver/solid_elements/solid_result_io.py`
- `core/solver/solid_elements/solid_results_viewer.py`
- `core/solver/solid_elements/tet10.py`
- `tests/test_solid_canvas.py`
- `tests/test_solid_example.py`
- `tests/test_solid_gui.py`
- `tests/test_solid_gui_routing.py`
- `tests/test_solid_model_persistence.py`
- `tests/test_solid_results.py`
- `validation/solid_nonlinear/rc_tension_patch.mf`
- `core/solver/solid_elements/FRAME_LOAD_TRANSFER.md`
- `core/solver/solid_elements/PHASE_FIELD.md`
- `core/solver/solid_elements/frame_case.py`
- `core/solver/solid_elements/frame_reinforcement.py`
- `core/solver/solid_elements/phase_field_material.py`
- `core/solver/solid_elements/phase_field_solver.py`
- `core/solver/solid_elements/phase_field_visualization.py`
- `core/solver/solid_elements/solid_load_transfer.py`
- `core/solver/solid_elements/total_lagrangian.py`
- `tests/fixtures/solid_existing_beam.mf`
- `tests/test_solid_acceptance_case.py`
- `tests/test_solid_acceptance_report.py`
- `tests/test_solid_dialog.py`
- `tests/test_solid_displacement_control.py`
- `tests/test_solid_fixture.py`
- `tests/test_solid_frame_case.py`
- `tests/test_solid_frame_engine.py`
- `tests/test_solid_frame_loads.py`
- `tests/test_solid_frame_reinforcement.py`
- `tests/test_solid_keast_quadrature.py`
- `tests/test_solid_phase_field.py`
- `tests/test_solid_phase_field_material.py`
- `tests/test_solid_support_mapping.py`
- `tests/test_solid_total_lagrangian.py`
- `validation/solid_nonlinear/EDITABLE_BEAM_REFERENCE.md`
- `validation/solid_nonlinear/EDITABLE_BEAM_RESULTS.json`
- `validation/solid_nonlinear/editable_beam_reference.py`
