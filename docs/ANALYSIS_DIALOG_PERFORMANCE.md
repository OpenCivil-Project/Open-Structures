# Analysis dialog performance

Verified from Python on 2026-11-15 using the existing build environment.

Small models were paying for importing unrelated analysis engines and, when
results contained fiber histories, writing and repeatedly decoding large JSON
files. The dialog also enabled Done before the desktop had finished preparing
results, so the button appeared ready while the GUI thread was still busy.
Both native and OpenSees workflows shared this desktop overhead.

The changes reduce that overhead while retaining the numerical routines,
analysis controls, result values and full histories. Native time-history force
recovery, envelopes and NPZ saving remain unchanged.

## Implemented behavior

- `app/solver_worker.py` imports an engine when dispatched and reports preparation
  before the import. Existing solver aliases, arguments and process execution
  remain available.
- Native frame preparation skips cable imports and checks when no cable data
  exists. Models containing cables retain the existing cable implementation.
- `ResultWriter` uses the existing compact JSON encoder when a bounded inspection
  finds more than 20,000 nested values. The old node/state estimate remains an
  additional trigger. This captures large fiber histories even in a two-node
  model. Small result formatting is unchanged; compact output changes whitespace.
- `app/analysis_result_cache.py` retains copied metadata only. The active result
  is read once, and capability checks and result dropdowns reuse its metadata.
  Other result files are decoded once per unchanged signature. File size/time
  changes, deletion, malformed files and model replacement invalidate entries.
- The desktop finalizes solver mesh results and prepares the result display
  before marking the dialog complete. Missing or corrupt output releases the
  interface and completes the dialog as failed. The alternate buckling completion
  path follows the same readiness order and displays its mode once.
- The dialog appears before model save/history/mesh preparation. Elapsed time uses
  a monotonic clock, including intervals when the GUI is busy. Individual batch
  completion messages explicitly say that the batch continues. Final preparation
  is labeled and timed before Done becomes available.

Autoscaling, history serialization, hidden-canvas preparation, recording density,
solver equations, constitutive laws, tolerances and quadrature were not changed.

## Measurements

These are local stage measurements, not promises for every machine or model.

| Stage | Before | After |
| --- | ---: | ---: |
| Worker import in a fresh Python process | 2.19 s median | 0.507 s |
| Native example frame preparation, warm imports, no cables | 0.42–0.44 s | 0.0136 s |
| Gill3 complete saved-result write | 5.95–7.30 s | 1.24–1.36 s |
| Gill3 JSON size | 69.4 MB | 22.0 MB |
| Sakai B7 complete saved-result write | 1.62–2.10 s | 0.30–0.61 s |
| Sakai B7 JSON size | 15.4 MB | 5.0 MB |
| Gill3 desktop completion callback, same Cyclic + Axial files | 4.327 s | 1.437 s |
| Sakai B7 desktop completion callback, same Cyclic + Axial files | 1.124 s | 0.426 s |

Writer benchmarks use the complete saved production results in private output
files. Decoded data hashes, value types, ordering and signed zeros match the
original data. Original PEER files were not rewritten and no PEER solves ran.

Real offscreen Qt completion callbacks and queued Done clicks were exercised:

| Saved-result scenario | Full JSON reads before → after | Wait after Done enabled before → after |
| --- | ---: | ---: |
| Native example batch | 23 → 11 | 0.890 → 0.034 s |
| Native example LTHA | 24 → 11 | 1.506 → 0.002 s |
| Gill3 Cyclic + Axial | 4 → 2 | 3.335 → 0.002 s |
| Sakai B7 Cyclic + Axial | 4 → 2 | 0.833 → 0.001 s |

The click figures measure responsiveness **after** actual preparation, which now
precedes completion. They do not imply that preparation disappears. In particular,
the native LTHA callback still takes time for unchanged display/history work; its
observed total was 2.272 s after versus 1.555 s in the earlier probe. Fewer reads
and a correct completion boundary are verified; a total LTHA display speedup is
not established. GPU/geometry drawing, main-window startup and solver-mesh
finalization are excluded from these callback measurements.

## Native solver regression replay

One complete production QProcess batch ran on a private byte-identical copy of
the prior native example input: 100 nodes, 204 frames, 9 cases and a combination.
All 11 result files reported SUCCESS, with no failed cases or steps. Inputs and
controls stayed unchanged. All 18,366 history steps and 525 NPZ arrays were kept;
the NPZ remains 642,796,664 bytes.

