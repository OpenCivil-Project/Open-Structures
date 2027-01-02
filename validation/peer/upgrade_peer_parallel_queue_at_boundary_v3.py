"""Same refusal gates, with a precise nonsecret descendant-rejection diagnostic."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True

_path = Path(__file__).with_name("upgrade_peer_parallel_queue_at_boundary.py")
_source = _path.read_text(encoding="utf-8")
_changes = [
    ('            active = [child for child in children if child.identity.alive() or child.live_descendants()]',
     '''            active = []
            for child in children:
                descendants = child.live_descendants()
                if child.identity.alive() or descendants:
                    active.append(child)'''),
    ('                    raise RuntimeError("Unknown owned-descendant image; resume and skip")',
     '''                    raise RuntimeError("Descendant refused; resume and skip: " + json.dumps({
                        "pid": identity.pid, "parent_pid": row["parent"],
                        "image_basename": identity.image.name, "created_filetime": identity.created,
                        "specimen_created_filetime": self.identity.created,
                        "created_before_specimen": identity.created < self.identity.created,
                        "image_allowed": identity.image in (RUNTIME.resolve(), console)}, allow_nan=False))'''),
]
for _before, _after in _changes:
    if _source.count(_before) != 1:
        raise RuntimeError("Protected helper changed; refuse automatic upgrade")
    _source = _source.replace(_before, _after)
exec(compile(_source, str(Path(__file__)), "exec"), globals())
