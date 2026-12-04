# PEER V4 calibration

**V4** is the renamed calibration campaign. Its models and selections are labeled **CALIBRATED**. The blind generation and its results were removed. V4 retains its own original baselines and imports no selected models. Of 416 source records, 298 are labeled Flexure (159 pending, 139 unsupported) and 118 are outside the cohort. Source IDs 48 and 50 have different titles and identical 934-pair histories; count them as one independent test.

**Frozen rules.** Read geometry, reinforcement, measured strengths, axial load, chronological displacement and the v7 force conversion from the original PEER files. Keep v7 material laws, confinement and strain limits. For a Double Ended rig with measured longitudinal fu and 0 < 4 Lp < L, use automatic one-end CantileverRadau at the loading block: one span, recorded H and delta, full axial load. For a Cantilever use the v7 support-end rule under the same eligibility conditions. Otherwise use Lobatto and record the reason; all other rigs use Lobatto in blind. Verify positive native weights and in-span stations for every pending baseline. For aligned uniaxial loading retain U1/U3/R2, use depth strips for eligible rectangles and a grid for circular/octagonal sections. Slip and shear springs are off. Mander uses octagonal tie geometry; for interlocking hoops it uses directional leg counts and spacing, although the hoop paths are stored. Gill uses v7’s single pitch; the NIST drawing distinguishes 75 mm and 105 mm regions.

**Numerics and scores.** Stop at the first full, independently balanced run: Newton/NormDispIncr; Newton, ModifiedNewton, KrylovNewton with NormUnbalance (1 N); then Newton/NormUnbalance with a 0.06 mm increment cap. Equilibrium is checked at every accepted increment: 1 N + 1e-4 × |applied|. Rungs name the primary algorithm. Ordinary bounded cutbacks and fixed-tolerance step retries remain recorded in the solver receipt. No relaxation. Keep every source sample in order. Accept only if both normalized force RMSE and closed-cycle energy error are ≤15%; an invalid, timed-out or incomplete run gets no score. A completed miss is a result.

**Time limit.** In the nonlinear case dialog, selecting the recovery ladder enables **Time limit per recovery rung**. V4 fixes this at 90 seconds for every rung in every attempt, including its preload. A numerical failure can advance to the next rung with a fresh clock. A timeout kills the native process, records the attempt as `timeout` without a score and skips all remaining rungs for that attempt. Up to five rungs give at most 450 seconds of solver time per attempt or 27,000 seconds across 60 attempts. Setup, scoring and reporting outside a rung add wall time.

**Calibration.** Up to 60 attempts per specimen, baseline then one variable at a time, then bounded pairs/triples of the best eligible single settings. Only unreported constitutive choices, strains and confinement can vary; integration may vary only for rigs with an untested hinge rule. The single, common attempt cap includes any optional attempts. The optional branch assumes full anchorage and 21.4 MPa adjoining strength. It tries the three slip-section concrete choices (stiff, full, scaled) and selects separately; a changed frozen hinge length or failed balance disqualifies the attempt. Default calibration stays slip-off. Among complete, balanced attempts passing both criteria choose the smallest sum of the two errors; if none passes, retain the best scored attempt as “best calibrated, not accepted.” Attempt tables include failures. If nothing can be scored there is no selected fit.

**PowerShell from E:\MetuFire\OpenCivil.** The launcher sets these variables again before starting any child. Prepare and verify do not run an analysis. Status performs read-only hash and process checks. Launch is resumable and starts a hidden controller.

```powershell
$env:TEMP='E:\MetuFire\scratch\temp'; $env:TMP=$env:TEMP; $env:TMPDIR=$env:TEMP
$env:PIP_CACHE_DIR='E:\MetuFire\scratch\pip-cache'; $env:PYTHONPYCACHEPREFIX='E:\MetuFire\scratch\pycache'
.\tools\peer_v3.ps1 v4 prepare
.\tools\peer_v3.ps1 v4 verify
.\tools\peer_v3.ps1 v4 status
# Manual launch only:
.\tools\peer_v3.ps1 v4 run
```

Generation: `validation/V4/v4_20261129/`. It contains the sealed manifest, prepared/current checkpoints, decision CSV and HTML. After launch, see `results/specimens.csv`, `results/<ID>/attempts.csv` and the selected `.mf`. The archive and its `SHA256SUMS.txt` are in `E:\MetuFire\OpenCivil-Archive`.
