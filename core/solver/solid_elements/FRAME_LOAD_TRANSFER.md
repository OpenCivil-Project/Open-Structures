# Existing frame loads on generated Tet10 solids

This code uses ordinary editable frame `.mf` objects, sections and existing
load records. `SolidMesher` converts their geometry and attaches
`SolidFrameLoadTransfer` to the data manager. Input load records are retained;
mesh preview, repeat assembly and switching case factors do not progressively
replace frame joint IDs with mesh IDs. Protected frame solvers are unchanged.

## Load convention and integration

A member force or moment is introduced as a section resultant. A point load
acts at its exact longitudinal station, even if there is no mesh node there.
This is a distributed introduction across the cross-section; it does not model
a bearing pad, contact or the local stress singularity of a physical point load.

Each straight tetrahedron is intersected with the section plane. The resulting
polygons are clipped against the actual polygon section, triangulated and
integrated with a positive degree-four triangle rule. Tet10 shape functions,
including their negative corner weights, are used throughout.

Let the integrated section area be A, centroid c, r = x-c and
J = integral[(r.r)I-r tensor r] dA. A resultant force F and moment M about source
point p are represented by

    omega = inverse(J) [M + (p-c) cross F]
    traction(x) = F/A + omega cross r
    f_i = integral N_i(x) traction(x) dA

Partition of unity and quadratic coordinate reproduction ensure sum(f_i)=F
and sum(x_i cross f_i)=M+p cross F. The latter includes the eccentricity of a
force applied at the original joint or member axis relative to a cardinally
shifted solid cross-section. Singular section inertia fails explicitly.

For member loads the geometry matches the existing mesher: global off_i/off_j
are added to the two frame endpoints, beta rotates the adjusted member axes,
and the existing cardinal table shifts the section in local y/z. The load axis
is the adjusted frame insertion line. A nodal joint load is referred to the
original joint coordinates; the existing member-alignment choice selects a
connected end section. A force and moment about that original joint are both
preserved. Existing frame end_off_i/end_off_j rigid-zone lengths do not shorten
this continuum, since the mesher extrudes the entire adjusted span.

## Existing input records

- `nodal`: fx/fy/fz and mx/my/mz, referred to the original frame joint.
- `member_dist` (legacy alias `member`): wx/wy/wz for the uniform path, or
  distances/magnitudes/is_relative/load_direction/load_type for piecewise
  linear forces or moments. A nonzero profile takes precedence over the legacy
  vector reference values; these are not added a second time. Repeated
  distances allow jumps. The load is zero outside the specified profile span.
- `member_point`: force/dist/is_rel/dir/l_type, supporting force and moment.
- Existing Global/Local coordinates and X/Y/Z or 1/2/3 directions are retained.
  Distributed Gravity magnitudes are already signed by the GUI. A positive
  point Gravity force means negative global Z, matching the existing API.
- Global projected loads use the XY projection of the adjusted member length.
  Projection has no effect on local-coordinate records, as for the uniform
  frame load convention.
- Pattern and case factors multiply the assembled load once. Existing solid
  self-weight uses integrated Tet10 body forces and the weight-density rho
  convention (force/volume); it is not multiplied by gravity again.

Longitudinal integration uses three-point Gauss rules split at profile knots
and projected tetrahedron corner stations. Force and moment resultants are
preserved independently of the cut topology; higher-order nodal virtual-work
accuracy on fused/clipped joint geometry remains a quadrature convergence
question. The tests include exact quadratic virtual work on single members.

## Verified scope and limitations

Actual Gmsh tests use ordinary frame files and independently check forces,
global-origin moments, quadratic virtual work, case factors and repeated builds.
They cover uniform three-component forces, partial absolute varying profiles
with a jump, relative varying moments, an interior point force/moment, eccentric
rotated nodal loads, inclined local/global projected loads and self-weight.

Straight-sided polygon sections are supported, including rectangular,
trapezoidal, I, tube and arbitrary simple outlines. Curved Tet10 cut integration
and circular/pipe load introduction are explicitly unsupported. Invalid load
directions/references, out-of-span distances, unordered profiles and unsupported
active load types fail instead of snapping to a nearby node or dropping a load.
Original loads on members outside a requested submodel are excluded. Nodal
loads on unconnected original joints fail. Ground displacements need separate
prescribed-boundary mapping and are not force loads. Separate cable, shell and
tendon analysis is outside this mapper's scope.

`dm.load_transfer_report` records per-original-load force and moment about the
global origin for inspection. These checks establish load transfer, not physical
crack propagation, reinforced concrete accuracy or nonlinear convergence.
