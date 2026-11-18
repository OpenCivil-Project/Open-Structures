# Dynamic model adapter

Python scripts and both terminals use `ModelAdapter` from `core.api.adapter`,
reexported by `opencivil`. Existing API functions and short commands remain
available. The GUI terminal binds to its current model and existing `QUndoStack`;
it never uses the script API's active model.

```python
import opencivil as oc

oc.open_model("frame.mf")
oc.inspect()                         # families, constructors, core signatures
oc.get("materials.C30.nonlinear")    # detached input data
oc.set("sections.COL.b", 0.4)
oc.update("sections.COL", b=0.4, h=0.6)
oc.create("nodes", x=4.0, y=0.0, z=3.0)
oc.create("load_cases", name="SERVICE", loads=[["DEAD", 1.0]])
oc.call("divide_frame_by_number", element_id=1, num_frames=4)
oc.clone("sections.COL", "COL2", source_file="definitions.mf", updates={"b": 0.5})
```

For independently owned sessions use `ModelAdapter(model)`. It has in-memory
`undo()`/`redo()`; the GUI terminal uses desktop Undo/Redo instead. Do not mix
raw/legacy Python mutations into an adapter Undo chain: those functions retain
their existing behavior and do not record adapter history.

The same commands work in either terminal:

```text
inspect sections.COL
get materials.C30.nonlinear.os_confinement_model
set sections.COL.b 0.4
update sections.COL {"b":0.4,"h":0.6}
create nodes x=4 y=0 z=3
create load_cases name=SERVICE loads=[["DEAD",1.0]]
call divide_frame_by_number element_id=1 num_frames=4
clone sections.COL name=COL2 source_file="definitions.mf" updates={"b":0.5}
undo
```

Values use existing core SI conventions: N, m, Pa; material `density` is unit
weight in N/m³. Display-unit settings are untouched. JSON values support
booleans, null, lists and nested objects; no `eval` is used. Names containing
dots/spaces are addressed with JSON bracket keys, e.g.
`materials["C30. trial"].E`. Read results are detached. Input types, derived
fields and private fields are distinguished by `inspect`.

## Verified coverage

| Family | Validated capabilities |
| --- | --- |
| Materials | Core dataclass creation; scalar inputs and supported nested damping/nonlinear/user confinement fields; derived-twin refresh and canonical rebinding |
| Frame sections | Rectangular, circular, pipe, tube, trapezoidal, I and general creation/updates; core recalculation; standard reinforcement and modifier inputs |
| Octagonal sections | Read/clone and creation from supplied saved FEM properties; geometry/material edits require the existing section workflow |
| Nodes/frames | Creation through existing ID allocators, scalar/vector inputs, references, supports/releases, span validation |
| Load patterns | Basic creation and input edits, preserving core case creation defaults |
| Cases | Static load pairs; Modal mass source, mode count and fiber-hinge flag; Staged Analysis initial active set, ordered stages, validation and solve; advanced cases read/clone with dependency checks |
| Combinations/mass sources | Creation and declared inputs; reference, factor and cycle checks |

Reviewed calls reuse `divide_frame_by_number`, `divide_frame_at_params`,
`divide_frame_at_coordinate_plane`, `divide_frame_at_grid_planes`,
`assign_joint_load`, `assign_ground_displacement`, `assign_member_load`, and
`assign_member_point_load`. `inspect(operation)` returns the actual core
signature and documentation. Other methods are unavailable through generic
reflection. Frame division rejects hinge/tendon dependencies because the
chosen core division methods do not safely retarget those references.

Cloning saved sections imports missing material/rebar dependencies; case,
combination and mass-source clones import supported named dependencies. Name
conflicts require identical definitions. Frame-sourced confinement requires its
source section already present. Saved advanced cases require the same engine;
Default mass semantics must match. Function/control-node dependencies must
already exist. Existing `.mf` persistence is authoritative: runtime-only fields
absent from save/load are not invented by the adapter.

## Protected boundaries and remaining work

Mutations validate a candidate, then replay its graph while preserving existing
model objects and containers. Failed edits preserve live inputs, results and
history. Success and Undo/Redo invalidate result selections and caches, never
delete result files. GUI preflight guards locks/active jobs and refreshes both
viewports through existing Undo refresh. Manual dialogs/layouts/workflows are
unchanged. Unknown runtime objects that cannot be safely snapshotted cause an
edit to fail before commit. Candidate snapshots copy the input graph: very large
model transaction cost has not been benchmarked.

Generic writes reject renamed IDs/definitions, material-type transitions,
private/runtime/derived fields, arbitrary dictionaries, custom curves, explicit
hoop topology and cached/frame-sourced confinement changes requiring dedicated
workflows. Legacy `mod_mat type` still accepts identical types and transitions
on unused linear materials; dependent/nonlinear transitions are guarded.
Assigned-load updates use the reviewed operation calls. Generic
deletion, area/link/tendon/cable modeling and arbitrary solver options are not
implemented. Solids and LLM functionality are excluded.

Standalone `solve <case>` now dispatches through `solve_model(model, case)`:
existing static, staged, modal, RSA and OpenSees buckling routes are reused. Nonlinear,
LTHA and native buckling still require desktop orchestration. Existing RSA API
limitations remain. Staged cases have their own complete-sequence orchestration;
see [Staged Analysis](../../docs/STAGED_ANALYSIS.md) for action semantics and backend
guards. Same-project staged cloning preserves stable target identities;
cross-project case-only cloning is guarded.

Source-package imports and CLI/desktop integration are tested. Installed-wheel
and frozen-executable behavior is unverified; no dependencies were installed and
no distributions were rebuilt. The shared adapter modules are under the existing
`find_packages()` package layout, so both distribution paths use the same code.
