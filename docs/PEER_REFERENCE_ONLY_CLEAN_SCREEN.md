# PEER Type III/IV reference-only clean specimen screen

2026-11-15. Read-only specimen screening; no models were built and no structural analyses were run for this report. The separate authorized exploratory C1-1 run is outside this screen.

This report preserves the screen before missing-longitudinal-fu support. The
later [missing-fu re-screen](PEER_MISSING_FU_RESCREEN.md) identifies three
conditional zero-drop mapping candidates (IDs 30–32) and keeps the separate
Type III/IV loader gate explicit. The historical CSV below is unchanged.

**Result: 19 broad R/I/RI matches, 10 conventional descriptions, zero currently faithful, zero-drop ordinary OpenSees baseline candidates.** The list concerns record fidelity and current automatic mapping, not a claim that OpenSees cannot represent these specimens.

## Scope and method

The 32-record population comes from [PEER_RAM_GEOMETRY_VERIFICATION.md](PEER_RAM_GEOMETRY_VERIFICATION.md): Type III IDs 30?32, 98?101 and Type IV IDs 165?174, 187?195, 215?220. Every one is rectangular and has Lmeasured=L. Type IV also has L-Top=0; Type III has the positive fixed upper-pin separation needed by the signed correction. These satisfy the audit's reduced vertical-P condition under which only the reference-force conversion is needed for the actuator issue.

Every value in the accompanying [CSV](PEER_REFERENCE_ONLY_CLEAN_SCREEN.csv) was reread from that specimen's current `metadata.txt`; the prior matrix supplied paths only. The CSV includes source file hashes and a JSON map of metadata line numbers for values. Original force?displacement numeric-pair counts were also read; no refetch or source modification occurred.

The arm fields in these 32 metadata records **do not declare units**. Their raw strings are retained. Treating them as mm is the explicit session-selected convention, not evidence that the metadata or original rig confirms that unit. P, L, dimensions, covers, steel/concrete strengths and bar diameters have units in the records. The broader audit's force-provenance and vertical-P qualifications remain applicable.

The broad filter requires R/I/RI, uniform corner/intermediate sizes and strengths where intermediate bars exist, consistent perimeter counts, and equal directional covers. The conventional-description subset additionally excludes explicit welded grids and atypical transverse reinforcement. ?Conventional? describes what the source says; it does not certify fully imported hoop geometry. No I-only record occurs.

## Ten conventional-description candidates

| ID | Specimen | Type | Ties | P (kN) | L = Lmeasured (mm) | Raw top / bottom | Remaining issue |
|---:|---|:---:|:---:|---:|---:|---:|---|
| 30 | Ohno and Nishioka 1984, L1 | III | R | 127 | 1600 | 3,000 / 0 | Longitudinal fu=0; ordinary adapter blocks |
| 31 | Ohno and Nishioka 1984, L2 | III | R | 127 | 1600 | 3,000 / 0 | Longitudinal fu=0; ordinary adapter blocks |
| 32 | Ohno and Nishioka 1984, L3 | III | R | 127 | 1600 | 3,000 / 0 | Longitudinal fu=0; ordinary adapter blocks |
| 165 | Saatcioglu and Grira 1999, BG-1 | IV | RI | 1782 | 1645 | 0 / 0 | RI paths absent; 11 hoop sets ignored; FD incomplete |
| 166 | Saatcioglu and Grira 1999, BG-2 | IV | RI | 1782 | 1645 | 0 / 0 | RI paths absent; 22 hoop sets ignored |
| 167 | Saatcioglu and Grira 1999, BG-3 | IV | RI | 831 | 1645 | 0 / 0 | RI paths absent; 22 hoop sets ignored |
| 168 | Saatcioglu and Grira 1999, BG-4 | IV | RI | 1923 | 1645 | 0 / 0 | RI paths absent; 11 hoop sets ignored |
| 190 | Mo and Wang 2000,C2-1 | IV | RI | 450 | 1400 | 0 / 800 | Actual interlocking hoop paths absent |
| 191 | Mo and Wang 2000,C2-2 | IV | RI | 675 | 1400 | 0 / 800 | Actual interlocking hoop paths absent |
| 192 | Mo and Wang 2000,C2-3 | IV | RI | 900 | 1400 | 0 / 800 | Actual interlocking hoop paths absent |

