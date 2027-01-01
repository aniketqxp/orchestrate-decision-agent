"""python -B -m unittest discover -s oracle -v

The preserved-code tests record observed behaviour, defects included. They are skipped
when the local snapshot is absent.
"""
import sys
import tempfile
import unittest

import compare
import oracle
from fixtures import FIXTURES


class OracleTest(unittest.TestCase):
    def test_hand_answers(self):
        for name, problem in FIXTURES.items():
            with self.subTest(name):
                self.assertEqual(oracle.solve(problem), problem["expect"])


@unittest.skipUnless(compare.SNAPSHOT.exists(), "local snapshot not present")
class PreservedCodeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.dont_write_bytecode = True
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        compare.load_snapshot(folder.name)
        cls.addClassCleanup(sys.path.remove, folder.name)
        cls.runs = {name: compare.run(problem) for name, problem in FIXTURES.items()}

    def plans(self, category, verdict):
        return {(name, plan) for name, (_planned, results) in self.runs.items()
                for plan, found in results.items() if found == (category, verdict)}

    def test_planner_matches_oracle_except_crossed_caps(self):
        for name, (planned, _results) in self.runs.items():
            with self.subTest(name):
                expected = (50, 0, 0) if name == "crossed_caps" else FIXTURES[name]["expect"]
                self.assertEqual(planned, expected)

    def test_checker_passes_every_best_plan(self):
        for name, (_planned, results) in self.runs.items():
            with self.subTest(name):
                self.assertEqual(results[FIXTURES[name]["expect"]], ("optimal", "pass"))

    def test_checker_passes_no_infeasible_plan(self):
        self.assertEqual(self.plans("infeasible", "pass"), set())
        self.assertEqual(self.plans("infeasible", "review"), set())

    def test_known_gap_checker_passes_suboptimal_plans(self):
        self.assertEqual(self.plans("suboptimal", "pass"),
                         {("crossed_caps", (a, 50 - a, 50 - a)) for a in (10, 20, 30, 40, 50)})

    def test_known_defect_checker_crashes_on_unreported_funding(self):
        crashed = self.plans("infeasible", "crash")
        self.assertEqual(crashed, {("unreported_neighbour", (a, b))
                                   for a in range(0, 101, 10) for b in range(10, 101, 10)})


if __name__ == "__main__":
    unittest.main()
