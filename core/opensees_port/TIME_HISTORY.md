# OpenSees Time History

Select **OpenSees** in Analysis Options and add a **Time History** load case.
Choose **Linear** for an initially unstressed elastic model. Choose **Nonlinear**
to use the same materials, fiber sections, springs, and numerical settings as
OpenSees Nonlinear Static. A nonlinear case can start unstressed or continue
from a Nonlinear Static case: the solver rebuilds and verifies that preload
chain, freezes its loads at time zero, and shakes the same committed model.

## Set up the motion

- Select a mass source. The solver uses the same lumped nodal masses as the
  native modal assembler, including any specified pattern mass.
- Add one acceleration function per excited global direction (U1, U2, U3).
  The factor converts function ordinates to acceleration. For a record in g,
  enter **9.80665** when the displayed acceleration unit is m/s²; for ordinates
  already in m/s², enter **1** in those units.
- **Auto** time step uses the smallest active record interval. **Auto**
  shaking duration uses the longest record. A shorter duration truncates the
  records at that instant; a longer duration or free vibration tail continues
  with zero ground acceleration. Each record is interpolated in time.
- Newmark defaults to γ = 0.5, β = 0.25. For HHT, OpenSees uses the convention
  2/3 ≤ α ≤ 1; α = 1 gives the Newmark average acceleration method without
  numerical dissipation. The selected physical damping still applies.
- Rayleigh damping can use two periods and a damping ratio, or explicit mass
  and stiffness coefficients. The default uses initial stiffness for Linear
  and committed stiffness for Nonlinear. Bond and shear springs receive no
  stiffness-proportional damping. Linear cases also support modal damping.

## Read the results

Keep the result JSON and its adjacent `_OSTH_history.npz` together. The archive's
`time` array is authoritative: accepted cutbacks and a fractional last step can
make the spacing irregular. The time series stride controls playback and plot
density. **Results Saved** separately controls the full snapshots available in
Display Forces, Spy, and the hinge viewer. Envelopes use every accepted step.

Joint displacement, velocity and acceleration histories are relative to the
moving ground. Absolute plots add the corresponding ground motion; ground
velocity and displacement start at zero. Plot Function reports the resisting
support reaction and the damping contribution separately. The resisting trace
uses OpenSees support reactions, which include the earthquake load on any
mass assigned directly to a restrained DOF. Use the member force histories
for forces transmitted by the members alone.

The energy traces are in joules: seismic input, kinetic
energy, damping work, and internal work (including hysteresis) relative to the
initial state. The residual is input minus the other three terms. HHT numerical
dissipation and nonlinear integration error can appear in this residual.

An **INCOMPLETE** result includes the last committed instant. Check
`info.analysis_outcome` for a drift-limit stop, cancellation, or exhausted
convergence retries; `info.stopped_time_s` gives the end of usable history.
The dynamic equilibrium diagnostic is separate from convergence. For yielding
members with committed stiffness damping, OpenSees reports reactions after it
updates the committed stiffness. For Newmark, the element damping force queried
at the end of a step differs from the one used in that step by
`βKComm (K[n+1] − K[n]) v[n+1]`. Initial stiffness damping has no such lag.
A converged run that reaches its end time remains **SUCCESS** and all its
results remain available, even when the reaction check reports
`exceeds_tolerance`. The measured residual and warning remain visible in
**Analyze → Show OpenSees Diagnostics → Model and balance checks**.