These are the closest descriptions, but none is a clean baseline run today:

- Ohno/Nishioka L1?L3 have ordinary perimeter R ties, eight uniform D19 bars and equal 31.5 mm covers. Both corner and intermediate longitudinal fu are reported 0 MPa (metadata line 11/12), and transverse fu is also 0 MPa (line 9). The documented longitudinal ReinforcingSteel baseline and ordinary adapter require measured fu>fy. Substituting a fabricated fu or different material/backbone would change the requested baseline. Their cover is explicitly ?scaled from drawing?; the RAM audit also leaves the exact 3000 mm-equivalent pin separation untraced.
- BG-1?BG-4 have RI ties. Their raw records provide a code, size, pitch and shear-leg count, without the complete interlocking hoop paths and supported-bar topology. Positive hoop-set counts (11 or 22, metadata line 31) are not applied structurally. BG-1's original FD path is also incomplete (1932/1935 pairs); no missing samples may be filled.
- Mo C2-1?C2-3 have complete uniform longitudinal strengths/sizes, equal 34 mm covers, twelve D19 perimeter bars, zero reported hoop sets and no atypical comment. Their RI topology is still absent from the automatic import.

## Recommendation

**Mo and Wang C2-1, ID 190, is the best next source-detail review candidate.** It has P=450 kN, L=Lmeasured=1400 mm, raw arms 0/800 (mm only under the selected convention), D6.3 ties at 52 mm and complete measured strengths. Obtain the actual interlocking hoop arrangement and supported-bar details before calling it a zero-drop test.

This is not a recommendation to build/run it with the current default mapper. Merely supplying paths does not fix baseline Mander fidelity: default Mander ignores explicit hoop paths/support stations and uses count math. MKP/SR can consume complete closed hoop geometry, and SR needs supports, but choosing either changes the documented Mander baseline. A clean candidate cannot be promised until the source detail and intended confinement treatment are reconciled. No other specimen in this population currently satisfies all requested conditions better without another missing feature or input.

## Why an accepted RI category is insufficient

[Capability inventory, confinement table](PEER_CAPABILITY_INVENTORY.md) distinguishes accepted broad descriptions from full topology. [build_peer_models_v2.py](../validation/peer/build_peer_models_v2.py) lines 229 and 410 map RI to `rect_interlocking` and copy one reported shear-leg count to both directions, but import no hoop paths. [reinforcement_geometry.py](../core/reinforcement_geometry.py) line 172 states ?RI hoop paths are undefined; only the outer perimeter is shown.? [os_nonlinear.py](../core/opensees_port/os_nonlinear.py) lines 527?528 explicitly say Mander ignores paths/support stations. Independent [os_confinement.py](../core/opensees_port/os_confinement.py) rejects incomplete interlocking geometry.

The ordinary loader also still rejects Type III/IV labels ([v2 loader](../validation/peer/build_peer_models_v2.py), lines 173?174; v3/v4 inherit it). This is a shared helper gate, not an additional physical exclusion after the expressly selected reference conversion. Removing/working around that gate alone would not resolve the per-record losses above.

Reported reinforcement ratios are retained as source fields and separately recorded as baseline conventions in the CSV; the builder derives its geometric ratio rather than substituting the reported ratio. Positive source damage observations are reporting annotations, not calibrated material thresholds. None of these reporting conventions is used to manufacture another clean candidate or to tune a curve.

## Appendix: all 19 broad R/I/RI matches

