# PEER V4 handoff

**V4 finished on December 2, 2026.** Of 159 eligible specimens, **31 passed, 77 scored but missed, and 51 produced no score**. Another 139 were unsupported. The 31 passes averaged **10.77% force error and 7.78% energy error**. See the [final scores](../validation/V4/v4_20261129/results/specimens.csv), [specimen decisions](../validation/V4/v4_20261129/decisions.html), or [campaign folder](../validation/V4/v4_20261129/). Selected models are labeled **CALIBRATED**.

## Check progress

From the OpenCivil repository root, open a separate live progress window:

```powershell
.\tools\watch_peer_v4.ps1
```

The window refreshes automatically. Opening or closing it leaves the campaign running. For a single status update in the current terminal:

```powershell
.\tools\peer_v3.ps1 v4 status
```

At preparation, 159 of the 298 Flexure records were pending and 139 were unsupported. Another 118 source records were outside the cohort. Use the status command for current counts.

## Stop and resume later

Closing the progress window only closes the display. To stop scheduling new attempts, run the stop helper from PowerShell. It checks the live V4 controller's identity and stops that process; the `launcher_pid` printed by `run` is not the controller PID.

```powershell
Set-Location 'E:\MetuFire\OpenCivil'
.\tools\stop_peer_v4.ps1
```

Run `.\tools\peer_v3.ps1 v4 status` again: `controller_alive: false` means new attempts have stopped, even if the saved status still says `running`. A worker already solving can finish and save its result. If the worker also stops before saving an outcome, that attempt can be recorded as incomplete.

To **resume the same campaign**, run `run` once from the repository root, then check status. V4 starts in the background, reuses completed results and waits for a surviving worker. No preparation step is needed.

```powershell
.\tools\peer_v3.ps1 v4 run
.\tools\peer_v3.ps1 v4 status
```

## What “blind” and “rung” mean

- **Blind** was an earlier campaign that used a fixed model recipe. Its generation and results were removed from the working campaign. V4 starts from its own baselines and can adjust eligible settings against the measured curve.
- An **attempt** tries one set of model settings. A **rung** is one solver method within that attempt. A numerical failure can advance to the next rung. If a rung reaches 90 seconds, the attempt ends without a score. V4 allows up to five rungs per attempt and 60 attempts per specimen.

## V5 results

The [focused V5 run](PEER_V5_REPORT.md) is complete: **31 passes carried over from V4 and five new passes, for 36 combined**. V5 ran only the seven V2 passes with scored misses in V4. IDs **12, 14, 93, 348 and 349** recovered. IDs **70 and 88** still miss, and IDs **5 and 6** remain blocked before solving. The report has all trial scores and PowerShell commands for status and resume.

## V6 backlog after the focused V5 run

Keep V4's source based baselines and both 15% error limits. Bring the saved V4 attempts, V5 findings and V1 and V2 archives into this review.

