"""Add a circular controller from the preserved shared-budget native controller."""
import sys
sys.dont_write_bytecode=True
from pathlib import Path

PEER=Path(__file__).resolve().parent
source=(PEER/"tune_peer_native.py").read_text(encoding="utf-8")
replacements=[
    ('import build_peer_native_v2 as builder','import build_peer_native_circular as builder'),
    ('from run_peer_native_compact import run as run_native_worker','from run_peer_native_compact_v2 import run as run_native_worker'),
    ('native_v2_trial_','native_circular_v1_trial_'),
    ('MODEL_best_native_v2','MODEL_best_native_circular'),
    ('native_custom_finite_fiber_hinge_v2','native_custom_circular_finite_fiber_hinge'),
    ('def tune(folder,max_trials=25,specimen_timeout=1800,trial_timeout=600,prior_status=None):','def tune(folder,max_trials=25,specimen_timeout=1800,trial_timeout=120,prior_status=None):'),
    ('or not 0<trial_timeout<=600:','or not 0<trial_timeout<=120:'),
    ('<=600 seconds/analysis','<=120 seconds/analysis'),
    ('spec=builder.load_rectangular_specimen(folder)','spec=builder.load_circular_specimen(folder)'),
    ('parser.add_argument("--trial-timeout",type=float,default=600)','parser.add_argument("--trial-timeout",type=float,default=120)'),
]
for old,new in replacements:
    if old not in source:
        raise RuntimeError("Circular overlay marker missing: "+old)
    source=source.replace(old,new)
old_effective='real_hardening=any(spec.get(fu) is not None and spec[fu]>spec[fy] for fy,fu in (("corner_fy","corner_fu"),("intermediate_fy","intermediate_fu")))'
if source.count(old_effective)!=1:
    raise RuntimeError("Native hardening gate marker differs")
source=source.replace(old_effective,'real_hardening=spec.get("long_fu") is not None and spec["long_fu"]>spec["long_fy"]')
old_mesh='("fiber_divisions",4),("fiber_divisions",2),("core_postpeak_strain_scale",1.25)'
if source.count(old_mesh)!=1:
    raise RuntimeError("Native circular mesh choice marker differs")
source=source.replace(old_mesh,'("fiber_divisions",4),("fiber_divisions",2),("fiber_sectors",32),("fiber_sectors",8),("core_postpeak_strain_scale",1.25)')
old_params='        validation=data["peer_validation"]\n'
new_params='''        validation=data["peer_validation"]
        if params.get("confinement_form")!="source" or params.get("bar_phase_degrees")!=defaults["bar_phase_degrees"]:
            raise ValueError("Circular tuner must preserve source confinement form and bar layout convention")
        validation["catalog_route_audit"]={"native_catalog_laws_emitted":False,"native_choices":"Mander/User Defined/Park/Simple with Takeda",
            "reason":"OpenSees catalog names are inactive in native FiberSection; no15-law native sweep claimed","reference":"NATIVE_MATERIAL_ROUTE_READINESS.md"}
'''
if source.count(old_params)!=1:
    raise RuntimeError("Native validation marker differs")
source=source.replace(old_params,new_params)
source=source.replace('"native_mapping_blocked":blocked}', '"native_mapping_blocked":blocked,"catalog_coverage_blocked":"OpenSees catalog material laws are not emitted by the native fiber route; see NATIVE_MATERIAL_ROUTE_READINESS.md"}')
source=source.replace('The native worker owns its one child and\nkills it at <=600 seconds;', 'The native controller owns its one child and\nkills it at <=120 seconds;')
target=PEER/"tune_peer_native_circular.py"
compile(source,str(target),"exec")
with target.open("x",encoding="utf-8",newline="\n") as stream:
    stream.write(source)
print("Added tune_peer_native_circular.py; no analyses run")
