"""Result metadata reuse must not change UI availability or retain result histories."""
import gc
import json
import os
from pathlib import Path
import tempfile
import unittest
import weakref

from app.analysis_result_cache import ResultMetadataCache


class WeakDict(dict):
    pass


class WeakList(list):
    pass


class ResultMetadataCacheTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "example_results.json"
        self.reads = []

        def read(path):
            self.reads.append(path)
            with open(path, "r") as stream:
                return json.load(stream)

        self.cache = ResultMetadataCache(read)

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_seed_preserves_legacy_defaults_without_reparsing(self):
        data = {"status": "SUCCESS", "info": {"type": "Linear Static"},
                "mode_shapes": {"Mode 1": {"1": [0.0]}}}
        self.write(data)
        meta = self.cache.seed(self.path, data)
        self.assertEqual(meta, {"status": "SUCCESS", "type": "Linear Static", "modes": ["Mode 1"],
                               "has_rsa": False, "geom": "None", "multistep": False, "engine": "",
                               "case_name": "", "results_saved_multiple": False, "state_count": 0,
                               "failed_steps": [], "error": {}})
        self.assertEqual(self.cache.get(self.path), meta)
        self.assertEqual(self.reads, [])

    def test_capability_and_failure_metadata_are_copied(self):
        data = {"status": "SUCCESS", "info": {"type": "Nonlinear Static", "engine": "opensees",
                "case_name": "Cyclic", "geom_nonlin": "P-Delta", "results_saved_multiple": True,
                "failed_steps": [{"step": 2, "error": 0.02}]}, "saved_states": [{}, {}],
                "rsa_info": None, "error": {"title": "Partial", "details": ["old"]}}
        self.write(data)
        self.cache.seed(self.path, data)
        data["info"]["failed_steps"][0]["step"] = 9
        data["error"]["details"].append("changed")
        meta = self.cache.get(self.path)
        self.assertEqual(meta["state_count"], 2)
        self.assertTrue(meta["multistep"] and meta["results_saved_multiple"] and meta["has_rsa"])
        self.assertEqual(meta["engine"], "opensees")
        self.assertEqual(meta["case_name"], "Cyclic")
        self.assertEqual(meta["geom"], "P-Delta")
        self.assertEqual(meta["failed_steps"], [{"step": 2, "error": 0.02}])
        self.assertEqual(meta["error"]["details"], ["old"])
        meta["modes"].append("polluted")
        meta["failed_steps"][0]["step"] = 99
        self.assertEqual(self.cache.get(self.path)["modes"], [])
        self.assertEqual(self.cache.get(self.path)["failed_steps"][0]["step"], 2)

    def test_aliases_reuse_one_read(self):
        self.write({"status": "SUCCESS"})
        first = self.cache.get(self.path)
        alias = self.path.parent / ".." / self.path.parent.name / self.path.name
        self.assertEqual(self.cache.get(alias), first)
        self.assertEqual(len(self.reads), 1)

    def test_replacement_and_timestamp_change_invalidate(self):
        self.write({"status": "SUCCESS"})
        self.assertEqual(self.cache.get(self.path)["status"], "SUCCESS")
        replacement = self.path.with_suffix(".new")
        replacement.write_text(json.dumps({"status": "FAILED", "error": {"title": "Bad"}}), encoding="utf-8")
        os.replace(replacement, self.path)
        self.assertEqual(self.cache.get(self.path)["status"], "FAILED")
        self.assertEqual(len(self.reads), 2)
        stat = self.path.stat()
        os.utime(self.path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        self.cache.get(self.path)
        self.assertEqual(len(self.reads), 3)

    def test_missing_and_corrupt_results_are_retried(self):
        self.write({"status": "SUCCESS"})
        self.cache.get(self.path)
        self.path.unlink()
        self.assertIsNone(self.cache.get(self.path))
        self.path.write_text("{broken", encoding="utf-8")
        self.assertIsNone(self.cache.get(self.path))
        self.write({"status": "FAILED"})
        self.assertEqual(self.cache.get(self.path)["status"], "FAILED")
        self.assertEqual(len(self.reads), 3)

    def test_malformed_metadata_skips_without_poisoning_cache(self):
        for data in ([], {"info": "bad"}, {"mode_shapes": [1]}, {"saved_states": "bad"}):
            with self.subTest(data=data):
                self.write(data)
                self.assertIsNone(self.cache.get(self.path))
                self.assertIsNone(self.cache.seed(self.path, data))
        self.write({"info": None, "saved_states": None, "mode_shapes": None})
        self.assertEqual(self.cache.get(self.path)["state_count"], 0)

    def test_loading_returns_full_data_but_cache_retains_no_history(self):
        states = WeakList([{"displacements": {"1": [1.0]}}])
        data = WeakDict(status="SUCCESS", saved_states=states)
        self.write(data)
        data_ref, states_ref = weakref.ref(data), weakref.ref(states)
        self.cache.seed(self.path, data)
        del data, states
        gc.collect()
        self.assertIsNone(data_ref())
        self.assertIsNone(states_ref())
        loaded = self.cache.load(self.path)
        self.assertEqual(loaded["saved_states"][0]["displacements"], {"1": [1.0]})
        self.assertEqual(self.cache.get(self.path)["state_count"], 1)
        self.assertEqual(len(self.reads), 1)

    def test_load_errors_propagate_and_clear_previous_metadata(self):
        self.write({"status": "SUCCESS"})
        self.cache.get(self.path)
        self.path.write_text("broken", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.cache.load(self.path)
        self.assertIsNone(self.cache.get(self.path))
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.cache.load(self.path)

    def test_clear_forgets_entries(self):
        self.write({"status": "SUCCESS"})
        self.cache.get(self.path)
        self.cache.clear()
        self.cache.get(self.path)
        self.assertEqual(len(self.reads), 2)

    def test_change_during_read_is_not_cached(self):
        self.write({"status": "SUCCESS"})
        reads = []

        def replace_during_read(path):
            with open(path, "r") as stream:
                data = json.load(stream)
            reads.append(path)
            if len(reads) == 1:
                self.write({"status": "FAILED", "error": {"title": "replacement"}})
            return data

        cache = ResultMetadataCache(replace_during_read)
        self.assertEqual(cache.get(self.path)["status"], "SUCCESS")
        self.assertEqual(cache.get(self.path)["status"], "FAILED")
        self.assertEqual(len(reads), 2)


if __name__ == "__main__":
    unittest.main()
