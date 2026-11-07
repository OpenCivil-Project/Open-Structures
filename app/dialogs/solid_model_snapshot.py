"""An editable-model run snapshot with the original output identity."""

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import tempfile
from uuid import uuid4


def file_sha256(path):
    with open(path, 'rb') as stream:
        digest = sha256()
        for block in iter(lambda: stream.read(1024*1024), b''):
            digest.update(block)
        return digest.hexdigest()


@dataclass
class SolidModelSnapshot:
    path: str
    source_identity: str
    source_sha256: str
    source_snapshot_sha256: str
    _directory: Path

    def cleanup(self):
        path = Path(self.path)
        if path.parent != self._directory:
            raise ValueError('Snapshot cleanup target does not match its owned directory')
        if path.exists():
            path.unlink()
        if self._directory.exists():
            self._directory.rmdir()


def snapshot_editable_model(model, temporary_root=None):
    identity = os.path.abspath(os.fspath(model.file_path))
    before = file_sha256(identity)
    root = Path(temporary_root) if temporary_root is not None else Path(tempfile.gettempdir())
    directory = root / ('opencivil-solid-' + uuid4().hex)
    directory.mkdir()  # One attempt: permission errors must return promptly.
    path = directory / Path(identity).name
    try:
        editable_copy = deepcopy(model)
        editable_copy.save_to_file(str(path))
        after = file_sha256(identity)
        if after != before:
            raise RuntimeError('Original model file changed while preparing the solid snapshot')
        return SolidModelSnapshot(str(path), identity, before, file_sha256(path), directory)
    except BaseException:
        if path.exists():
            path.unlink()
        directory.rmdir()
        raise
