import unittest

from scripts.evaluate_agent import compare_live_reports


class AgentReleaseComparisonTests(unittest.TestCase):
    def test_identifies_failed_and_skipped_baseline_passes(self):
        baseline = {
            "mode": "live",
            "dataset_sha256": "same-dataset",
            "request_timeout_seconds": 60,
            "results": [
                {"id": "history", "status": "passed"},
                {"id": "knowledge", "status": "passed"},
                {"id": "clarification", "status": "failed"},
            ],
        }
        candidate = {
            **baseline,
            "results": [
                {"id": "history", "status": "skipped"},
                {"id": "knowledge", "status": "failed"},
                {"id": "clarification", "status": "passed"},
            ],
        }
        comparison = compare_live_reports(baseline, candidate)
        self.assertEqual(comparison["regressions"], ["history", "knowledge"])
        self.assertEqual(comparison["new_passes"], ["clarification"])
        with self.assertRaisesRegex(ValueError, "same dataset"):
            compare_live_reports(baseline, {**candidate, "dataset_sha256": "different"})
