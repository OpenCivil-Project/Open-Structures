# PEER V13 calibration

Run these commands from `E:\MetuFire\OpenCivil`:

~~~powershell
.\tools\peer_v13.ps1 prepare
.\tools\peer_v13.ps1 verify
.\tools\peer_v13.ps1 smoke
.\tools\peer_v13.ps1 run
.\tools\watch_peer_v13.ps1
~~~

`status` returns the current controller, workers, rung progress, and tallies as JSON. `report` prints the summary location and refreshes it when the controller is idle. Use `.\tools\stop_peer_v13.ps1` to stop scheduling and let active attempts save. After the controller has drained, use `.\tools\peer_v13.ps1 run` to resume. The monitor refreshes every 15 seconds and can be closed independently.

## Inputs and priority

The plan seals all 44 carried model and result hashes and the 117 open specimens. It checks the measured inputs against the V4 baseline and applicable V6 and V8 archives. The complete source displacement and force rows are checked against the native target list and the audited FH conversion. Changes in section geometry, load path, cover, reinforcement, and transverse material are rejected.

Wave order is computed from the best eligible prior score using `max(F,E)`, then `F+E`. A specimen belongs to Wave 1 when its larger prior error is below 28% or either error is below 15%. Scored specimens outside that rule enter Wave 2; unresolved Kanda #51–#53 are flagged at its end. Wave 3 contains the 51 specimens without a qualifying prior score. A prior diagnostic that changes measured inputs or uses a series shear spring is ineligible as an anchor; its receipt remains indexed.

## Search and acceptance

Stage 0 evaluates the best eligible prior model and physical modulus anchors, reusing verified results when the same commands ran under the current solver. Stage 1 sweeps one dimension at a time around the best completing anchor. Stage 2 ranks the single change results, combines different dimensions, and refines around any new best. The 60 attempt cap includes timeout replays. A pass ends the specimen immediately.

V13 compares the complete chronological path using V4’s FH force RMSE and corresponding closed loop areas. Both unrounded errors must be strictly below 15%. Every accepted increment in the axial preload and displacement history must pass the independent equilibrium check, with zero relaxed steps and positive native integration weights. The bond branch uses assumed monolithic adjoining concrete strength and excludes the penetration length from a Radau hinge when the same end has a separate slip interface. These passes carry an explicit `assumed_bond` tag.

Each request records the native command fingerprint, the 90 or 120 second rung limit, and its justification. The fingerprint includes emitted materials, mesh, nodes, constraints, connections and integration commands, along with the fixed preload and numerical ladder. The 120 second limit applies to histories of at least 2,500 targets or to one replay of a 90 second timeout on rung 0 or 1 with at least 60% of the targets reported. Every 120 second run holds both worker slots to run in isolation.

## Files

- [Live summary](SUMMARY.md), [specimen ledger](results/specimens.csv), and [new passes](results/new_passes.csv)
- [Carried passes](carried_passes.csv), [prior attempts](prior_attempts.csv), and [wave order](open_specimens.csv)
- Per-specimen search journal, attempt ledger, and outcome in `results/specimens/<ID>/`. Each attempted model has a frozen request, native preflight, progress log, and outcome.
- Native results and history CSVs are stored as gzip files containing the original solver bytes. The hashes in V13 attempt receipts refer to those compressed artifacts; carried receipts retain the original file paths and hashes.
- Temporary native results, caches, and smoke evidence are under `E:\MetuFire\scratch\peer-v13` or the qualified shared scratch directories.
