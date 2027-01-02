"""Create the consolidated survey once from the completed read-only inventories."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
target = root / "SOFTWARE_FEATURES.md"
if target.exists():
    raise FileExistsError("Existing survey must be preserved")
opensees = (root / "SURVEY_OPENSEES.md").read_text(encoding="utf-8")
materials = (root / "SURVEY_MATERIALS_FIBERS.md").read_text(encoding="utf-8")
loads = (root / "SURVEY_LOAD_CASES.md").read_text(encoding="utf-8")

# Keep the complete catalog once and the complete load-case matrix once.
materials = materials[:materials.index("## Complete executable OpenSees material catalog")] + materials[materials.index("## Mander confinement options and material source"):]
loading_start = opensees.index("## Loading, geometry, convergence, and run controls")
loading_end = opensees.index("## Results and existing comparison facilities")
loading = opensees[loading_start:loading_end]
geometry_paragraph = loading.split("\n\n")[1]
opensees = opensees[:loading_start] + "## Converter geometry and supported loads\n\n" + geometry_paragraph + "\n\n" + opensees[loading_end:]
preface = """# OpenCivil features for RC column cyclic validation

Survey date: 2026-11-08. Read-only software review completed before further building or tuning. This is the feature menu for the PEER campaign; the Gill 1/2/3 examples are usage examples, not the feature boundary. **Not used by Gill** is stated throughout. Availability is distinguished between the automatic OpenSees adapter, native solver, UI-only fields, and inactive settings.

The review covers every Python file in `core/opensees_port/`, the material UI and generated model panel, Mander calculations, load cases/protocols, native fibers/hinges, and force/history export. Source references identify files, classes/functions and checked locations. Runtime catalog inspection imported definitions only; no model analysis ran during the survey.

**Important corrections:** Circular columns and circular hoop/spiral confinement already exist. Bond slip, steel buckling, fatigue, rupture and pinching already exist. Native custom fibers represent arbitrary per-fiber coordinates/areas/materials; automatic OpenSees rectangular/circular restrictions must not be called software-wide missing features. Earlier specimen `build_status.txt` notes are provisional preflight findings. Do not silently approximate an unavailable geometry or loading feature.

The latest campaign limits are 25 trials or 30 minutes per specimen, 10 minutes per individual analysis, compact curve/metrics/model outputs, and keep/discard based on full-path **force-curve error <=20%**. Report dissipated-energy error alongside. Missing source values remain missing. See [the build-guide supplement](MODEL_BUILD_GUIDE_FEATURE_SUPPLEMENT.md) and [PEER source conventions](PEER_SOURCE_FORMAT.txt).

## Material emitter function lookup

Every catalog law and parameter is listed below. This lookup identifies the actual function for each option in `core/opensees_port/os_materials.py`.

| Option | Emission / automatic-parameter function | Gill usage |
|---|---|---|
| Concrete04 | `_c04` | Gill1/2 |
| Concrete01 | `_c01`, `_c01_auto` | **Not used** |
| Concrete02 | `_c02`, `_c02_auto` | **Not used** |
| ConcreteCM | `_ccm`, `_ccm_auto` | **Not used** |
| Concrete06 | `_c06`, `_c06_auto` | **Not used** |
| ConcreteD | `_cd`, `_cd_auto` | **Not used** |
| Concrete07 | `_c07`, `_c07_auto` | Gill3 |
| ReinforcingSteel, GA/DM buckling, fatigue, isotropic hardening | `_rs` | Law used; all these optional additions **not used** |
| Steel02 | `_s02`, `_hardening_auto` | **Not used** |
| Steel01 | `_s01`, `_hardening_auto` | **Not used** |
| Steel4 | `_s4`, `_hardening_auto` | **Not used** |
| SteelMPF | `_smpf`, `_hardening_auto` | **Not used** |
| Hardening | `_hard`, `_hardening_auto` | **Not used** |
| ElasticPP | `_epp` | **Not used** |
| Hysteretic | `_hyst` | Longitudinal law **not used**; separate shear springs use Hysteretic |
| Parameter resolution | `resolve_params` | Used through conversion |
| MinMax rupture | `wrap_rupture`; called by `NonlinearSectionBuilder._emit_material` | **Not used** |
| PathIndependent memory removal | `NonlinearSectionBuilder._emit_material` in `os_nonlinear.py` | **Not used** |
| Bond_SP01 | `bond_sp01_params`, `NonlinearSectionBuilder.build_slip_section` in `os_nonlinear.py` | Used |
| Series shear Hysteretic | `derive_shear_spring`, `shear_spring_params`, `build_shear_spring` in `os_nonlinear.py` | Used; nonzero damage options **not used** |

"""
parts = [preface]
for name, content in (("Automatic OpenSees implementation", opensees), ("Material UI, confinement and native fibers", materials), ("Load cases and execution", loads)):
    lines = content.splitlines()
    body = "\n".join(lines[1:]).lstrip()
    # Each component keeps its original headings for precise lookup.
    parts.append("\n# " + name + "\n\n" + body + "\n")
with target.open("x", encoding="utf-8", newline="\n") as stream:
    stream.write("\n".join(parts))
print(str(target), target.stat().st_size, "bytes")
