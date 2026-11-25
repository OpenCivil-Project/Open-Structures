Optional rectangular OpenSees fiber strips
=========================================

In Load Cases → Nonlinear Parameters (OpenSees) → OpenSees Element
Settings, choose **Uniaxial Strips** beside Fiber Size Ratio. **2D Grid
(Default)** preserves the original patch subdivisions, order, coordinates,
material tags, and reinforcement fibers. Existing files without the new
settings use that default. Circular, spiral, and octagonal sections retain
their existing discretization.

The per-case `.mf` OpenSees block stores `fiber_mesh_mode` (`grid` or
`uniaxial`) and `strip_bending_depth` (`local3` by default, or `local2`).
The latter selects the direction retaining the existing mesh density in 3D.
It is chosen automatically per member in planar models. **Planned Fiber
Mesh** opens a frame selector and the same cross-section mesh plot used
in OpenSees hinge results. It shows core/cover cells, reinforcement and
ties with units, centroid and zoom controls, using the current unsaved
settings. Opening it never saves the model or builds an OpenSees domain.

For XZ planar DOFs, lock UY/RX/RZ and retain UX/UZ/RY; for YZ, lock
UX/RY/RZ and retain UY/UZ/RX. One transverse subdivision is allowed only
when the member lies in the plane and a section axis aligns with its
normal. Member offsets and the effective beta rotation participate in
this check. Oblique section axes retain the full grid. The XY plane grid
preset has two active bending rotations and cannot authorize one strip.

For a vertical +Z member at beta=0, XZ bending retains local3 (`h`, OpenSees
`ny`) and reduces local2 (`b`, OpenSees `nz`). YZ bending retains local2
and reduces local3. Other member orientations are resolved from their
actual axes. The coordinate mapping is `(y_os, z_os) = (-local3, local2)`.

With spatial or ambiguous DOFs, the centered core or whole beam patch
keeps at least two transverse centroids. Cover counts are capped at
`min(existing_count, 2)` so thin covers are never increased. The original
core and four cover boundaries are retained; depth counts and bars remain
unchanged except that a centered 3D patch with a one-cell depth is raised
to two depth cells as well, preserving concrete inertia about both active
axes. Two uniform midpoint subdivisions retain 75% of the
core's transverse geometric inertia. This is a discretization safeguard;
the optimized 3D weak-axis response still requires an appropriate mesh
convergence check for the model being studied.

The solver rechecks live DOFs before selecting a cached section, including
bar-slip sections. A DOF change from planar to 3D therefore creates the
guarded section and logs the reason. Auxiliary slip/shear nodes receive
the model's inactive-DOF restraints in the opt-in mode. Retained staged
fiber history cannot change the mesh settings or opt-in DOF policy.

Verification
------------

Run the focused tests with the project's Python environment:

```powershell
.\.venv-build\Scripts\python.exe -m unittest tests.test_opensees_uniaxial tests.test_opensees_uniaxial_runner tests.test_opensees_strip_settings -v
.\.venv-build\Scripts\python.exe -B validation/benchmark_uniaxial_gill.py --repeats 5
.\.venv-build\Scripts\python.exe -m unittest tests.test_opensees_uniaxial_extended tests.test_opensees_planned_mesh_geometry tests.test_opensees_planned_mesh_dialog -v
.\.venv-build\Scripts\python.exe -B validation/verify_uniaxial_extended.py --help
```

The self-contained Gill No. 3 regression uses its source section/material
properties, 2.719 MN axial preload, Corotational transformation and repeated
cyclic reversals up to ±7 mm. The 1.2 m cantilever represents the reported
double-ended test's inflection length. This verifies mesh equivalence and
numerical stability, rather than experimental calibration or the complete
failure history. Existing PEER model, campaign and result files are not
used as output locations. The default mesh has a frozen command digest
captured before this feature, covering materials and tags as well as patches.

The saved isolated timing report is `validation/uniaxial_gill_verification.json`.
Wall-clock results depend on machine load; deterministic tests assert mesh,
convergence and hysteresis properties, while the benchmark reports median
timings separately. Current scope is the shared section builder and
nonlinear static/cyclic runner. A future transient runner can use the same
builder policy.

The extended report is `validation/uniaxial_extended_verification.json`.
It covers XZ/YZ, rotated/non-square sections, multiple frames sharing a
section, HingeRadau/Lobatto, actual bar slip, both 3D depth choices and
the public runner. Geometry tests compare the complete planned fiber
coordinates, areas and order with live rectangular, circular and octagonal
OpenSees sections.

Fewer fibers do not reduce all work proportionally. The global system,
integration points, forceBeamColumn iterations and Corotational transforms
are unchanged, and the same nonlinear steel bars remain. Material parameter
fitting also adds fixed build cost. The extended benchmark observes build,
analysis, saved-state capture and drift-event monitoring separately and
compares finer ratios as well as a saved-history profile. These timing
wrappers observe existing calls without changing solver or output settings.