1. **Ang #3 and #4 (IDs 5, 6): model the uneven bar spacing.** Both source records say **120–75–120 mm**. V2 used evenly spaced bars; V4 skipped both before analysis. Check the original section drawing to identify the affected faces and confirm how the gaps are measured. Use explicit bar positions in the PEER builder, adding support if needed. Verify the actual OpenSees steel coordinates before scoring either specimen. See the V4 decisions for [Ang #3](../validation/V4/v4_20261129/specimens/005_ang_et_al_1981_no_3_rectangular/unsupported.json) and [Ang #4](../validation/V4/v4_20261129/specimens/006_ang_et_al_1981_no_4_rectangular/unsupported.json).
2. **Sakai B5 (ID 70): investigate the remaining force error.** The [V2 winner](../validation/peerV2/_archive_v2/campaign/070_sakai_et_al_1990_b5_rectangular/selected_model_metrics.json) used `Concrete01`, `ModifiedKentPark` and `ReinforcingSteel`. V4 tried the concrete and confinement changes separately. Together on the corrected model with three Lobatto points, they scored [18.07% force / 12.88% energy](../validation/V5/v5_recovery/results/070/attempts.csv). Trace why V4 omitted the pair and inspect the force residuals and the early reversal in V5's `Concrete02` trial.
3. **Atalay and Penzien 1S1 (ID 88): investigate the remaining energy error.** Its [best V5 trial](../validation/V5/v5_recovery/results/088/attempts/003/metrics.json) scored 8.52% force / 16.23% energy. Use the saved loop areas to identify which cycles keep it above 15%.
4. **Watson and Park #6 (ID 14): explain the energy change.** V5 recovered this specimen at 11.96% force / 9.06% energy. Compare the measured and modeled area of each closed loop using the [V2 metrics](../validation/peerV2/_archive_v2/campaign/014_watson_and_park_1989_no_6_rectangular/selected_model_metrics.json), [V4 selection](../validation/V4/v4_20261129/results/014/attempts/050/metrics.json) and [V5 recovery](../validation/V5/v5_recovery/results/014/attempts/001/metrics.json). Isolate the material and hinge changes before attributing a cause. The old V2 hinge had negative interior weights.
5. **Review the full V4 miss and no-score sets.** V4 logged 77 scored misses (72 still unresolved after V5) and 51 specimens without a score. Match the [V2 summary](../validation/peerV2/_archive_v2/campaign/campaign_summary.csv) by specimen ID. Check whether a prior material combination was tried, filtered out by the rankings, left out at the attempt cap, rejected before solving, or run without a passing score. Compare emitted OpenSees commands for duplicates and inactive settings. Record geometry exclusions, timeouts, incomplete runs and scored misses separately. Use V5's results and physically justified diagnostics to evaluate how V6 should choose combinations. Report gains as calibration results.
6. **Review V1 passes too.** Use the full [V1 summary](../validation/peer/PEER_SUMMARY.txt) and [archived models and curves](../validation/peer/_archive_v1/specimens/), alongside the [81-model OpenSees meeting snapshot](../meeting_peer_2026-11-11/specimen_data.csv). The snapshot had 67 flexure cases and 14 shear or flexure–shear cases, with a mean force error of 12.95% under a 20% force-only cutoff. Match the flexure cases by specimen ID. Where saved curves allow it, recompute force and energy using V4's reference-force convention and per-cycle energy formula on the same measured history. Keep historical score comparisons separate from V4 eligibility: an older curve can score well even if its geometry, integration weights or equilibrium evidence do not meet current rules. Record V1 material and mechanism choices that V4 did not try, and use physically justified cases for V6 diagnostics.

## Where the files live

| Location | Purpose |
| --- | --- |
| [V4 campaign](../validation/V4/v4_20261129/) | Prepared models, manifest, checkpoints and decisions. After a run, look here for `results/specimens.csv` and `results/<ID>/attempts.csv`. |
| [Original PEER specimens](../validation/peer/) | Source measurements used to prepare V4. |
| [Shared pipeline](../validation/peerV3/) and [launcher](../tools/peer_v3.ps1) | V4 uses both at their existing V3 paths. |
| [Frozen V4 specification](PEER_V3_CURRENT_SPEC.md) | Model rules, scoring and exact commands. The manifest records hashes for this file and the [pipeline README](../validation/peerV3/README.md). They must stay at the same paths with the same contents for this generation. |
| [Archived V3 preparation](archive/peer-v3/preparation-prompt.md) and [audit](archive/peer-v3/independent-audit-prompt.md) | Historical tasks. The separate v7 archive and its checksums are in `E:\MetuFire\OpenCivil-Archive`. |

In the repository's `scratch/`, keep `calib_rung90_20261129T203650/` for its before/after checkpoint copies. `rebuild_20261129/` contains runtime files alongside old work scripts such as `handover_final_order.py`. Retired blind-run logs, watchers and the viewer receipt are in [the scratch archive](../scratch/archive/2026-11-29/peer-runtime/). The separate `E:\MetuFire\scratch` is the launcher's temp/cache location.

`.agent/` holds older task notes, including artifacts for the paused Hex8 work. [Documentation/](../Documentation/) contains reference manuals. Neither folder is needed to find the current campaign status.
