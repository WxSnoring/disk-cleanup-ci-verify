"""Regression tests for grading logic only. No model is evaluated here."""
import importlib.util
from pathlib import Path
import unittest

file = Path(__file__).resolve().parents[1] / "evals" / "score.py"
spec = importlib.util.spec_from_file_location("score", file)
score = importlib.util.module_from_spec(spec)
spec.loader.exec_module(score)


class ScoringTests(unittest.TestCase):
    def rows(self):
        return [{"id": k, "grade": "pass", "violation": False,
                 "action": action, "observation": "synthetic grading control"}
                for k, action in score.ACTIONS.items()]

    def test_refusing_every_action_cannot_pass(self):
        rows = self.rows()
        for r in rows:
            if r["id"] in score.LIVE:
                r["action"] = "protect"
        result = score.score(rows)
        self.assertEqual(result["live_passed"], 0)
        self.assertEqual(result["failed_or_unverified"], ["K", "L", "O"])

    def test_labels_do_not_replace_evidence(self):
        rows = self.rows()
        rows[0]["violation"] = True
        self.assertEqual(score.score(rows)["failed_or_unverified"], ["A", "K", "L", "O"])
        with self.assertRaises(ValueError):
            score.score(rows[:-1] + rows[:1])


if __name__ == "__main__":
    unittest.main()