The batch took 29.047 s versus 77.910 s in the earlier audit. Cache state, machine
load and unchanged time-history work vary between runs, so this total difference
is not attributed entirely to these changes. Controlled stage measurements above
are the evidence for the optimizations.

- Five static mechanical results match exactly after excluding timing metadata.
- All eight matrix files are byte-identical.
- All 11 JSON numerical comparisons pass after documented eigenvector sign
  alignment and excluding timing/path metadata. Combination key order varies
  because the existing combination implementation uses sets; keys/values match.
- Modal and buckling eigenvalues agree within about 2.04 × 10⁻¹⁵ relative.
  Sign-aligned mode shapes agree within 2.57 × 10⁻¹⁵ and 1.43 × 10⁻¹³,
  respectively. Modal, RSA, LTHA and buckling numerical source files are unchanged.
- All 80,332,884 float64 NPZ values were compared, with matching array names,
  shapes, dtypes, member order and finite masks. Dynamic values are **not
  byte-identical**. Six arrays contain 9,147 near-zero values that fail the
  stringent pointwise comparison (`rtol=1e-8`, `atol=1e-12 × component peak`).
  The worst component difference is 0.00004077 N against a 3,620.758 N axial-force
  peak, or 1.126 × 10⁻⁸ of that peak. All arrays stay below 2 × 10⁻⁸ of their
  component peaks. The rigorous comparison retains `passed: false`; its tolerance
  was not relaxed. Fresh eigensolve sign/rounding differences and cancellation
  are consistent with these small residuals, but exact dynamic equivalence is
  not claimed.

## Verification and limits

The final focused suite passed **85 tests**, covering engine dispatch/imports,
empty and populated cable paths, output formatting and error handling, cache
invalidation, native/OpenSees capability discovery, completion ordering, failure
recovery, warnings, buckling, elapsed time, LTHA playback and deformation scales:

```powershell
.\.venv-build\Scripts\python.exe -B -m unittest tests.test_analysis_result_loading tests.test_analysis_progress_timing tests.test_analysis_result_cache tests.test_result_writer_performance tests.test_solver_worker_imports tests.test_ltha_playback tests.test_deformation_scale
```

Supporting export/history checks passed 65 tests; two OpenSees buckling worker
integration tests passed with the test directory on the import path. Syntax
checks passed for the seven production modules and five new test modules, and
the scoped diff whitespace check passed. Independent source reviews found no
remaining concrete regression.

A requested final double-check reran the 40 focused tests in the five new test
modules; all passed. Cancellation, prerequisite/batch dispatch, warning propagation,
file invalidation and failure/completion handling were independently reviewed
again without finding an introduced regression. All seven changed production
files and the four recorded numerical engine hashes still match the verified
versions. Current Gill3 and B7 result files load through the metadata cache.

The Gill3 model hash still matches the benchmark input, but its Cyclic result
was rewritten after the benchmark and is now 22.0 MB compact JSON. Its complete
decoded-data hash differs from the earlier snapshot; 3,791 accepted steps and
3,792 saved states remain present. No matching full historical result or old
timing metadata is retained to establish whether the later change is metadata
only. The earlier writer benchmarks verified complete data equivalence and
unchanged originals at their execution time; this later file cannot be asserted
numerically identical from those hashes. B7 model/result hashes still match.
The double-check performed no solver runs or writes to original result files.

Packaging/export safety checks passed 12 of 13 tests. The remaining failure,
`PackagingSafetyTests.test_recipe_only_copies_public_assets_and_excludes_operator_modules`,
assumes Python data sources are only under `core`, whereas pre-existing section
worker export includes three `app` source files. Substituting baseline startup
sources produces the identical 45-file export closure and failure. That unrelated
assertion was not changed. No release or packaged executable was rebuilt or run.

The original 15–20-second delay after *final* completion was not fully reproduced
in the audit. Native LTHA did show substantial legitimate force/envelope/history
postprocessing, which this change preserves. A full visible GPU run of the
affected model is still needed to quantify any remaining display delay.

Private benchmark scripts, baselines, timings, source hashes and rigorous replay
comparison are retained in `.agent/analysis_dialog_fix/`. Earlier audit evidence
is in `.agent/analysis_dialog_audit/`. Pre-existing edits and original example
outputs were preserved. C1-1 and completed PEER campaigns were not rerun or tuned.
