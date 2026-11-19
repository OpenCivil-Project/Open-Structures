# Staged Analysis

A Staged Analysis case contains ordered changes to a finite element model. Each
stage restores static equilibrium from the preceding accepted stressed and
deformed state. Objects can exist in the project before installation. The feature
has no durations, material ages, creep, shrinkage, curing or schedules. Independent
Solid Analysis remains separate and paused.

## Desktop workflow

In **Define > Load Cases**, create a case with type **Staged Analysis**. Use
the **Stage sequence** tab to select the initial active objects and add, copy,
reorder or delete stages. Select a stage to edit its name, method and actions
beside the sequence. **Starting loads** defines the initial pattern factors.
Select targets by object identity, family or assigned section/property. Each
stage has a Linear Static or Nonlinear Static method, its existing static solver
settings, and typed activation, removal, support, diaphragm, property and load
actions. Accepting an edit validates the entire sequence. Staged case edits,
copies and deletion participate in desktop Undo/Redo and invalidate results.

Run through the ordinary analysis dialog. Progress separates stages from the
solver's load increments and equilibrium iterations. A failed or cancelled stage
stops the sequence. **Analyze > Staged Analysis Results** reopens accepted stages,
including accepted checkpoints from a failed or cancelled run. Select a stage
from the sequence or use **Previous / Next**. The active model/property snapshot,
accumulated deformation, forces, stresses, reactions and available nonlinear
observations belong to that stage. **Model & results** embeds the interactive
canvas for total deformation, reactions and frame force diagrams. Drag to rotate,
middle-drag to pan and scroll to zoom. Auto scale makes deformation visible;
turn it off to enter a magnification. Camera buttons change or fit the view.
The live editable model stays isolated from the snapshot. **Tables** offers
**Total** or **Change over stage** and the existing CSV/Excel export convention;
snapshot JSON can also be exported.

Stages use explicit FEM objects. Analysis-time area mesh assignments are guarded:
mesh the model explicitly before defining stages, or clear the assignment. The
ordinary automatic frame splitting/solver-copy path is bypassed for staged runs
to preserve action identities. Stage endpoints must therefore connect through
the explicit project nodes and elements. Tributary/code-based slab design objects
are outside staged FEM analysis.

Mixed ordinary/staged batches requiring automatic area meshing, frame splitting
or tendon preparation are guarded. Run those case types separately so each keeps
its existing preparation and object identities. Mixed batches on an explicitly
connected FEM model without that preparation remain available.
Ordinary load combinations cannot reference a staged case: they have no stage
model/reference selection semantics. Inspect and export an accepted stage directly.

## Physical conventions

- The initial active set is explicit, including an intentionally empty set.
  Base supports, diaphragm assignments and joint springs initially apply.
- Retained elements carry displacement/rotation and their installation
  references. Native nonlinear stages also carry committed hinge material state
  and geometric state through stable node/element identities. OpenSees retains
  elements and their material histories in one live domain throughout the run.
- A newly activated element starts stress-free at its current installation
  configuration. An earlier joint displacement is not new-element strain.
  Previously disconnected project nodes retain their last accepted position,
  initially zero displacement. New native cable interior nodes interpolate
  endpoint installation displacements. Removing then reactivating an element
  means stress-free reinstallation with fresh material history; removed material
  history is not resurrected. Remove and reinstall an object in separate stages.
- New restraints normally lock the current position. Existing restraints retain
  their reference. A support action's imposed movement is an additional movement
  applied once and carried thereafter. A newly assigned joint spring has its own
  installation reference. Diaphragm changes constrain relative *increments* from
  their installation configuration; old displacement differences are retained.
- Loads persist. A pattern action sets its cumulative factor. A load action
  replaces an identified assignment or creates a new one; removal deletes that
  assignment. Original project assignments use IDs `load:0`, `load:1`, etc. in
  saved list order. Adding 50 to an existing 100 assignment means setting that
  assignment to 150, or creating an independent 50 assignment. It does not mean
  reapplying the preceding 100 every stage.
