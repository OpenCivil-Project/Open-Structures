"""Reviewed controllerV6 forwarding builderV7 without changing active queues."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True

_source = Path(__file__).with_name("run_peer_unattended_controller_v6.py").read_text(encoding="utf-8")
_changes = [
    ('base.WORKER = base.PEER / "run_peer_specimen_unattended_v6.py"',
     'base.WORKER = base.PEER / "run_peer_specimen_unattended_v7.py"'),
    ('builder="build_peer_models_v6",', 'builder="build_peer_models_v7",'),
    ('import run_peer_specimen_unattended_v6 as runner', 'import run_peer_specimen_unattended_v7 as runner'),
    ('choices=["build_peer_models_v3", "build_peer_models_v4", "build_peer_models_v6"],',
     'choices=["build_peer_models_v3", "build_peer_models_v4", "build_peer_models_v6", "build_peer_models_v7"],'),
    ('default="build_peer_models_v6")', 'default="build_peer_models_v7")'),
]
for _before, _after in _changes:
    if _source.count(_before) != 1:
        raise RuntimeError("Protected controllerV6 changed; refuse automatic forwarding")
    _source = _source.replace(_before, _after)
exec(compile(_source, str(Path(__file__)), "exec"), globals())
