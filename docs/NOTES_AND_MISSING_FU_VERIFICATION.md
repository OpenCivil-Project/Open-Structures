# Notes display and missing longitudinal fu verification

2026-11-15. Both tasks complete. Existing defaults, materials, analysis controls,
trials and saved results were preserved. The authorized C1-1 saved-model change
is exactly one JSON leaf: `/pushover_param_sets/0/notes`. No specimen models
were built. Only Gill 3/B7 fixed-model solver regression replays and an isolated
material test ran; C1-1 used saved-history replay only. No tuning or sweeps ran.

## Task 1

The Pushover Curve notes use a read-only plain-text box, fixed height 80 pixels,
with their own vertical scrollbar and wrapping even for long unbroken JSON.
Text length cannot grow the box or shrink the plot. Empty notes remain hidden;
unit/range redraws keep the notes reading position. Existing plot/page scrolling,
minimum plot height and fixed Close button are preserved.

C1-1 notes now contain the original J-hook/validation caveat, “untuned V4
baseline,” and a pointer to the sibling `configuration.json`. Full configuration
and saved result files are unchanged. Gill 3 and B7 display normally.

Changed files:

- `app/dialogs/pushover_curve_dialog.py`
- `tests/test_pushover_notes_display.py`
- `validation/peer/Mo and Wang 2000,C1-1 (Rectangular)/model_exploratory_20261115/C1-1_exploratory.mf` — notes only

Four new notes tests and 21 existing viewer/reference tests passed. The new
checks cover prose, multiline and unbroken JSON, small/large windows, independent
notes scrolling, read-only input preservation, selected units, redraw scroll
retention, empty notes and stopped-case reasons.

## Task 2

Missing longitudinal `fu=0` remains missing. The general adapter emits ElasticPP
at the supplied elastic modulus and measured `+/-fy`, with exact zero hardening:
**`b=0`, `Esh=0`**. Positive hardening was unnecessary in the isolated material
stability test, including unloading, reversal and strains beyond `eps_su`.
No ultimate strength is invented or back-calculated. Stored catalog selection
and measured-fu conversion remain unchanged. See the
[convention and limits](LONGITUDINAL_STEEL_MISSING_FU.md).

Changed files:

- `core/opensees_port/os_nonlinear.py`, `os_materials.py`, `OS_OP.py`
- `app/dialogs/os_model_panel.py`, `material_dialog.py`
- `validation/peer/build_peer_models_v2.py`
- `tests/test_opensees_missing_fu.py`
- `validation/peer/screen_missing_longitudinal_fu.py`
- `tests/test_peer_missing_fu_screen.py`
- `docs/LONGITUDINAL_STEEL_MISSING_FU.md`
- `docs/PEER_MISSING_FU_RESCREEN.md`, `PEER_MISSING_FU_RESCREEN.csv`
- Dated update pointers in `docs/PEER_REFERENCE_ONLY_CLEAN_SCREEN.md`,
  `PEER_BUILDER_INPUT_AUDIT.md`, `PEER_CAPABILITY_INVENTORY.md`

Thirteen new material/importer/GUI checks, five screening checks and 17 existing
effective-leg/reference-geometry checks passed. Synthetic rectangular/circular
builder preflight was tested; actual specimen models were not constructed.
The [44-record report](PEER_MISSING_FU_RESCREEN.md) identifies three conditional
zero-drop mappings among the 32 reference-only records (IDs 30–32), and all 12
strict-route sole-fu blockers now baseline-buildable. The separate Type III/IV
ordinary-loader gate remains. Historical matrices/source data are unchanged.

## Exact replay comparison after each task

| Model | Verification | After task 1 | After task 2 |
|---|---|---|---|
| Gill 3 | Fixed saved-model solver replay, 4,505 accepted steps | Complete mechanics exactly identical | Complete mechanics exactly identical |
| Sakai B7 | Fixed saved-model solver replay, 1,449 accepted steps | Complete mechanics exactly identical | Complete mechanics exactly identical |
| C1-1 exploratory | Saved-history replay, 42,830 points; no solver rerun | Histories, plots/references and recorded section emissions exactly identical | Histories, plots/references and recorded section emissions exactly identical |

Comparisons use a frozen current-code baseline captured before either task,
without numerical tolerance. B7's current-code baseline already differs from
its historical saved force by `0.000118798314 N`; neither change introduced any
additional difference. All three saved results/source hashes and C1-1
configuration hash are unchanged. Gill 3/B7 model bytes are unchanged; C1-1's
only changed leaf is the authorized note. Selected SI/imperial display units
were verified, and existing core catalog/default assignments matched baseline.

Private reproducible replay evidence is in `.agent/notes_fu_replay/`; project
memory and `.agent/HANDOFF.md` were updated. **60 focused tests passed** in total;
focused diff checks passed. Final help/preview-title polishing changed display
text only and its GUI test passed.
