"""Boundary adapter capturing every subtree on every wait pass.

Earlier helper is preserved. Inspection performs no suspension or analyses.
"""
from pathlib import Path
import sys
sys.dont_write_bytecode = True

_path = Path(__file__).with_name("upgrade_peer_parallel_queue_at_boundary.py")
_source = _path.read_text(encoding="utf-8")
_before = '            active = [child for child in children if child.identity.alive() or child.live_descendants()]'
_after = '''            active = []
            for child in children:
                descendants = child.live_descendants()
                if child.identity.alive() or descendants:
                    active.append(child)'''
if _source.count(_before) != 1:
    raise RuntimeError("Protected boundary helper changed; skip replacement")
_source = _source.replace(_before, _after)
exec(compile(_source, str(Path(__file__)), "exec"), globals())
