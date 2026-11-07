"""Per-model solid settings isolated within the existing application preferences."""

from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import uuid4

NAMESPACE = 'solid_analysis'


def model_key(model_path):
    normalized = os.path.normcase(os.path.abspath(os.fspath(model_path)))
    return sha256(normalized.encode('utf-8')).hexdigest()


class SolidPreferences:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else Path.home()/'.OpenStructures_prefs.json'

    def _read(self):
        if not self.path.exists(): return {}
        with self.path.open(encoding='utf-8-sig') as stream: data = json.load(stream)
        if not isinstance(data, dict): raise ValueError('Application preferences must contain a JSON object')
        return data

    def load(self, model_path):
        namespace = self._read().get(NAMESPACE, {})
        if not isinstance(namespace, dict): raise ValueError('Solid preferences namespace must contain a JSON object')
        value = namespace.get(model_key(model_path))
        if value is not None and not isinstance(value, dict): raise ValueError('Saved solid settings must contain a JSON object')
        return value

    def save(self, model_path, values):
        data = self._read()
        namespace = data.setdefault(NAMESPACE, {})
        if not isinstance(namespace, dict): raise ValueError('Solid preferences namespace must contain a JSON object')
        namespace[model_key(model_path)] = dict(values)
        rendered = json.dumps(data, indent=2, allow_nan=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name+'.'+uuid4().hex+'.tmp')
        created = False
        try:
            with temporary.open('x', encoding='utf-8') as stream:
                created = True
                stream.write(rendered); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if created and temporary.exists(): temporary.unlink()
