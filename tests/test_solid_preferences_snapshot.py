"""Solid persistence and immutable snapshot checks."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch
from app.dialogs.solid_preferences import SolidPreferences, model_key
from app.dialogs.solid_model_snapshot import snapshot_editable_model, file_sha256


class FakeModel:
    def __init__(self,path): self.file_path=str(path); self.editable={'load':1,'section':{'b':.2}}
    def save_to_file(self,path):
        self.file_path=str(path)  # A serializer is allowed to mutate its own copy.
        Path(path).write_text(json.dumps(self.editable),encoding='utf-8')
        self.editable['load']=999


class PreferencesSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory(); self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name); self.path=self.root/'editable model.mf'
        self.path.write_text('{"load":0}',encoding='utf-8')

    def test_preferences_isolated_per_model_preserve_unrelated_values(self):
        path=self.root/'preferences.json'; path.write_text('{"theme":"dark","recent_projects":["abc"]}')
        preferences=SolidPreferences(path); preferences.save(self.path,{'settings':{'preset':'Fast'}})
        other=self.root/'other.mf'; preferences.save(other,{'settings':{'preset':'Accurate'}})
        self.assertEqual(preferences.load(self.path)['settings']['preset'],'Fast')
        self.assertEqual(preferences.load(other)['settings']['preset'],'Accurate')
        data=json.loads(path.read_text()); self.assertEqual(data['theme'],'dark'); self.assertEqual(data['recent_projects'],['abc'])
        self.assertNotEqual(model_key(self.path),model_key(other))
        self.assertEqual(model_key(self.path),model_key(self.root/'.'/self.path.name))
        self.assertEqual(list(self.root.glob('*.tmp')),[])

    def test_permission_failure_single_attempt_and_created_only_cleanup(self):
        preferences=SolidPreferences(self.root/'preferences.json')
        with patch.object(Path,'open',side_effect=PermissionError('denied')) as opened:
            with self.assertRaises(PermissionError): preferences.save(self.path,{'settings':{}})
        opened.assert_called_once()
        with patch('app.dialogs.solid_preferences.os.replace',side_effect=PermissionError('denied')):
            with self.assertRaises(PermissionError): preferences.save(self.path,{'settings':{}})
        self.assertEqual(list(self.root.glob('*.tmp')),[])
        self.assertFalse(preferences.path.exists())

    def test_snapshot_consumes_editable_copy_with_original_identity_hash(self):
        model=FakeModel(self.path); model.editable['load']=2
        before=deepcopy(model.__dict__); original_hash=file_sha256(self.path)
        snapshot=snapshot_editable_model(model,self.root)
        self.assertEqual(model.__dict__,before); self.assertEqual(file_sha256(self.path),original_hash)
        self.assertEqual(snapshot.source_identity,str(self.path.resolve()))
        self.assertEqual(snapshot.source_sha256,original_hash)
        self.assertEqual(json.loads(Path(snapshot.path).read_text())['load'],2)
        self.assertEqual(file_sha256(snapshot.path),snapshot.source_snapshot_sha256)
        self.assertNotEqual(snapshot.source_snapshot_sha256,snapshot.source_sha256)
        snapshot.cleanup(); snapshot.cleanup(); self.assertFalse(Path(snapshot.path).exists())

    def test_failed_snapshot_cleans_its_own_file_and_directory(self):
        model=FakeModel(self.path)
        def fail(copy,path): Path(path).write_text('partial'); raise RuntimeError('serializer failed')
        with patch.object(FakeModel,'save_to_file',fail):
            with self.assertRaisesRegex(RuntimeError,'serializer failed'): snapshot_editable_model(model,self.root)
        self.assertEqual(list(self.root.glob('opencivil-solid-*')),[])

    def test_snapshot_never_replaces_process_stdout(self):
        expected=sys.stdout; observed=[]; model=FakeModel(self.path)
        original=FakeModel.save_to_file
        def save(copy,path): observed.append(sys.stdout); return original(copy,path)
        with patch.object(FakeModel,'save_to_file',save):
            snapshot=snapshot_editable_model(model,self.root)
        self.addCleanup(snapshot.cleanup)
        self.assertEqual(observed,[expected]); self.assertIs(sys.stdout,expected)

    def test_actual_structural_model_serialize_copy_preserves_original_graph(self):
        from test_solid_dialog import editable_model
        model=editable_model(); model.file_path=str(self.path)
        with redirect_stdout(StringIO()): model.save_to_file(str(self.path))
        before=file_sha256(self.path); original_path=model.file_path
        original_nodes=model.nodes; original_loads=model.loads; section=model.sections['RC']
        section.b=.25; section._calculate_properties()
        model.loads[0].fx=2.
        snapshot=snapshot_editable_model(model,self.root); self.addCleanup(snapshot.cleanup)
        consumed=json.loads(Path(snapshot.path).read_text())
        self.assertEqual(consumed['sections'][0]['b'],.25); self.assertEqual(consumed['loads'][0]['fx'],2.)
        self.assertEqual(file_sha256(self.path),before); self.assertEqual(model.file_path,original_path)
        self.assertIs(model.nodes,original_nodes); self.assertIs(model.loads,original_loads); self.assertIs(model.sections['RC'],section)
        self.assertEqual(model.loads[0].fx,2.)
