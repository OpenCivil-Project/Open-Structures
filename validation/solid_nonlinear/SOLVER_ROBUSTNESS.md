# Solid speed and convergence

Work is in progress. This report records executed gates; pending implementation
and measurements are not passing results. The original batched-assembly
speedup is documented separately in `SOLVER_PERFORMANCE.md`.

## Verification and stage status

| Stage | Status | Executed evidence |
| --- | --- | --- |
| A: measurement/control | Done | Full fixture-controlled runner: 322 tests, 1050.588 s, no skips. Observer/settings/dialog gates; unchanged dialog/oracle/Newton checks; 44 protected frame-load and 4 static/modal node-order checks passed. |
| B: linear backends/threads | Done with unavailable optional adapters | 29 focused backend checks, 13 frozen-oracle checks and 7 original Newton checks passed. All available choices completed the frozen real 0.6 m, two-step, −0.01 mm agreement workload with zero result differences and identical traces. Iterative choices used direct fallbacks. |
| C: assembly acceleration | Done | 89 focused, 12 expanded and six final gates passed. These include 64 bitwise assembly configurations, full frozen-real CPU1/2/4/all traces, JIT dispatch, profiler and finalizer cleanup. Controlled assembly measurements are below. |
| D: Newton/path robustness | Done | Separate viscosity, adaptive stepping, modified/Broyden corrections, globalization and arc-length checkpoints. Viscosity22, adaptive16, Newton42 and corrected arc10 focused checks passed, with original displacement, material, frozen-oracle and results checks. Real TL predictor inversion safely cuts back the radius. |
| E: settings/presets | Done | 48 settings/metadata, six snapshot/preferences, four estimator and ten original real dialog tests passed. One isolated test-import error was corrected and rerun. |
| F: viewer | Done | 23 added viewer tests, 30 original playback and 32 original result/JSON/AT1 tests passed, including complete partial diagnostics with sparse usable saved states. |
| G: structured Hex8 | Published; production corrective gates passed; final target pending | Mechanics, cantilever refinement, near-incompressibility, tight FD, transfer, continuation/Stop, JSON and viewer gates passed. Production publication and self-weight load-transfer/engine corrections passed. Actual fc28 MPa Robust completed -10 mm (234 accepted, 12 rejected, 1631 Newton iterations). The required -30 mm run was interrupted before completion and has no completed result row. |

The requested branch and commits cannot be created because this session grants
read-only access to `.git`. Reversible task-only source checkpoints are kept
privately instead. Existing user dialog edits, frozen references, protected
frame solvers, and both protected model files are preserved.

The current protected regressions passed: 44 frame-load checks in 11.821 s
(`.agent/final_protected_frame.log`) and four static/modal node-order checks in
2.625 s (`.agent/final_protected_node_order.log`). These are ordinary concurrent
verification timings, not benchmark comparisons. The final integrated solid run
executed 610 tests: 609 passed and the existing desktop-menu subprocess timed
out at 80 seconds (`.agent/final_integrated_solid.log`). Its passing checks are
retained; that run did not pass in full.

The post-memory preservation audit matched all 178 protected files, both protected
MF files and five scalar ASTs (`.agent/preservation_audit_post_memory.json`). The
tracked Gill comparison JSON was restored to its exact initial HEAD bytes.
The single desktop diagnosis passed in 35.109 seconds using a workspace-local
USERPROFILE. An earlier diagnostic trace was blocked in Windows registry I/O;
the final timeout had no traceback, so an identical cause is not proven. The
10 existing dialog checks passed in 17.041 seconds with the original 80-second
subprocess timeout (`.agent/desktop_dialog_resumed.log`). The regression runner
now supports exact `--test-name` selections and logs its isolated home, so
completed verification can be reused without repeating the full suite.

After the snapshot/export corrections, 73 focused checks passed in 30.059
seconds (`.agent/resumed_memory_export_focused.log`): six snapshot-compaction
and six streaming-export checks plus existing lazy/results/frozen-oracle,
run-control and Hex engine checks. This reuses the earlier passing verification;
it does not turn the historical 610-test run into a complete passing run.

