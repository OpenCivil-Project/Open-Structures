# Browsing saved solid states

The Solid Results Viewer shows a step slider and playback controls when more
than one usable saved state is available. Final-state-only, single-state, and
linear-static results keep the existing viewer layout and behavior. The
deflection-scale slider remains a separate control.
Multiple-step labels and controls wrap within the existing 200 px side panel;
vertical scrolling keeps the remaining viewer controls accessible.

Drag the step slider, choose a saved state in the existing combo box, or use
Prev and Next to move through the history. The label identifies the saved state,
case name, load factor, and iterations. It also shows lambda, path factor, load
multiplier, and controlled displacement when those diagnostics are stored.
Chained cases share one slider; the case name marks each change of case.

Play advances through the saved states. The speed selector uses 1x, 2x, and 4x,
corresponding to two, four, and eight saved states per second. Playback pauses
at the final state. Pressing Play at the final state starts again from the first
state. A manual seek moves playback to that position. Slow rendering may skip
displayed frames; every saved state remains accessible with the slider or combo.
Playback displays stored states without interpolating additional analysis states.

Left and Right step through the history and Space toggles playback when the
viewer, canvas, or step-navigation control has focus. The deflection slider,
cut controls, colour-range checkbox, and speed selector retain their native keys.
Closing the viewer stops playback.

Changing the step updates displacement, contours, reinforcement, fracture-band
data, statistics, and the selected-element query. The current component,
deflection scale, camera, section cut, and selected element stay selected.
Fields stored only in an earlier state become available when that state is
visited.
If an earlier state does not store the chosen component, its solid is shown in
grey and the statistics identify the field as not stored; the component stays
selected for later states.

## Comparing contour colours

For multiple saved states, **Lock colour range across steps** gives stress,
strain, reinforcement, and displacement components a shared minimum and maximum.
Stress and strain bounds use the stored integration-point values, matching the
existing contour-range convention. The range is computed once for the selected
component and reused while browsing. Statistics and element queries continue
to report the current state's values, even when the legend is locked.

Damage, crack indicators, phase, and degradation default to a checked lock and
retain their absolute 0–1 colour scale. That absolute scale remains in effect if
the checkbox is unchecked. Other components default to an unchecked lock, and
the viewer remembers the chosen lock setting separately for each component.

Multiple-state histories also provide `ux`, `uy`, `uz`, and
`displacement_magnitude` contours in metres. Their values come from the saved
displacements and are independent of the visual deflection scale.

The existing phase-band display keeps its iso-phase threshold and its red
extension / blue compression colours. A locked band-normal-strain range updates
when the display threshold changes. The band remains the existing diffuse
fracture visualization.

The controls use case labels rather than separate case-boundary ticks. Playback
stops at the end rather than looping automatically. The optional load-displacement
curve was left out; no new third-party dependencies were added.

## Measured responsiveness

An offscreen CPU-only benchmark used 1,002 Tet10 elements, 3,015 nodes, 14
integration points per element, and three already-loaded saved states. Across
nine individual seeks, median CPU time fell from 1.541 s after the initial
slider/playback change to 0.211 s with history and geometry caching, a 7.31x
speedup. Main mesh creation, scene insertion, and scene removal each fell from
nine operations to zero during those seeks. GPU drawing is excluded from this
measurement.

The first visit to a native deferred snapshot still formats that selected
state's point records on demand. Unselected native states remain deferred,
including when a shared stress or displacement range is requested. The existing
JSON loader continues to load ordinary saved result data as before; it does not
stream the file. Existing validation of stored phase continuity and
irreversibility is preserved.

## Verification

The final focused run passed 30 new offscreen playback, synchronization,
range, geometry-reuse, lazy-history, standalone-import, and sidebar-layout
checks, plus all 32 existing solid-results checks and 10 existing dialog
integration checks. Viewer tests use GL substitutes and require no real GL
context. The existing dialog integration tests retain their actual meshing
and analysis paths.

```powershell
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_step_playback.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_results.py -v
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p test_solid_dialog.py -v
```
