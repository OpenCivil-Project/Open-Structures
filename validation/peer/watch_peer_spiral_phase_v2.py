"""Reviewed spiral watcher with the actual V5 controller CLI.

V5 runs by default and accepts --dry-run; it has no --run switch. Clone only
this add-only watcher transport into private globals and remove that switch.
No analysis or earlier-file modification happens while loading this wrapper.
"""
from pathlib import Path
import sys

sys.dont_write_bytecode = True
_peer = Path(__file__).resolve().parent
_source = (_peer / "watch_peer_spiral_phase.py").read_text(encoding="utf-8")
_before = 'str(CONTROLLER), "--run", "--overlap-parent"'
_after = 'str(CONTROLLER), "--overlap-parent"'
if _source.count(_before) != 1:
    raise RuntimeError("Protected phase watcher controller call differs; inspect before launching")
_source = _source.replace(_before, _after)
exec(compile(_source, str(Path(__file__)), "exec"), globals())