The original build environment points to a missing Python 3.12 installation.
Testing uses a private workspace-local Python 3.12.8 recovered from existing
packaged libraries and the existing environment. No required dependencies were
added. NumPy, SciPy, Qt, Gmsh and numba are available; PARDISO, CHOLMOD, pyamg and
threadpoolctl are unavailable. Optional adapters are tested with mocks and are
not described as validated installations. Initial broad-test runtime failures
were corrected before the clean 322-test pass.

## Legacy behavior and run records

`SolidRunSettings()` selects Legacy. Optional saved-case overrides resolve
against copied plans. Geometry applies to the continuation chain; an absolute
displacement target applies only to the selected case. The original return
tuple, schema version 1, status fields, scalar material/element/bar methods,
recursive cutbacks, candidate ordering, and direct SciPy calls remain the
default behavior.

`SolidRunControl` provides Qt-independent timestamped logs, exclusive timing
buckets, counters, progress, profiling and cooperative Stop/Pause. Requests are
handled between attempts. Only accepted states are committed and retained for
recovery. An incomplete result has `completion="incomplete"` and
`converged=False`; it retains existing legacy status values.

Requested/saved/effective settings, material inputs, source and mesh hashes,
termination reason, counters and timings are additive metadata. Profile output
includes primary result serialization. The small additive `.run.json` sidecar
holds actual final result/profile I/O times; its own terminal write is excluded
to avoid self-referential timing. Runtime estimates perform one virgin assembly
and constrained factorization and do not commit a material state.

## Accepted-state memory and export

Accepted recovery histories remain complete. Snapshot creation now avoids a
second materialized trial-state dictionary copy when the exact array-backed
state source already contains identical values. Type, field order, float signed
zero, array dtype/shape/bytes and mutation guards retain the original copy path
for changed or custom states. Constitutive laws, equilibrium checks and exported
point histories are unchanged.

The old exporter formatted every deferred history while building diagnostics:
`SnapshotStep.items()` resolved excluded result fields before filtering them.
It then normalized the full payload and built one whole JSON string. Diagnostics
now filter keys before access. Atomic export writes one root field or accepted
step at a time using the unchanged `_json_value` and JSON encoding options.
Scratch responses avoid retaining export-only point caches in earlier native
histories; already resolved public edits remain preserved. The existing temporary
file, flush/fsync and atomic replacement retain every accepted state and preserve
the previous destination on failure.

The CPU1/isolated 32-state, one-element fc28 MPa viscous Tet14 diagnostic measured
retained snapshot storage of 432,673 to 301,569 bytes, a 30.3% reduction. Export
extra traced peak allocation fell from 3,673,722 to 201,393 bytes, a 94.52%
reduction. All 32 states and the complete 988,568-byte JSON output matched exactly.
Old snapshot/save methods were extracted from the pre-memory source checkpoint;
the normalization AST was unchanged. Evidence is
`.agent/resumed_memory_measurement.json`/`.log`.

These are small-fixture retained-storage and tracemalloc measurements, not
whole-process RAM or full-beam timing measurements. Tracing wall times do not
establish a solver speedup. Streaming bounds additional formatting memory but
large complete recovery histories can still produce large files.

## Available linear solving

Legacy Auto leaves existing thread limits unchanged. Explicit 1/2/4/all limits
use threadpoolctl when installed, otherwise scoped control of supported already
loaded OpenBLAS providers; exact previous limits are restored on all exits.
Unsupported pools are identified in metadata and left unchanged.

SciPy SuperLU is the measured available direct backend. Its Python API cannot
reuse symbolic analysis; optional cached ordering is labelled accordingly.
CHOLMOD symbolic reuse and PARDISO adapters require an actual available,
validated installation. Auto does not treat a fallback-only run as validation
of the requested backend.

CG requires verified SPD. MINRES requires symmetry and a positive-definite
preconditioner. General tangents use GMRES/ILU. Iterative tolerance defaults to
`1e-11`; true residual checks trigger direct fallback on failure. On the frozen
real agreement workload, CG lacked verified SPD, and GMRES/MINRES reached their
bounded iterative checks and fell back to SciPy. These outcomes validate
recovery, and establish no iterative speedup recommendation.

## Incremental assembly measurements

