# PEER missing-longitudinal-fu re-screen

2026-11-15. This is a bounded, read-only update to the earlier
[32-record reference-only screen](PEER_REFERENCE_ONLY_CLEAN_SCREEN.md) and the
[strict-route recount](PEER_ELIGIBILITY_REVIEW.md). Their historical CSVs and
population totals remain unchanged. No specimen model was built, no structural
analysis ran, and no source, trial or saved result was modified by this screen.

**The missing-fu convention removes the longitudinal-steel mapping gap for
Ohno/Nishioka L1, L2 and L3 (IDs 30–32). All twelve specimens blocked only by I01
in the strict recount now pass the ordinary loader.** Mapping readiness is not
evidence of convergence, accuracy or complete physical-apparatus reconstruction.

## Convention and scope

Missing longitudinal ultimate strength remains `fu=0` in the material; it is
never replaced by a fabricated measurement. The general OpenSees adapter uses
the measured yield strength as the symmetric plateau: `Esh=0` and bilinear
hardening ratio `b=0`, without the measured-fu route's minimum hardening floor.
Every saved catalog selection uses the explicit ElasticPP plateau adapter for
this missing-fu branch, with incompatible active catalog effects rejected. The
baseline ReinforcingSteel Chang–Mander hardening fit needs a measured ultimate
strength. The existing steel modulus and strain choices are retained. Measured
`fu>fy` follows the existing adapter exactly.
The source reader may represent an unreported strength as `None`; new model
materials retain the existing `fu=0` missing-value sentinel.

Without measured fu, bar-slip and empirical strength-ratio hinge calculations
are unavailable. The no-slip baseline uses the existing general automatic
HingeRadau convention `Lp=0.08L`; no strain-penetration term is inferred. Active
strength hardening, buckling or fatigue options requiring the absent material
data remain unavailable with a reason. The
[steel convention help](LONGITUDINAL_STEEL_MISSING_FU.md), new model notes and
material panel tooltip record the convention. This re-screen assumes the
ordinary no-slip baseline and
does not select another trial, change a default, or calibrate against FD data.

## All 32 reference-only records

The earlier broad and description filters are unchanged: 19 broad R/I/RI
matches and 10 conventional descriptions. **Three now have no remaining
mapping losses under that screen's explicit reference-conversion conventions;
29 retain other blockers.**

| IDs | Specimens | Result after missing-fu support |
|---|---|---|
| 30–32 | Ohno and Nishioka 1984, L1/L2/L3 | No remaining steel/section mapping loss; measured fy=362 MPa, fu=0, uniform eight D19 bars, equal 31.5 mm covers, ordinary perimeter R ties |
| 98–100 | Umehara and Jirsa, CUS/CUW/2CUS | RJ anchorage/confinement remains unavailable |
| 101 | Bett et al., No. 1-1 | Diagonal topology and positive hoop-set count remain unmapped |
| 165–168 | Saatcioglu and Grira, BG-1/BG-2/BG-3/BG-4 | Interlocking topology and hoop-set counts remain unmapped; BG-1 also has incomplete FD data |
| 169–174 | Saatcioglu and Grira, BG-5 through BG-10 | Interlocking topology, hoop-set counts and welded-grid detail remain unmapped; BG-5/BG-6/BG-7 also have incomplete FD data |
| 187–189 | Mo and Wang, C1-1/C1-2/C1-3 | RJ anchorage/confinement remains unavailable |
| 190–192 | Mo and Wang, C2-1/C2-2/C2-3 | Actual interlocking hoop paths/support topology remains unimported |
| 193–195 | Mo and Wang, C3-1/C3-2/C3-3 | Interlocking topology and atypical transverse detail remain unmapped |
| 215–220 | Paultre and Legeron, six columns | Diagonal topology, mixed bar diameters/strengths and hoop-set counts remain unmapped |

Ohno/Nishioka have complete original FD counts: L1 224/224, L2 613/613, L3
1548/1548. Transverse fu=0 retains the previously documented Mander ultimate
fallback. The reported transverse ratio remains a reporting annotation while
the baseline uses its geometric ratio; these established conventions are not
new mapping losses. Their covers are marked “scaled from drawing.”

**The unchanged ordinary loader still rejects Type III/IV P-D labels.** It does
not automatically install the separately selected reference-force conversion.
Consequently IDs 30–32 are zero-drop *mapping candidates under the expressly
selected reference-conversion setup*, not immediately callable through that
unchanged loader. The records' actuator arms have no declared units. The prior
explicit mm convention, reduced vertical-P condition and untraced 3000 pin
separation qualifications still apply; this feature supplies none of those
missing facts. No record in the 32 was passed to a specimen builder.

## Twelve sole-I01 strict-route blockers

Each current metadata source still reports longitudinal fu=0 with positive fy.
Their original numeric FD resources are complete. Only the I01 adapter gap is
removed; the prior reporting-only I11/I12/I16/I18 conventions remain visible in
the CSV.

| ID | Specimen | Measured fy (MPa) | Ordinary loader after fix |
|---:|---|---:|---|
| 104 | Saatcioglu and Ozcebe 1989, U1 | 430 | Pass |
| 105 | Saatcioglu and Ozcebe 1989, U3 | 430 | Pass |
| 106 | Saatcioglu and Ozcebe 1989, U4 | 438 | Pass |
| 303 | Lim et al. 1990, Con1 | 448 | Pass |
| 304 | Lim et al. 1990, Con2 | 448 | Pass |
| 305 | Lim et al. 1990, Con3 | 448 | Pass |
| 308 | NIST, Model N1 | 446 | Pass |
| 360 | Vu et al. 1998, NH1 | 427.5 | Pass |
| 362 | Vu et al. 1998, NH3 | 427.5 | Pass |
| 365 | Vu et al. 1998, NH6 | 486.2 | Pass |
| 366 | Kowalsky et al. 1996, FL1 | 477 | Pass |
| 368 | Kowalsky et al. 1996, FL3 | 477 | Pass |

These twelve therefore become ordinary baseline-buildable under the strict
recount's accepted scaffold/reporting conventions. “Buildable” here means no
remaining identified strict-route prerequisite gap: their loaders were checked,
and the common no-fu section/emitter path was verified using synthetic test
data. Actual specimen construction and structural solving were expressly
excluded. Double-cantilever labels and lightweight-concrete comments keep the
earlier review's treatment; this change does not add apparatus or concrete
density/compliance physics.

## Evidence and reproduction

[PEER_MISSING_FU_RESCREEN.csv](PEER_MISSING_FU_RESCREEN.csv) contains all 44
individual rows, fresh source values, metadata line maps, metadata and original
FD SHA256 hashes, original pair counts, remaining mapping blockers and loader
status. All 44 metadata hashes match their earlier recorded source hashes.
Historical CSVs supply only the requested ID/path population and prior
reporting classifications; engineering values are parsed again from metadata.
Original FD pairs are counted using the existing pure parser, with no source
gate or refetch for the 32-record population. The twelve complete records use
the ordinary loader, which reads source data but constructs no model.

```powershell
.\.venv-build\Scripts\python.exe -B -m validation.peer.screen_missing_longitudinal_fu --output docs/PEER_MISSING_FU_RESCREEN.csv
.\.venv-build\Scripts\python.exe -B -m unittest tests.test_peer_missing_fu_screen
```

The bounded helper has no calls to `build_model` or solver entry points. Tests
enforce prohibited specimen construction, verify the unchanged four incomplete
FD records, distinguish invalid positive fu from missing fu, preserve the
Type III/IV loader distinction, and compare the saved report with a fresh screen.
