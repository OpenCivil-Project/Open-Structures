import unittest

from core.solver.solid_elements.adaptive_path import AdaptivePathController, AdaptiveStepLimit


class AdaptivePathTests(unittest.TestCase):
    def test_cutback_memory_and_growth_cap(self):
        controller = AdaptivePathController(initial_fraction=.04, maximum_fraction=.05)
        self.assertEqual(controller.propose(), .04)
        controller.rejected()
        self.assertEqual(controller.propose(), .02)
        controller.rejected()
        self.assertEqual(controller.propose(), .01)
        controller.accepted(.01, 3)
        self.assertAlmostEqual(controller.propose(), .025)
        self.assertEqual(controller.rejected_increments, [.04, .02])
        self.assertEqual(controller.accepted_increments, [.01])

    def test_difficult_convergence_shrinks_increment(self):
        controller = AdaptivePathController(initial_fraction=.04, maximum_fraction=.05)
        controller.accepted(controller.propose(), 12)
        self.assertAlmostEqual(controller.increment, .02)

    def test_exact_terminal_target_with_short_final_increment(self):
        controller = AdaptivePathController(initial_fraction=.01, maximum_fraction=.05, final=.027)
        while not controller.complete:
            controller.accepted(controller.propose(), 2)
        self.assertEqual(controller.current, .027)
        self.assertAlmostEqual(sum(controller.accepted_increments), .027)
        self.assertEqual(controller.propose(), None)

    def test_reverse_path_direction_and_minimum_limit(self):
        controller = AdaptivePathController(initial=.1, final=0., initial_fraction=.01)
        proposal = controller.propose()
        self.assertAlmostEqual(proposal, .09, places=15)
        controller.accepted(proposal, 6)
        self.assertLess(controller.propose(), .09)
        tiny = AdaptivePathController(initial_fraction=.0001, maximum_fraction=.001, minimum_fraction=.0001)
        tiny.propose()
        with self.assertRaises(AdaptiveStepLimit):
            tiny.rejected()
        self.assertEqual(tiny.current, 0.)

    def test_damage_onset_caps_next_five_accepted_increments_then_resumes(self):
        controller = AdaptivePathController(onset_limiting=True)
        controller.accepted(controller.propose(), 2, .001)
        self.assertEqual(controller.onset_remaining, 5)
        for remaining in (4, 3, 2, 1, 0):
            target = controller.propose()
            self.assertLessEqual(target-controller.current, .001000000000000002)
            controller.accepted(target, 2, .1)
            self.assertEqual(controller.onset_remaining, remaining)
        target = controller.propose()
        self.assertGreater(target-controller.current, .001)
        self.assertTrue(controller.onset_detected)

    def test_validation_and_accepted_proposal_guard(self):
        for values in ({'growth': 2.}, {'minimum_fraction': .1}, {'initial_fraction': 0.},
                       {'onset_limiting': True, 'onset_fraction': 1e-5}, {'target_iterations': True},
                       {'initial_fraction': True}, {'growth': True}):
            with self.assertRaises(ValueError):
                AdaptivePathController(**values)
        self.assertFalse(AdaptivePathController(onset_fraction=1e-5).onset_limiting)
        controller = AdaptivePathController()
        controller.propose()
        with self.assertRaises(ValueError):
            controller.accepted(.99, 2)

    def test_continuation_seed_latch_remaining_and_increment_memory(self):
        controller=AdaptivePathController(onset_limiting=True)
        controller.seed_damage(.2,{'damage_onset_detected':True,'onset_remaining':3,
                                   'next_increment':.004,'maximum_inviscid_damage':.2})
        self.assertTrue(controller.onset_detected); self.assertEqual(controller.onset_remaining,3)
        self.assertEqual(controller.increment,.004); self.assertEqual(controller.propose(),.001)
        controller.accepted(.001,2,.3); self.assertEqual(controller.onset_remaining,2)
        legacy=AdaptivePathController(onset_limiting=True); legacy.seed_damage(.2)
        self.assertTrue(legacy.onset_detected); self.assertEqual(legacy.onset_remaining,0)
        legacy.accepted(legacy.propose(),2,.3); self.assertEqual(legacy.onset_remaining,0)