The full measurements are in [solid_speed_measurements.json](solid_speed_measurements.json).
The current assembler was profiled on 4,998 synthetic elements and a fresh
0.15 m beam (4,018 Tet10 elements, 7,906 nodes), with controlled BLAS limits.
Serial, threaded and JIT paths preserve ordered quadrature, bar accumulation
and CSC duplicate sums. JIT uses float64 without fastmath; optional failures
retain the NumPy/scalar fallbacks.

The assembly benchmark helper used fc=30 MPa. Actual editable-beam acceptance
uses the current saved fy as fc=28 MPa. Geometry, E/nu, loads and section bars
come from the same unchanged model; its source hash alone does not imply
identical concrete inputs. No final-target comparison comes from this benchmark.

Five warmed, interleaved serial/JIT pairs measured:

| Real beam path | Serial median, s/assembly | JIT median, s/assembly | Serial/JIT ms/element | Median paired speedup |
| --- | ---: | ---: | ---: | ---: |
| Small strain/four | 1.9925 | 1.2402 | 0.4959 / 0.3086 | 1.150x |
| TL/keast14 | 3.4728 | 3.9067 | 0.8643 / 0.9723 | 0.947x (slower) |

Separate medians drifted during measurement, so the paired speedup is used for
the recommendation. The earlier three-sample matrix is preserved as preliminary
data. Its large ratios do not establish preset gains. These are incremental
assembly measurements; the historical 20.40x batching gain is separate.

For the virgin small-strain/four tangent, serial assembly plus constrained
factorization medians were 2.529, 3.699, 4.932 and 4.109 seconds with CPU limits
1, 2, 4 and all (all resolves to four here). Matrix/solution agreement and exact
limit restoration passed. One auxiliary raw-RHS residual diagnostic initially
failed on the unchanged direct baseline at 1.10159e-8; its backward error was
2.20358e-19. The corrected physical-RHS diagnostic and requested equivalence
gates passed without changing their tolerances.

Fast and Robust use the measured small-strain choice: legacy direct calls,
one CPU thread, serial JIT. Legacy and Accurate retain serial NumPy and existing
thread limits. Threaded chunks remain opt-in. Neutral acceleration retains
Legacy TL physics and full Newton and applies only the measured CPU limit.

## Opt-in robustness

Viscosity is a separate law with `damage_viscosity`; existing concrete `mu`
still means shear modulus. Zero viscosity dispatches to the original law.
Backward-Euler damage relaxation uses fixed attempt pseudo-time and separately
stores inviscid/regularized histories. Cutbacks reset from the accepted state.

Adaptive stepping is separate from legacy recursion and retains increment,
rejection and damage-onset memory through continuation. Modified Newton refreshes
the correction factorization every three iterations by default. Limited-memory
inverse Broyden and a normalized stabilized secant correction restart or cut
back when invalid or stagnant. Actual forces and physical force/control
equilibrium remain mandatory for all convergence choices.

Spherical and cylindrical arc length preserve predictor orientation, actual
loads, rollback and material history. A target crossing is discarded before an
exact displacement-controlled terminal attempt from the preceding accepted
state. Arc length currently requires full Newton with force convergence and
halving search; AT1, modified/Broyden, energy/increment criteria, cubic/secant
and onset-limiter combinations are explicitly rejected.

## Editable-beam acceptance

The actual editable GRAV case saves 30 nominal steps and 30 states with an
absolute −30 mm target. The historical 1000-step benchmark override is a
different configuration. Acceptance meshed the original file once at 0.15 m
(4,018 Tet10 elements, 7,906 nodes, 23,730 total DOFs) and independently resets
states between Legacy, Fast, Robust and neutral runs. Legacy retained actual
saved controls and overrode only the selected target to −10 mm. No model
writeback or golden regeneration is used.

The existing dialog initializes uniform concrete using saved E/nu and material
fy as fc when positive, with ft=3 MPa, Gf=100 N/m and Gc=15000 N/m. These explicit
3D inputs are separate from saved frame hysteresis parameters. Embedded bars
use section reinforcement and saved steel E/fy with H=0. No fracture-energy
calibration is implied.

