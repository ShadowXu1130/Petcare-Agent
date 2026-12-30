import asyncio
import unittest

from scripts.evaluate_supervisor_routing import (
    DEFAULT_DATASET,
    evaluate_cases,
    load_cases,
)


class SupervisorRoutingEvaluationTests(unittest.TestCase):
    def test_versioned_offline_routing_contracts(self) -> None:
        report = asyncio.run(evaluate_cases(load_cases(DEFAULT_DATASET)))

        self.assertEqual(report["total"], 10)
        self.assertEqual(report["passed"], 10)
        self.assertEqual(report["accuracy"], 1.0)


if __name__ == "__main__":
    unittest.main()
