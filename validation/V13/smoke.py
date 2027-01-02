"""V13 unit checks and one native solve in E: scratch, outside the campaign."""

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from validation.V13 import common as c, models, schedule
from validation.V13.controller import Specimen
from validation.V13.receipts import known_runs
from validation.V13.results_io import RESULT_NAME, evaluate
from validation.V13.worker import trace


def load(sid):
    plan, _ = c.open_plan()
    spec, = (s for s in plan["specimens"] if s["id"] == sid)
    base = c.read(c.REPO / spec["pinned_baseline"])
    return spec, base


def full(f=.14, e=.1499):
    return dict(qualification="full balanced history", coverage=1., checked_increments=11, reference_samples=4,
                matched_samples=4, preload_checked=True, positive_weights=True, relaxed_steps=0,
                equilibrium="balanced", force_error=f, energy_error=e, receipt="test receipt")


class Contracts(unittest.TestCase):
    def test_plan_sha_is_identical_with_file_verification(self):
        _, fast = c.open_plan()
        _, verified = c.open_plan(verify_files=True)
        self.assertEqual(verified, fast)

    def test_strict_acceptance(self):
        self.assertTrue(c.passed(full()))
        for result in (full(.15), full(e=.15), dict(full(), coverage=.999), dict(full(), relaxed_steps=1),
                       dict(full(), preload_checked=False), dict(full(), checked_increments=0),
                       dict(full(), positive_weights=False), dict(full(), matched_samples=3)):
            self.assertFalse(c.passed(result))

    def test_stop_after_first_pass_on_resume(self):
        actor = object.__new__(Specimen)
        actor.done, actor.attempts = None, [full()]
        actor.finish, actor.pending = Mock(), Mock(return_value=None)
        with patch.object(models, "preflight_proposal", side_effect=AssertionError("Pass must prevent another preflight")):
            self.assertIsNone(actor.next_request(lambda: False))
        actor.finish.assert_called_once_with("first strict pass")

    def test_timeout_truth_table(self):
        self.assertEqual(c.deadline(2499)[0], 90)
        self.assertEqual(c.deadline(2500)[0], 120)
        for rung, point, total, gate in ((0, 600, 1000, 120), (1, 600, 1000, 120), (0, 599, 1000, None),
                                         (2, 999, 1000, None), (0, 600, 999, None)):
            row = dict(status="timeout", rung_timeout_seconds=90, rung=rung, receipt="first",
                       last_reported_target_by_rung={str(rung): {"target": point, "of": total}})
            retry = c.deadline(1000, [row])
            self.assertEqual(retry and retry[0], gate)
            if retry:
                self.assertEqual(retry[2], "first")
                self.assertIsNone(c.deadline(1000, [row, dict(row, rung_timeout_seconds=120)]))
        only_later = dict(status="timeout", rung_timeout_seconds=90, rung=3, receipt="earlier")
        self.assertEqual(c.deadline(2500, [only_later])[0], 120)
        self.assertIsNone(c.deadline(2500, [dict(only_later, status="scored miss")]))

    def test_progress_is_specific_to_the_timed_out_rung(self):
        c.SCRATCH.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=c.SCRATCH) as work:
            p = Path(work) / "progress.jsonl"
            p.write_text('[0,"Equilibrium recovery rung 0: Newton",0]\n'
                         '[5,"[OpenSees] Case \'Cyclic\': target 800/1000 reached",80]\n'
                         '[6,"Equilibrium recovery rung 1: Newton",0]\n'
                         '[8,"[OpenSees] Case \'Cyclic\': target 500/1000 reached",60]\n'
                         '[9,"incomplete line', encoding="utf-8")
            progress = trace(p)
        r = dict(progress, status="timeout", rung_timeout_seconds=90, receipt="p")
        self.assertEqual(progress["last_target"]["target"], 500)
        self.assertEqual(progress["last_reported_target_by_rung"]["0"]["target"], 800)
        self.assertIsNone(c.deadline(1000, [r]))

    def test_native_hash_ignores_nonemitting_changes(self):
        spec, base = load(264)
        a = models.candidate(base, spec, dict(modulus_pkg="physical", concrete="Concrete07", steel={"law": "Steel02"}))
        sig = models.preflight(a)
        same = deepcopy(a)
        c.assign_timeout(same, 120)
        same["peer_v3"]["v13"] = {"label": "other wording"}
        models.materials(same)[0]["nonlinear"]["os_params"]["xn"] = 2.3
        same_fp = models.preflight(same)
        self.assertEqual(sig["command_sha256"], same_fp["command_sha256"])
        b = models.candidate(a, spec, {"concrete07_xn": 2.0})
        self.assertNotEqual(sig["command_sha256"], models.preflight(b)["command_sha256"])
        older = known_runs(spec, sig["command_sha256"], [])
        self.assertTrue(older, "The V12 #264 physical Concrete07/Steel02 commands must be indexed")
        self.assertIsNone(c.deadline(spec["reference_samples"], older))

    def test_preflight_guards_path_and_geometry(self):
        spec, base = load(70)
        bad = deepcopy(base)
        bad["loads"][0]["fz"] += 1.
        with self.assertRaises(c.PinViolation):
            models.guard_model(bad, spec)
        bad = deepcopy(base)
        models.cyclic(bad)["opensees"]["disp_history"][0] += .001
        with self.assertRaises(c.PinViolation):
            models.guard_model(bad, spec)
        with self.assertRaises(models.Incompatible):
            models.candidate(base, spec, {"integration": models.RAD})
        model = models.candidate(base, spec, {"modulus_pkg": "physical", "concrete": "Concrete02"})
        self.assertAlmostEqual(models.materials(model)[0]["E"] / 1e9, 33.2445435)
        bad = models.candidate(model, spec, {"peak_strain": .0018})
        with self.assertRaises(models.Incompatible):
            models.preflight(bad)

    def test_bond_hinge_uses_only_flexural_length(self):
        spec, base = load(264)
        a = models.candidate(base, spec, {"modulus_pkg": "physical", "concrete": "Concrete07"})
        a = models.candidate(a, spec, {"bond": True})
        receipt = models.preflight(a)
        self.assertTrue(receipt["assumed_bond"])
        self.assertEqual(len(receipt["native_bond_interfaces"]), 1)
        _, steel = models.materials(a)
        rec, = receipt["native_integration"]
        expected = models.hinge_length(rec["shear_span_m"], steel["fy"], steel["fu"])
        self.assertAlmostEqual(rec["hinge_lengths_m"][0], expected)
        self.assertTrue(all(w > 0 for w in rec["weights_m"]))

    def test_physical_anchor_falls_back_to_a_declared_endpoint(self):
        spec, base = load(264)
        changes = dict(modulus_pkg="physical", concrete="Concrete02", steel={"law": "Steel02"})
        m, fp, actual = models.preflight_proposal(base, spec, changes, 0)
        self.assertIn(actual["core_endpoint"], (-.015, -.025, -.035))
        self.assertEqual(models.materials(m)[0]["E"], spec["physical"]["Ec_Pa"])
        self.assertEqual(fp["native_material_commands"][0][0], "Concrete02")

    def test_adaptive_mixes_distinct_dimensions(self):
        anchor = dict(full(.25, .25), model="anchor", model_sha256="sha")
        changes = ({"core_endpoint": -.008}, {"steel_R0": 15.}, {"concrete_tension": "no tension"},
                   {"integration": "Lobatto 3"}, {"core_endpoint": -.012})
        singles = [dict(settings=x, score=dict(full(.20 + i / 100, .21), receipt=x)) for i, x in enumerate(changes)]
        for i, row in enumerate(singles):
            row["score"]["receipt"] = str(i)
        q = schedule.synergies(anchor, singles)
        self.assertEqual({len(r["settings"]) for r in q}, {2, 3, 4})
        self.assertTrue(all(r["settings"].get("core_endpoint") != -.012 for r in q))


