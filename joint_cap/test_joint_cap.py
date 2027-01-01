"""python -B -m unittest discover -s joint_cap -v   (needs the local snapshot)"""
import random
import unittest
from unittest import mock

import run  # also puts oracle/ on sys.path
import adapter
import compare
import oracle
from fixtures import FIXTURES


@unittest.skipUnless(compare.SNAPSHOT.exists(), "local snapshot not present")
class JointCapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        context = run.snapshot()
        context.__enter__()
        cls.addClassCleanup(context.__exit__, None, None, None)
        cls.runs = {name: run.both(problem) for name, problem in FIXTURES.items()}

    def test_joint_matches_oracle_and_is_passed(self):
        for name, (_before, (plan, results)) in self.runs.items():
            with self.subTest(name):
                self.assertEqual(plan, oracle.solve(FIXTURES[name]))
                self.assertEqual(results[plan], ("optimal", "pass"))

    def test_gate_changes_only_crashes(self):
        for name, ((_, before), (_, after)) in self.runs.items():
            for plan, (category, verdict) in before.items():
                expected = (category, "fail" if verdict == "crash" else verdict)
                self.assertEqual(after[plan], expected, (name, plan))

    def test_patches_are_undone(self):
        import evaluator
        import planner

        self.assertEqual(planner.allocate.__module__, "planner")
        self.assertEqual(evaluator.evaluate.__module__, "evaluator")

    def test_checker_still_passes_suboptimal_plans(self):
        _plan, results = self.runs["crossed_caps"][1]
        self.assertEqual(results[50, 0, 0], ("suboptimal", "pass"))

    def test_random_problems(self):
        adapter.install(mock.patch)  # binds the fallback without patching
        for family, make in run.FAMILIES.items():
            with self.subTest(family):
                tally = run.score_random(make)
                self.assertEqual(tally["joint", "exact"], run.RANDOM_CASES)
        # The crossed family must be able to tell the two allocators apart.
        self.assertGreater(tally["greedy", "short"], 0)


if __name__ == "__main__":
    unittest.main()
