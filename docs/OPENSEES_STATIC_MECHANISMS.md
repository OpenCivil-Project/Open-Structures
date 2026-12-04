# OpenSees nonlinear static: connections, integration and balance

All stored lengths are metres, strengths are Pa, forces are N, and moments are N m. Display units apply to the editors and history CSV. These settings belong to the OpenSees case, including the domain constructed for its preload chain. The native OpenCivil solver has no corresponding changes.

## Assign a connection or a physical cantilever

Under **Define → Load Cases → Nonlinear Parameters → OpenSees Element Settings**, choose **Case default** for the integration rule inherited by the case's fiber members. The case dialog shows a count of member overrides. Changing the case default preserves explicit member assignments. In a mixed frame model, leave the ordinary rule as the case default. Open **Edit member assignments…** to give a particular cantilever its own rule, or to assign a connection to a particular frame and end. The load-case form shows no per-frame error list; inspect a member on the canvas or read its analysis diagnostic.

**Anchored bar slip at this end (Bond_SP01)** is the only bar-slip switch. Choose the frame and its I or J connection, check the box, and enter the evidence and adjoining strength or measured yield slip. Uncheck it to omit the interface and retain the recorded properties. No assignments means no slip. Changing the selected frame or end retains valid edits in the dialog; **OK** accepts them and **Cancel** discards them. The material factors in that dialog are shared across the case's assigned ends. The separate **Series Shear Spring** in the case models lateral shear deformation and has its own independent switch. For example:

```json
{
  "integration": "Lobatto",
  "hinge_interior_points": 2,
  "member_options": {
    "12": {
      "integration": "CantileverRadau",
      "hinge_end": "J",
      "hinge_length": 0.07,
      "length_source": "Verified effective length; project detail H3",
      "ends": {
        "J": {
          "anchorage": "measured",
          "fc_adj_Pa": 32000000,
          "fc_source": "measured",
          "source": "Footing cylinders FC-12 and development detail D12"
        }
      }
    }
  }
}
```

These are illustrative numbers. Set a positive explicit effective hinge length or use zero for the empirical estimate. The latter requires bar diameter and positive fy/fu, and uses `min(0.2*(fu/fy - 1),0.08)*shear_span`, plus `0.022*fy_MPa*db_m` when the root has no separate slip spring. The default shear span of a single cantilever is its clear length, including contiguous collinear subdivisions. A verified `shear_span_m` overrides it. The close-tie zone does not measure Lp. The cantilever rule requires a fixed root, unreleased member and free tip. The root can be I or J, with any global orientation. It is the user's responsibility to identify the physical support condition.

**Cantilever hinge end** and **Cantilever interior stations** are enabled only for the single-end rule. In the member editor, **Use case setting** inherits the case rule; an individual member can also specify its own number of interior Gauss stations. I is the frame's first node and J its second. **Supported** follows the modeled restraint as the frame is reversed. The editor identifies the support by node number and disables an incompatible end for an individual frame. A case with several frames can use **Supported** even when some supports are at I and others are at J.

For slip, choose fully anchored bars and document whether that condition and adjoining concrete are measured or assumed. Positive measured `sy_m` and `su_m` can override the calculated yield and ultimate slip. Without a measured yield slip, supply adjoining strength; a blank is missing. The material uses the published equation (in/psi, alpha 0.4), then takes ksi/in arguments. An explicit assumption is retained in the result and the portable model. Legacy slip-on cases require an assignment. Legacy slip-off cases require none.

The zero-length concrete interface retains the section layout and concrete/shear/torsion options. Its zero-stress steel areas preserve the section centroid. Each active steel bar acts through an axial truss with a numerical gauge of exactly one inch and two rigid kinematic arms. A bar sees its physical opening in inches, transfers `A_m2 * sigma_ksi * Pa_per_ksi` newtons, and transfers this force through the bar's section ordinate. The gauge is along the force, so it adds no lever arm. Member lengths and stored or displayed displacements are unaffected. The tangent includes both conversions. This represents strain penetration of fully anchored uniform column bars. Lap splices, pullout, hook opening and weld failure require different laws. A planar retained joint may have inactive directions restrained. Among the active directions it must be wholly free or wholly fixed. A mixture of active physical restraints and free directions, imposed movement at the bond master, releases, offsets and diaphragm-slave joints remain unsupported.