def native_smoke():
    from core.opensees_port.OS_OP import run_opensees_nonlinear_static
    spec, _ = load(70)
    prior = spec["best_prior"]
    c.checked(c.REPO / prior["model"], prior["model_sha256"])
    model = c.read(c.REPO / prior["model"])
    models.guard_model(model, spec)
    fp = models.preflight(model, enforce_strains=False)
    c.assign_timeout(model, c.DEFAULT_TIMEOUT)
    folder = Path(tempfile.mkdtemp(prefix="smoke-", dir=c.SCRATCH))
    result = folder / RESULT_NAME
    run_opensees_nonlinear_static(model, str(result), "Cyclic", lambda _msg, _pct: None)
    r, _ = evaluate(model, c.read_result(result), native=fp, seconds=c.DEFAULT_TIMEOUT)
    c.need(c.scored(r), f"#70 native smoke did not fully score: {r}")
    c.need(abs(r["force_error"] - prior["force_error"]) < 1e-9
           and abs(r["energy_error"] - prior["energy_error"]) < 1e-9, "Native smoke differs from the archived #70 score pair")
    c.write(folder / "outcome.json", r)
    print(f"Native smoke #70: {r['matched_samples']} full targets, {r['checked_increments']} checked increments, "
          f"F {r['force_error']:.4%} / E {r['energy_error']:.4%}. Evidence: {folder}", flush=True)


def run():
    c.require_runtime()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Contracts)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)
    native_smoke()