- Hosted loads and element weight participate only while their host is active.
  Independent joint loads remain after an element is removed. Every stage
  recomputes active selfweight from current density/weight and cumulative pattern
  factors; carried weight is not added again. Removal and property/support changes
  restore equilibrium even with no newly added load.
- Property actions create target-local definitions in the stage snapshot. They
  never rewrite shared base definitions. Elastic changes retain reference strain,
  evaluate the revised stiffness and restore equilibrium. Material `rho` is unit
  weight in N/m³, as in the existing solver. `E`/`nu` changes recompute `G` unless
  an explicit `G` is supplied.
- Linear stages use increments about carried equilibrium with constant elastic
  stiffness and do not enable P–Delta. Linear after nonlinear requires the explicit
  **Frozen-history linearization** declaration. Supported frozen results use the
  committed tangent, preserve history and represent a linearized response.
- Result changes subtract preceding accepted totals for identities present in the
  selected stage. They are differences, not a separate equilibrium solution.
  Newly installed objects have a zero previous force baseline. Removed objects
  remain inspectable in their earlier snapshots.

## Implemented capabilities and guards

| Capability | Native | OpenSees |
| --- | --- | --- |
| Elastic frames, activation/removal, material/section changes | Supported | Supported using existing elastic Timoshenko conversion and parameter updates |
| Frames with offsets | Supported | Existing conversion supported; diaphragm changes at offset-frame joints guarded |
| Frame releases | Exact condensation; unloaded released DOFs excluded without added springs | Guarded because ordinary conversion regularizes rotations |
| Links/joint springs | Existing finite-length/one-joint elastic link and coupled spring matrices | Diagonal coincident two-joint/one-joint elastic zero-length links; node springs with coupling within translation/rotation blocks, subject to converter cutoff guard |
| Fixed link-property flags | Guarded; use explicit restraints/constraints | Guarded; use explicit restraints/constraints |
| FEM areas/shells | Existing supported elastic area formulations, including activation references and recovery | Guarded: ordinary static converter does not emit these elements |
| Cables | Existing segmented straight-frame bridge with positive physical section properties | Guarded: ordinary static converter does not emit cables |
| Tendons | Guarded: native tendon generator is disabled; generated tendon loads cannot be safely attributed | Guarded: ordinary static converter does not emit tendons |
| Nonlinear continuation | Existing P–Delta hinge and Corotational large-displacement drivers; fiber hinges require P–Delta | Existing nonlinear frame/fiber and geometric drivers in a retained domain; geometric stages require supported fiber frame emission |
| Nonlinear non-frame elements | Elastic links/springs/areas with P–Delta/material-only frame stages; large displacement limited to frames/cable bridge | Elastic zero-length links/springs alongside supported nonlinear frames |
| Constitutive changes with nonlinear history | Elastic targets supported; retained history-bearing hinge targets reject incompatible constitutive/section changes | Elastic targets supported; retained fiber targets allow density changes, reject constitutive/section changes |
| Frozen linear after nonlinear | P–Delta/material-only, unchanged topology/properties, with support/constraint/load changes | Elastic stages without fiber history/geometric nonlinearity; fiber/P–Delta frozen stages guarded |
| Displacement-control stages | Guarded pending cumulative load-factor/reference verification | Guarded pending cumulative load-factor/reference verification |

Cable support is the existing straight-frame approximation with its actual small
bending/torsional stiffness. It is not an exact tension-only catenary formulation.
Explicit `cable_dist` assignments are guarded because that bridge does not apply
them; independent joint loads and its generated active selfweight are supported.
The ordinary cable bridge's artificial drill spring/property floors, unused
plate/membrane DOF diagonal stabilization and release regularization are disabled
for staging. The existing shell membrane drilling formulation remains part of its
element law. Mechanisms fail; no stage adds hidden
stabilizing stiffness. Modal, RSA, buckling and dynamic stages are rejected.

