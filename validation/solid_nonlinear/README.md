# Nonlinear solid verification

This directory records independent analytical continuum benchmarks and the
provenance of an experimental reinforced-concrete comparison. It does not use
the existing frame-solver predictions as an experimental reference.

Run focused tests from the repository root with an available Python environment
containing the project's existing NumPy/SciPy dependencies:

```powershell
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p "test_solid_*.py" -v
```

The restricted shell sandbox initially could not access the base Python 3.12
installation used by `.venv-build`. The existing build environment runs after
the shell approval for focused `-m unittest` commands; no dependencies or new
interpreter were installed. The verification report records what actually ran.

`gill_no2_source.json` identifies the local experimental source, source hashes,
measured geometry/material strengths, unit evidence, and four points from the
first positive loading branch. The complete 628-point curve remains in the
existing PEER specimen directory. The metadata cites Gill, Park and Priestley,
University of Canterbury Report 79-1 (1979), and labels this as a double-ended
column. The original experimental report was not newly retrieved in this work.
The data header does not itself declare units; the recorded mm/kN interpretation
must be checked against the original publication before engineering use.

A cantilever of length equal to the reported distance to inflection is only a
half-specimen approximation. Unknown boundary details, measured modulus,
tensile fracture energy, compression softening, bond, transverse steel topology,
confinement, geometric effects, and cyclic concrete hysteresis prevent this
initial implementation from establishing full experimental accuracy. A computed
comparison must report its numerical error and those assumptions. It must never
be promoted to a passing nonlinear RC validation solely because it runs.

`experimental_comparison.py` implements both an uncracked reinforced elastic
baseline and a nonlinear axial-preload/lateral-loading diagnostic. The focused
tests write machine-readable reports. Tensile and compression softening energies
and the concrete elastic/tensile strength estimates are declared assumptions;
they are not fitted to the observed curve. All reached experimental targets
must satisfy the actual solver equilibrium tolerance. Target failures and
prediction discrepancies remain in the report.

An original force-controlled attempt is archived in
`archive/gill_no2_superseded_stress_split_comparison.json` and excluded from
current-source verification. A material audit rejected its effective-stress
spectral law after an energy-cycle defect was found. The energy-consistent
strain spectral replacement was tested with imposed experimental deflections.
It reached only the first target, overpredicted shear by 34.71%, and failed
before the second target after 37.30 minutes. The current report is
`gill_no2_displacement_comparison.json`; this is an explicit failed engineering
comparison, even though the diagnostic software checks pass.

Run the diagnostic separately (the recorded current run took 2,238.287 seconds):

```powershell
.\.venv-build\Scripts\python.exe -m unittest discover -s tests -p "test_solid_experimental.py" -v
```

The archived force-control study is excluded from automatic discovery. A future
current-law force diagnostic can be requested explicitly:

```powershell
python -m validation.solid_nonlinear.experimental_comparison --control force --divisions 6 2 2 --output report.json
```

It must be evaluated independently; the superseded archived report is not a
passing comparison. The default broad solid-test pattern also includes the
lengthy active experimental diagnostic.

See `core/solver/solid_elements/VERIFICATION.md` for analytical formulations,
acceptance criteria, executed results, and the locking limitation.
