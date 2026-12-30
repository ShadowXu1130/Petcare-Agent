import asyncio
import unittest

from scripts.evaluate_tool_budget import DEFAULT_DATASET, evaluate_budgets, load_cases


class ToolBudgetEvaluationTests(unittest.TestCase):
    def test_selects_smallest_budget_covering_all_versioned_task_shapes(self) -> None:
        cases = load_cases(DEFAULT_DATASET)

        report = asyncio.run(evaluate_budgets(cases, [1, 2, 3, 4], 1.0))

        self.assertEqual(report["case_count"], 50)
        self.assertEqual(report["budget_scope"], "per_specialist_read_react")
        self.assertTrue(report["workflow_handoffs_excluded"])
        self.assertTrue(report["approved_side_effects_excluded"])
        self.assertEqual(report["selected_budget"], 3)
        self.assertEqual(
            [item["pass_rate"] for item in report["summaries"]],
            [0.72, 0.88, 1.0, 1.0],
        )
        self.assertIn("email", {case["category"] for case in cases})
        self.assertIn("map", {case["category"] for case in cases})

        three_call_summary = report["summaries"][2]
        self.assertEqual(three_call_summary["category_passed"]["email"], 3)
        self.assertEqual(three_call_summary["category_passed"]["map"], 5)


if __name__ == "__main__":
    unittest.main()