[Bond_SP01 documentation](https://opensees.berkeley.edu/wiki/index.php/Bond_SP01_-_-_Strain_Penetration_Model_for_Fully_Anchored_Steel_Reinforcing_Bars) | [published Sy equation](https://opensees.berkeley.edu/wiki/images/7/70/BondSP_Sy1.png) | [native law, v3.8.0](https://github.com/OpenSees/OpenSees/blob/v3.8.0/SRC/material/uniaxial/Bond_SP01.cpp)

## What the engine checks

**HingeRadau** sends OpenSees its stock two-end command. Its six weights in physical length units are `LpI, 3LpI, remainder/2, remainder/2, 3LpJ, LpJ`, where `remainder = L − 4(LpI + LpJ)`. The general app accepts an overlapping pair of end regions only when the stock six stations remain on the member and the two interior weights have the expected negative sign and magnitude. It displays a warning and records the stations, weights and signed flag. The negative pair subtracts the corresponding contributions to element flexibility. The old per-member `allow_signed_hinge_radau` boolean is still readable; no permission switch is required. Zero interior span, a station outside the member, or a mismatch in the native readback stops analysis. Both PEER pipelines require positive weights.

**Lobatto** uses its own selectable station count and ignores Lp. For **HingeRadau** the count reads six and is locked. For **CantileverRadau** the count reads two Radau stations plus the chosen interior count on the supported segment. The Lp guidance explains the four-length footprint next to the field. The canvas shows the selected member's actual planned dimensions; the solver reads the emitted positions and weights back from OpenSees.

The desktop and standalone OpenSees runner build the target case's elements once, then apply its predecessor loads in the same domain before the target. Member splitting and load support checks consider only load patterns in the selected case and its prerequisite chain. The viewer and standalone export use the same scope. Running AXIAL on its own uses AXIAL's element settings. A batch reports that standalone result independently of the preload used by Cyclic. A genuine preload failure stops the dependent target.

In the undeformed **OpenSees Fiber Mesh / Integration Points** display, select a frame to see its section at each station. Purple marks the two Radau stations at each active end. The first station is at the end, with weight Lp; the second lies 8 Lp / 3 inward, with weight 3 Lp. The orange dashed bracket spans the full interval they integrate: **4 Lp**. It does not measure the yielded length. Interior Gauss stations (teal) occupy only the remaining span, so they can legitimately cluster near the free tip of a cantilever. Changing the interior count does not create another hinge. Lobatto stations are also teal, and cover the whole segment.

If an integration rule is rejected, the preview draws **no hinge or stations** for that member. It shows a single section at midspan labeled **Section mesh only** for inspection. The canvas legend gives the full reason, the effective end lengths and the required versus available span for an overlap. Analysis rejects the member until its rule is valid.

Every forceBeamColumn must report the requested number of finite stations within its actual segment. Their order and weights must match the requested rule, and the weights must sum to the segment length. Readback tolerance is `max(1e-14 m, 2e-9 * segment length)`. Lobatto and the single-end rule require increasing positions and positive weights. The documented signed HingeRadau pair is checked against the stock station order. Lobatto includes both endpoints. Single-end Radau includes only the supported endpoint, with weights Lp and 3Lp over the first 4Lp, then positive Gauss weights. Each interior segment has distributed Lobatto. A cantilever hinge region that cannot fit in its support segment is rejected. The UI preview is a plan; result receipts are actual engine readbacks.

After every accepted nonlinear static increment, including cutbacks and preload, the runner obtains independent signed support reactions and external load resultants. Load factors come from each current or frozen pattern. Nodal loads, member point and uniform loads, physical SPs, ground springs and the converter's multipoint constraints are included. Zero axial load uses the same test. Per component, `abs(applied + reaction) <= 1 N + 1e-4 * abs(applied)`; for moments the absolute term is 1 N m. With linear geometry all six global components are checked about the global origin. In P-Delta / corotational models the receipt states that only global forces are checked; applied nodal couples and rotational control without a qualified moment check are unsupported. Dynamic equilibrium is outside this static test.

**Retry with fixed equilibrium recovery ladder** rebuilds the original model and replays the case and its preload. The primary algorithm and convergence test by rung are Newton/NormDispIncr; Newton/NormUnbalance; ModifiedNewton/NormUnbalance; KrylovNewton/NormUnbalance; and Newton/NormUnbalance with at most 0.06 mm per translational increment. All force-test rungs use 1 N. The last rung applies to translational displacement control. Each listed algorithm is the primary method for its rung. Existing bounded step cutbacks and algorithm retries at the same convergence tolerance are recorded in the numerical recovery history. Stop at the first complete, balanced history. Receipts record the rung, attempts and residuals; tolerance relaxation is disabled.

With the ladder selected, **Time limit per recovery rung** sets seconds for each replay, including its preload (default 90). If a rung reaches that limit, its native process is terminated, the case records a timeout and no later rung runs. A normal numerical failure before the limit can advance to the next rung. Cases without the ladder use their existing solver behavior.

A bad committed state has its own raw failure record; it is never appended to the physical force history. The result status and portable runner exit code distinguish incomplete or invalid models from successful runs. The diagnostics **Model and balance checks** tab shows integration, interfaces, failures and engine warnings. The full native log is adjacent to the results. Staged analysis retains its existing limitations on bar springs, member overrides, cantilever integration and displacement control.

The source-qualified checks and generation procedures are in [PEER V3](../validation/peerV3/README.md).
