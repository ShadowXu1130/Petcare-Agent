from decimal import Decimal
import hashlib
import json
import unittest

from scripts.evaluate_release_cost import COST_SERVICES, evaluate


class ReleaseCostEvaluationTests(unittest.TestCase):
    def test_release_uses_allocated_cost_for_every_stage_and_counts_all_cases(self):
        report = json.dumps(
            {
                "planned": 2,
                "latency": {"successful_response": {"p95_ms": 450}},
                "results": [
                    {"id": 1, "status": "passed", "checks": {"only_read_tools": True}},
                    {"id": 2, "status": "failed", "checks": {"only_read_tools": True}},
                ],
            }
        ).encode()
        limits = (Decimal("0.5"), Decimal("500"), Decimal("0.05"))
        ledger = {
            "report_sha256": hashlib.sha256(report).hexdigest(),
            "services": {
                service: {"amount_usd": "0.01", "basis": "isolated cost fixture"}
                for service in COST_SERVICES
            },
        }
        result = evaluate(report, ledger, limits)
        self.assertTrue(result["release_ready"])
        self.assertEqual(result["cost_per_success_usd"], "0.05")
        self.assertEqual(result["success_rate"], 0.5)
        del ledger["services"]["embedding"]
        incomplete = evaluate(report, ledger, limits)
        self.assertFalse(incomplete["release_ready"])
        self.assertIsNone(incomplete["cost_per_success_usd"])
        self.assertEqual(incomplete["missing_costs"], ["embedding"])
        ledger["report_sha256"] = "another-run"
        with self.assertRaisesRegex(ValueError, "exact benchmark report"):
            evaluate(report, ledger, limits)
