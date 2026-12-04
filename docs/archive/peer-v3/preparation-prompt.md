# Archived prompt: prepare PEER V3

This is the original V3 preparation task. For current work, see the [V4 handoff](../../PEER_V4_HANDOFF.md).

Work in `E:\MetuFire\OpenCivil`. Make a fresh **OpenSees** PEER V3 campaign ready to run. The user wants to learn from V2, keep the native solver unchanged, and restart from original inputs. Leave the full sweep stopped until the user tells you to start it.

**Start here:** [V2 archive and recovery instructions](../../../validation/peerV2/_archive_v2/README.md), [failure investigation](../../peer_failure_diagnosis/README.md), [strip mesh behavior and benchmarks](../../OPENSEES_FIBER_STRIPS.md), [PEER manual](../../../Documentation/performance_database_manual_1-0.pdf). Original PEER metadata and displacement-force histories are in `validation/peer/<specimen>/`, indexed by `validation/peer/specimens_manifest.csv`. The prior stop was 29 accepted, 69 rejected, 74 unsupported and 126 pending out of 298. The investigation describes an earlier checkpoint. Historical V2 absolute paths in archived JSON are provenance; do not execute the archived controller against them.

### 1. Two measured concrete covers for rectangular columns

- In the section's **Concrete Reinforcement** editor, expose two OpenSees rectangular-column covers with clear direction labels and a shared-cover default. Define them unambiguously relative to the faces/member axes; map the PEER “perpendicular to load” and “parallel to load” face fields to the correct axes. PEER rectangular cover is measured to the **outside edge of the transverse bar**. Spiral cover is to its center. Preserve old single-cover models as equal-cover models.
- Carry both measurements through serialization, bar coordinates, core and cover boundaries, confinement dimensions and the section/mesh preview. Keep native behavior unchanged. Treat the measurements as specimen input, not fitting variables.
- Of 199 rectangular Flexure records, 25 have unequal covers: Matamoros #175–185 (11 blocked in V2) and Pujol #229–242 (14 pending at stop). Use **#175** (40 and 32.7 mm, 203 mm square) to check the axis mapping, and equal-cover **#186** (20.7/20.7 mm) as a regression. The non-square Pujol sections are useful for detecting a swapped axis; heed their source notes. These counts do not promise 25 passes.

### 2. Eligible rectangular cases use the existing uniaxial strips

- Configure the V3 model's active DOFs and the applicable load case's `fiber_mesh_mode` using the existing OpenSees feature. For the usual vertical column loaded in global X, XZ retains UX/UZ/RY and locks UY/RX/RZ. Preserve axial preload, bending-depth resolution, bars, cover regions and the chronological target history. Use strips only for demonstrably planar, aligned rectangular cases; retain the full grid for ambiguous/ineligible cases and existing circular, spiral and octagonal meshes.
- Check the generated section and record the actual mesh policy, active DOFs, fiber count and any fallback. Compare grid and strips on the same equal-cover full-history control before combining this with the two-cover change. Compare forces, loop energies, completion, and runtime. The Gill benchmark (297 to 55 fibers) is a starting reference, not proof for all PEER cases.

### 3. Repair the crashing concrete option

- In the frozen V2 environment all **241 attempted** `ConfinementEnvelope` trials in the diagnosed 96 finished searches exited without metrics. The emitter sends a tabulated `ElasticMultiLinear` law. V2 used OpenSeesPy/Windows 3.5.1.3; sampled core/cover tables had 389–516 points. The dependency has a [specific upstream fix for tables over 64 points](https://github.com/zhuminjie/OpenSeesPy/commit/673444ff718a85febb2fde3ca7f47240be34a5ed).
- Determine and pin the exact V3 executable and native package. Demonstrate the intended full table works with that runtime; emit a clear compatibility error where it cannot. Do not assume adding points fixes it or silently truncate/alter the envelope. Confirm both construction and actual use in a small analysis before calling V3 ready. Report crashes/timeouts separately from scored fits.

### 4. Add RJ (rectangular ties with J-hooks) on the OpenSees route only

- Add **RJ** alongside the existing RI/RO options in the section's reinforcement/confinement workflow. Ensure the dialog round-trips the intended representation, the preview shows the same cage the exporter uses, and the selected OpenSees confinement calculator is compatible. Start with [PEER manual](../../../Documentation/performance_database_manual_1-0.pdf) Table 2.4/Figure 2.1 and Tanaka #18: welded hoops, three shear legs, 12 mm ties at 80 mm spacing. Verify the documented paths and supported bars against an available specimen detail before generalizing. An open J-hook is not automatically a fully anchored closed hoop.
- RJ alone blocked 23 cases in V2. Keep cases with genuinely unavailable anchorage/layout detail explicit; do not invent a path, hook efficiency, strength or weld performance. RU, UJ, RIJ, interlocking-only I, splices and new rig models are outside this request.

### 5. New campaign, checked inputs, and a clear starting point

Create `validation/peerV3/` with its own runner, state, artifacts and reports, using the current implementation that actually contains the new features. Start its inventory from the original 298 source-labeled Flexure records. Do not import V2 trial scores, selected winners, current slots, or interrupted attempts. For each specimen record the source ID/paths/hashes, section shape/dimensions, bar sizes/counts/layout, concrete and steel inputs, both covers where applicable, axial load, measurement height, force convention and displacement history. Distinguish measured inputs, explicit assumptions and the actual emitted settings. Double-check a seemingly missing value against the source; if genuinely unreported, leave it unreported. Keep the two 15% acceptance criteria and the existing finite search/deadline policies unless separately agreed.

Deliver the changes, representative checks above (including native compatibility and nonrectangular mesh behavior), the exact environment and V3 launch/status commands. Keep V1 and the V2 archive intact. **Ready to run is the handoff point; do not launch the full sweep.**