| ID | Specimen | Type | Ties | P (kN) | L = Lmeasured (mm) | Raw top / bottom | Remaining issue |
|---:|---|:---:|:---:|---:|---:|---:|---|
| 30 | Ohno and Nishioka 1984, L1 | III | R | 127 | 1600 | 3,000 / 0 | Longitudinal fu=0; ordinary adapter blocks |
| 31 | Ohno and Nishioka 1984, L2 | III | R | 127 | 1600 | 3,000 / 0 | Longitudinal fu=0; ordinary adapter blocks |
| 32 | Ohno and Nishioka 1984, L3 | III | R | 127 | 1600 | 3,000 / 0 | Longitudinal fu=0; ordinary adapter blocks |
| 165 | Saatcioglu and Grira 1999, BG-1 | IV | RI | 1782 | 1645 | 0 / 0 | RI paths absent; 11 hoop sets ignored; FD incomplete |
| 166 | Saatcioglu and Grira 1999, BG-2 | IV | RI | 1782 | 1645 | 0 / 0 | RI paths absent; 22 hoop sets ignored |
| 167 | Saatcioglu and Grira 1999, BG-3 | IV | RI | 831 | 1645 | 0 / 0 | RI paths absent; 22 hoop sets ignored |
| 168 | Saatcioglu and Grira 1999, BG-4 | IV | RI | 1923 | 1645 | 0 / 0 | RI paths absent; 11 hoop sets ignored |
| 169 | Saatcioglu and Grira 1999, BG-5 | IV | RI | 1923 | 1645 | 0 / 0 | Welded grid; RI paths/hoop sets absent; FD incomplete |
| 170 | Saatcioglu and Grira 1999, BG-6 | IV | RI | 1900 | 1645 | 0 / 0 | Welded grid; RI paths/hoop sets absent; FD incomplete |
| 171 | Saatcioglu and Grira 1999, BG-7 | IV | RI | 1923 | 1645 | 0 / 0 | Welded grid; RI paths/hoop sets absent; FD incomplete |
| 172 | Saatcioglu and Grira 1999, BG-8 | IV | RI | 961 | 1645 | 0 / 0 | Welded grid; RI paths/hoop sets absent |
| 173 | Saatcioglu and Grira 1999, BG-9 | IV | RI | 1923 | 1645 | 0 / 0 | Welded grid; RI paths/hoop sets absent |
| 174 | Saatcioglu and Grira 1999, BG-10 | IV | RI | 1923 | 1645 | 0 / 0 | Welded grid; RI paths/hoop sets absent |
| 190 | Mo and Wang 2000,C2-1 | IV | RI | 450 | 1400 | 0 / 800 | Actual interlocking hoop paths absent |
| 191 | Mo and Wang 2000,C2-2 | IV | RI | 675 | 1400 | 0 / 800 | Actual interlocking hoop paths absent |
| 192 | Mo and Wang 2000,C2-3 | IV | RI | 900 | 1400 | 0 / 800 | Actual interlocking hoop paths absent |
| 193 | Mo and Wang 2000,C3-1 | IV | RI | 450 | 1400 | 0 / 800 | Atypical transverse reinforcement; RI paths absent |
| 194 | Mo and Wang 2000,C3-2 | IV | RI | 675 | 1400 | 0 / 800 | Atypical transverse reinforcement; RI paths absent |
| 195 | Mo and Wang 2000,C3-3 | IV | RI | 900 | 1400 | 0 / 800 | Atypical transverse reinforcement; RI paths absent |

BG-5?BG-10 (169?174) explicitly say ?Transverse reinforcement welded grid?; C3-1?C3-3 (193?195) explicitly say ?Atypical Transverse Reinforcement.? They pass the broad code/longitudinal/cover filter but fail the conventional-description screen. BG-5/BG-6/BG-7 also have incomplete original FD data (CSV has exact counts).

## Appendix: 13 records excluded by the requested broad filter

| IDs | Specimens | Reason |
|---|---|---|
| 98?100 | Umehara and Jirsa CUS, CUW, 2CUS | RJ: J-hook anchorage excluded |
| 101 | Bett et al. No. 1-1 | RD: diagonal ties excluded; positive hoop-set count |
| 187?189 | Mo and Wang C1-1, C1-2, C1-3 | RJ: J-hook anchorage excluded |
| 215?217 | Paultre and Legeron No. 1006015, 1006025, 1006040 | RD plus mixed corner/intermediate diameters and strengths |
| 218?220 | Paultre and Legeron No. 10013015, 10013025, 10013040 | RD plus mixed corner/intermediate diameters and strengths |

All 32 records, including exclusions, have individual current-source values and remaining blockers in the CSV. Existing models, trials, results and eligibility matrices were untouched.