Legacy completed its quiet measurement and terminated with non-convergence at
−5.1875 mm: 5892.078535 s wall, 38 accepted steps, 30 rejected attempts and
1084 Newton iterations; final accepted lambda .5585940279130043 and force
residual .024596193614802878 N. This is an incomplete −10 mm baseline. Its
lambda cannot be used as a −10 mm reference or establish a final-target speed
or solution comparison.

Fast also terminated with non-convergence: 4346.016 seconds wall, 12 accepted
steps and 10 rejected attempts; final accepted displacement −2.728027344 mm
and lambda .3611861651301812. Fast's first approximately 36 minutes were quiet;
later work overlapped other numerical jobs. Its full wall time is noncomparative.
Neither incomplete row establishes a −10 mm final lambda or a full-target
speedup. The earlier controlled assembly/CPU measurements remain separate
evidence.

The original Tet10 worker was stopped during subsequent Robust setup before
its first numerical attempt. The separate corrected-source resumed Robust
worker and Custom force-criterion experiment were later interrupted by the
user, without completed rows. Their partial logs and diagnostic reports are
preserved. Neutral equivalence, completed Robust/tuning and a qualified −30 mm
Tet candidate remain pending. Interrupted numerical states stayed in worker
memory and cannot be reconstructed from diagnostic logs. The private resumed
wrapper retains exact Legacy/Fast rows and their native archives, then starts
remaining trials from independent virgin copies; it does not restart an
interrupted numerical state.

The original process used the A–F numerical modules already loaded before
publication of the terminal-target, Auto-thread metadata and acceptance-runner
corrections. The 49-file source snapshot recorded before publication is
`.agent/checkpoints/Acceptance_loaded_source/files.json`. It records captured
source files and hashes; it does not inspect every resident Python code object.
Source hashes generated later in run metadata describe on-disk files at the
time they were read and do not prove that the process executed those revised
files. Final-source regression checks and any labelled corrective target runs
must be reported separately from this original resident-code run.

The original log/JSON and timings are preserved. The additive provenance
companion `.agent/solid_acceptance_final.provenance.json` labels completed
original rows without rewriting the original report. A completed −30 mm run
can support a numerical candidate;
its speed ranking requires uncontended comparison. Any raw runner selection
based on overlapping wall times is a candidate order, not proof that it is
the fastest configuration. Final lambda differences require complete runs at
the same target; no final-target difference is claimed from incomplete Legacy.

The structured Hex8 actual-input −10 mm gate remains complete: 640 elements,
1,215 nodes, 800 embedded segments, small strain/eight positive Gauss points,
fc28 MPa and Robust viscosity .001. It used 234 accepted steps, 12 rejected
attempts and 1,631 Newton iterations; final displacement −.01 m and lambda
.8335824177229381. Full JSON export/reload was included in its 2434.336832-second
wall time. Its discretization, physics and I/O differ from the Tet runner, so
those wall times do not establish a comparative speedup.

An earlier required production Hex8 −30 mm worker was interrupted after accepting
−13.303355 mm at 2836.630 seconds, with five rejected attempts. Its summary
contains no completed row and its log remains partial
(`.agent/hex8_actual_30mm_final.json`/`.log`). The −10 mm result remains valid
evidence but does not substitute for an independent virgin −30 mm gate.

The fresh 0.15 m Legacy-criterion Hex run was stopped by the root agent after
accepting −26.885198 mm: 563 accepted steps, eight rejected attempts and
3989.861 seconds to the solver Stop boundary. Recent minimum-step progress had
projected approximately nine further solve hours. Its old exporter then reached
about 10.1 GB private memory with only roughly 1–2 GB available system commit.
The exporter was terminated before an atomic primary JSON existed. The worker
has ended; no full-target gate, roundtrip or recoverable numerical checkpoint
was produced. Raw `.agent/hex8_actual_30mm_resumed.log`, summary and budget files
remain intact, with the separate `.agent/hex8_actual_30mm_resumed.agent_stop.json`
companion recording the action and observed limits. Diagnostic logs cannot
reconstruct the lost accepted material states.

The 62-file `.agent/checkpoints/Resumed_pre_memory_fixes/files.json` capture
preserves the source before the retention/export corrections. Current on-disk
hashes must not be used as proof that the ended worker executed revised code.
Original Legacy/Fast rows and preserved native archives remain untouched.

