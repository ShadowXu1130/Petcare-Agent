import unittest

from backend.app.services.care_event_service import CareEventService
from backend.app.services.mcp_agent import MCPToolCallingAgent


class VisitSummaryFactTests(unittest.TestCase):
    def test_explicit_feeding_units_and_weight_trend_are_deterministic(self) -> None:
        events = [
            {
                "id": "feed-1",
                "event_type": "feeding",
                "occurred_at": "2026-12-01T08:00:00+08:00",
                "description": "早餐",
                "quantity": "半包",
            },
            {
                "id": "feed-2",
                "event_type": "feeding",
                "occurred_at": "2026-12-02T08:00:00+08:00",
                "description": "早餐 20g",
                "quantity": None,
            },
            {
                "id": "weight-1",
                "event_type": "weight",
                "occurred_at": "2026-12-01T09:00:00+08:00",
                "description": "体重 4.2kg",
                "quantity": None,
            },
            {
                "id": "weight-2",
                "event_type": "weight",
                "occurred_at": "2026-12-03T09:00:00+08:00",
                "description": "称重",
                "quantity": "4300g",
            },
        ]
        facts = CareEventService._deterministic_summary_facts(events)
        self.assertEqual(facts["feeding_quantity_totals"], {"pouch": 0.5, "g": 20.0})
        self.assertEqual(facts["feeding_quantity_evidence"]["pouch"], ["feed-1"])
        self.assertEqual(facts["weight_summary"]["change_kg"], 0.1)
        self.assertEqual(facts["weight_summary"]["trend"], "up")

    def test_missing_or_ambiguous_amounts_are_not_invented(self) -> None:
        facts = CareEventService._deterministic_summary_facts(
            [
                {
                    "id": "feed-1",
                    "event_type": "feeding",
                    "occurred_at": "2026-12-01T08:00:00+08:00",
                    "description": "吃了一些猫粮",
                    "quantity": "适量",
                }
            ]
        )
        self.assertEqual(facts["feeding_quantity_totals"], {})
        self.assertIsNone(facts["weight_summary"])

    def test_unsupported_model_numbers_fall_back_to_verified_summary(self) -> None:
        output = {
            "pet_name": "Mochi",
            "total_events": 2,
            "counts_by_type": {"feeding": 2},
            "feeding_quantity_totals": {"g": 20.0},
            "weight_summary": None,
            "events": [],
            "truncated": False,
        }
        answer = MCPToolCallingAgent._sanitize_care_summary_answer(
            "共 9 条记录，明确喂食 80 克。",
            [("summarize_care_events", output)],
        )
        self.assertIn("共匹配 2 条", answer)
        self.assertNotIn("80", answer)


if __name__ == "__main__":
    unittest.main()