Nonlinear stages must retain compatible geometric formulations. Native
Corotational large displacement requires bare frames without releases or rigid
offsets, must begin in Nonlinear Static, and cannot switch to the small-rotation
formulation or frozen linear recovery. OpenSees fiber/P–Delta frames must begin in Nonlinear
Static; conversion from an already loaded elastic domain is guarded. Unsupported
bar-slip/shear auxiliary transitions and automatic OpenSees lateral loads reject
before execution. No nonlinear material-law replacement is advertised as a
history-preserving update.

Native fiber-hinged nonlinear stages require P–Delta because the existing
material-only driver does not commit hinge hysteresis/failure history. Retained
hinges keep compatible Hinge Snap, snap-scope and residual-stiffness settings.
OpenSees retained fiber frames keep their integration method, integration-point
count, fiber mesh and hinge length. Its staged load-control path uses monotonic
increments within each stage; an ordinary load-factor History Table is guarded.
Use cumulative load actions in separate stages to load, unload or reverse loads.

OpenSees retains existing member-load subdivisions. Changing point-load positions
or distributed-profile subdivisions on a retained frame is guarded because it
would replace state-bearing elements. Varying distributed loads use the existing
piecewise-constant conversion. Node-spring eigenvalues below its ordinary `1e-9`
relative conversion cutoff are rejected; no physical stiffness component is
silently dropped. Diagonal elastic links provide an alternative.

Native area/link/spring components remain elastic within a P–Delta stage; the
existing geometric stiffness acts on its supported frame components. The ordinary
OpenSees elastic Timoshenko emission has no geometric stiffness term. Geometric
OpenSees stages containing those elastic frames are therefore guarded; supported
fiber frame emission supplies the verified P–Delta/corotational response.

The native mechanism check inspects LU pivots of diagonally scaled stiffness
(relative threshold `1e-13`). It adds no stiffness; extremely ill-conditioned
near-mechanisms can be reported as singular.

The result file contains immutable model/results/reference snapshots for every
accepted stage and an overall `SUCCESS`, `FAILED` or `CANCELLED` status. Atomic
checkpoints preserve accepted results if the worker is killed. Reopening is for
inspection/export; a closed OpenSees domain's internal hidden material history is
not a restart file. Rerunning recomputes the complete sequence from its explicit
initial state. OpenSees snapshots export available fiber stress/strain observations,
not every private material variable.

Elastic shell stress tables derive membrane stresses from resultants divided by
membrane thickness, signed bending face-stress amplitudes from `6 M / t²`, and
average transverse shear from `V / t`. Values use the selected stage's properties;
the opposite bending face has the negative amplitude. Fiber stress/strain tables
use the backend's stored nonlinear section observations.

## API and CLI

The established case adapter supports `LoadCase(case_type="Staged Analysis")`
creation, atomic editing of `loads`, `staged_initial_active`, `stages`, same-project
cloning, Undo/Redo and `solve`. Stage values use the same SI dictionaries as `.mf`:

```python
from core.staged_analysis import new_stage
import opencivil as oc

stage = new_stage("Apply load")
oc.create("load_cases", name="Assembly", case_type="Staged Analysis",
          loads=[["P", 1.0]], staged_initial_active=["elements:1"], stages=[stage])
oc.solve("Assembly")
```

CLI JSON case fields share this validation and dispatch. Generic creation of
areas/links/cables/constraints through the adapter remains guarded, as before;
staged actions can reference objects already in the project. Cross-project
case-only cloning is guarded because targets refer to project identities.

Run the reproducible [synthetic example](../examples/staged_springs.py) with the
existing environment. It writes a small `.mf` project with two true elastic
springs: 100/0 after installing the second spring, then 125/25 after increasing
the load to 150. Both springs active initially would give 75/75.

## Focused verification

The feature tests use actual native and OpenSees solves, not mocked spring
commands. `tests.test_staged_native`, `tests.test_staged_opensees`,
`tests.test_staged_analysis` and offscreen `tests.test_staged_dialog` cover physical
installation/removal/support/property transitions, selfweight, shells/cables,
stable IDs, diaphragm references, nonlinear history, mixed methods, persistence,
Undo, failure, cancellation and reopening. Ordinary solver/case/API/CLI/results
and project-switching regression modules are run separately. These small models
do not establish every material law, element variant or large-model performance.