After the memory corrections, a distinct 0.6 m force-criterion probe reached
its six-minute solve cap and stopped at −16.798421 mm: 102 accepted steps,
41 rejected attempts and 1,777 Newton iterations. Its 395.940012-second wall
includes export/reload. Complete accepted-state JSON and eight-point roundtrip
passed (`.agent/hex8_force_coarse_probe.json`/`.log`), while the −30 mm completion
gate failed because the target was not reached. This coarse, bounded,
noncomparative observation does not qualify the required 0.15 m full-target run
or establish a speed ranking.

`run_hex8_acceptance.py --convergence-criterion force` is an explicit Custom
choice. Omission retains the previous criterion; saved physical force/control
tolerances and mandatory equilibrium checks remain unchanged. Incomplete JSON
larger than 128 MiB is preserved without whole-history reload: the runner records
`snapshot_json_roundtrip_attempted=False`, `snapshot_json_roundtrip=False` and
the reason. Such a large-partial check is not attempted and is not reported as
passing. Completed targets still require their normal roundtrip gate.

A paired coarse-state diagnostic completed in 6.303 seconds. At identical
committed point/bar states and original normalized pseudo-time, 3 and 30 μm
attempts needed two Legacy iterations versus one force-criterion iteration.
The force residual was about 3.3e−5 N against 37.36/37.42 N tolerances, the
control error was 3.47e−18 m, and load-factor differences were about 7e−11.
Committed histories remained unchanged. This local result does not establish
fine-mesh convergence or a full-path speedup (`.agent/hex8_coarse_same_state_probe.json`).

The subsequent virgin 0.15 m Custom trial used Robust choices with the explicit
force criterion. Its estimate, given before launch, was 60–90 minutes with a
90-minute cooperative Stop budget. It reached −27.8378763616 mm, 320 accepted
steps and 53 rejected attempts before an agent-requested Stop at 3708.436
seconds. A roughly 9 μm attempt failed after 40 Newton iterations with a
116.239 N physical force residual; the following 4.45 μm fallback advanced only
after more than four minutes. Late progress projected approximately 5.8 hours
remaining. This is a physical force-equilibrium barrier, beyond the earlier
extra displacement-correction criterion. The existing adaptive controller also
halves accepted increments needing ten or more iterations when its target is
six; changing that schedule would be a distinct Custom choice.

The full partial-history export is pending at this update; its worker remains
source-frozen against the 62-file prelaunch capture. Export memory has stayed
near 3.2 GiB while the temporary JSON grows. The next diagnostic compares
existing full/modified Newton and legacy/energy residual merit at the identical
fine state, retaining physical criteria, viscosity and original pseudo-time.
Completion, exact −30 mm target and eight-point roundtrip remain required. No
completed beam recommendation or full-target speedup has been earned.

## Dialog and viewer behavior

First use selects Legacy. Selecting a preset fills visible controls; edits mark
it Custom. Optional overrides retain saved-case labels, units and validation.
Fast/Robust retain saved force tolerances unless overridden. The Gf/Gc suggestion
uses fcm=fc/MPa+8, Gf=73 fcm^0.18 N/m and the explicitly heuristic Gc=150 Gf;
using it records the assumption. Embedded-rebar H is separate from continuum J2 H.

Full Run and Estimate consume a deep-copied editable-model temporary snapshot.
Output identity remains the original model path. Original file and object graph
immutability are tested. Preview Mesh and Analyze Subsection preserve their
existing behavior. Settings use an isolated solid preference namespace keyed by
normalized model-path hash, preserving unrelated preferences.

Loop defaults off. Complete accepted load-displacement diagnostics are plotted,
including the current incomplete case; marker and click-to-jump use available
saved states. Reaction is offered only when an explicit projection is available.
Damage surfaces are labelled "smeared damage, not a crack face". Equivalent
crack width is the estimate damage_t*kappa_t*characteristic_length in metres.
Principal tensile-strain glyphs use a deterministic subset in the reference/
material basis. The maximum-IP-damage filter retains picking and newly exposed
internal faces. Derived caches are bounded; ordinary JSON, lazy histories,
single-state layout, AT1 semantics and original playback remain supported.
