import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.v1.routes import agent as agent_route
from backend.app.core.security import get_household_id
from backend.app.db import database
from backend.app.tools.vet_clinics import (
    SearchVetClinicsTool,
    VetClinicSearchInput,
    VetSearchUnavailable,
    _open_at,
    _weekly_hours,
)


class VetClinicSearchTests(unittest.TestCase):
    def test_map_outage_only_reuses_fresh_directory_results_from_same_household(self):
        tool = SearchVetClinicsTool()
        directory = VetClinicSearchInput(region="武汉市武昌区", day="any")
        options = {"household_id": "cache-fixture-household", "idempotency_key": None}
        with (
            patch.dict("os.environ", {"PETCARE_AMAP_KEY": "fixture"}),
            patch.object(tool, "_resolve_region", return_value=("420106", {"420106"})),
            patch.object(
                tool,
                "_request",
                return_value=[
                    {
                        "name": "Fixture Clinic",
                        "adcode": "420106",
                        "business": {"opentime_today": "24小时营业"},
                    }
                ],
            ),
            patch("backend.app.tools.vet_clinics.monotonic", return_value=1),
        ):
            live = tool.execute(directory, **options)
        with (
            patch.dict("os.environ", {"PETCARE_AMAP_KEY": "fixture"}),
            patch.object(tool, "_resolve_region", side_effect=VetSearchUnavailable),
            patch("backend.app.tools.vet_clinics.monotonic", return_value=2) as clock,
        ):
            historical = tool.execute(directory, **options)
            self.assertTrue(live["is_live"])
            self.assertFalse(historical["is_live"])
            self.assertEqual(historical["checked_at"], live["checked_at"])
            self.assertEqual(
                historical["results"][0]["requested_day_status"], "unknown"
            )
            self.assertNotIn("today_hours", historical["results"][0])
            with self.assertRaises(VetSearchUnavailable):
                tool.execute(
                    directory, household_id="different-household", idempotency_key=None
                )
            with self.assertRaises(VetSearchUnavailable):
                tool.execute(
                    directory.model_copy(update={"day": "open_now"}), **options
                )
            clock.return_value = 1000
            with self.assertRaises(VetSearchUnavailable):
                tool.execute(directory, **options)

    def test_hours_are_expanded_and_unknown_days_are_omitted(self):
        hours = _weekly_hours("周一至周五 09:00-21:00；周六 09:00-12:00 14:00-18:00")
        self.assertEqual(hours["friday"], "09:00-21:00")
        self.assertEqual(hours["saturday"], "09:00-12:00 14:00-18:00")
        self.assertNotIn("sunday", hours)
        self.assertEqual(_weekly_hours("周一至周日 09:00-21:00（节假日除外）"), {})
        self.assertEqual(_weekly_hours("周日 休息"), {"sunday": "休息"})
        self.assertFalse(_open_at(hours["saturday"], 13 * 60))
        self.assertFalse(_open_at(hours["friday"], 21 * 60))
        self.assertTrue(_open_at("22:00-02:00", 23 * 60))
        self.assertTrue(_open_at("24小时营业", 0))
        self.assertTrue(_open_at("22:00-02:00", 60, previous_day=True))
        self.assertFalse(_open_at("22:00-02:00", 120, previous_day=True))

    def test_open_now_filters_out_closed_unknown_and_wrong_district(self):
        tool = SearchVetClinicsTool()
        pois = [
            {"name": name, "adcode": code, "business": business}
            for name, code, business in [
                ("open", "420106", {"opentime_today": "24小时营业"}),
                (
                    "closed",
                    "420106",
                    {"opentime_today": "休息", "opentime_week": "每天 24小时"},
                ),
                ("unknown", "420106", {"opentime_today": "预约开放"}),
                ("wrong district", "110102", {"opentime_today": "24小时营业"}),
            ]
        ]
        with (
            patch.dict("os.environ", {"PETCARE_AMAP_KEY": "fixture"}),
            patch.object(tool, "_resolve_region", return_value=("420106", {"420106"})),
            patch.object(tool, "_request", return_value=pois),
            patch("backend.app.tools.vet_clinics.datetime") as clock,
        ):
            clock.now.return_value = datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)
            result = tool.execute(
                VetClinicSearchInput(region="武汉市武昌区", day="open_now"),
                household_id="default",
                idempotency_key=None,
            )
        self.assertEqual(result["today_weekday"], "wednesday")
        self.assertEqual([row["name"] for row in result["results"]], ["open"])
        self.assertEqual(result["results"][0]["requested_day_status"], "yes")
        self.assertEqual(result["results"][0]["field_sources"]["name"], "amap.poi.name")

    def test_unknown_hours_are_reported_as_unknown_not_closed(self):
        tool = SearchVetClinicsTool()
        with (
            patch.dict("os.environ", {"PETCARE_AMAP_KEY": "fixture"}),
            patch.object(tool, "_resolve_region", return_value=("420106", {"420106"})),
            patch.object(
                tool,
                "_request",
                return_value=[
                    {
                        "id": "B001",
                        "name": "部分营业时间",
                        "adcode": "420106",
                        "business": {"opentime_week": "周一 09:00-21:00"},
                    }
                ],
            ),
        ):
            result = tool.execute(
                VetClinicSearchInput(region="武汉市武昌区", day="sunday"),
                household_id="default",
                idempotency_key=None,
            )
        clinic = result["results"][0]
        self.assertEqual(clinic["poi_id"], "B001")
        self.assertEqual(clinic["requested_day_status"], "unknown")
        self.assertFalse(clinic["requested_day_reported_open"])
        self.assertEqual(
            clinic["field_sources"]["hours"], "amap.poi.business.opentime_week"
        )

    def test_output_guard_rejects_non_amap_links(self):
        with self.assertRaisesRegex(VetSearchUnavailable, "非高德链接"):
            SearchVetClinicsTool._validate_grounded_output(
                {
                    "source": "高德地图",
                    "results": [
                        {
                            "name": "伪造地点",
                            "requested_day_status": "unknown",
                            "url": "https://example.com/fake",
                            "field_sources": {"name": "amap.poi.name"},
                        }
                    ],
                }
            )

    def test_ambiguous_region_requires_city(self):
        fixture = {
            "districts": [
                {"name": "朝阳区", "adcode": "110105"},
                {"name": "朝阳区", "adcode": "220104"},
            ]
        }
        with patch.object(SearchVetClinicsTool, "_request_data", return_value=fixture):
            with self.assertRaisesRegex(ValueError, "无法确认地区"):
                SearchVetClinicsTool._resolve_region("朝阳区", "fixture")

    def test_municipal_region_resolves_districts_below_intermediate_city_node(self):
        fixture = {
            "districts": [
                {
                    "name": "上海市",
                    "adcode": "310000",
                    "level": "province",
                    "districts": [
                        {
                            "name": "市辖区",
                            "adcode": "310100",
                            "level": "city",
                            "districts": [
                                {
                                    "name": "浦东新区",
                                    "adcode": "310115",
                                    "level": "district",
                                },
                                {
                                    "name": "静安区",
                                    "adcode": "310106",
                                    "level": "district",
                                },
                            ],
                        }
                    ],
                }
            ],
        }
        with patch.object(SearchVetClinicsTool, "_request_data", return_value=fixture):
            self.assertEqual(
                SearchVetClinicsTool._resolve_region("上海市", "fixture"),
                ("310000", {"310000", "310100", "310115", "310106"}),
            )
            self.assertEqual(
                SearchVetClinicsTool._resolve_region("上海市浦东新区", "fixture"),
                ("310115", {"310115"}),
            )

    def test_ranking_only_uses_relevant_species_service_metadata(self):
        tool = SearchVetClinicsTool()
        pois = [
            {"name": "猫科诊室", "adcode": "420106"},
            {"name": "预约诊所", "adcode": "420106", "tag": "不接诊猫科"},
            {"name": "社区诊所", "adcode": "420106", "business": {"tag": "猫咪接诊"}},
        ]
        with (
            patch.dict("os.environ", {"PETCARE_AMAP_KEY": "fixture"}),
            patch.object(tool, "_resolve_region", return_value=("420106", {"420106"})),
            patch.object(tool, "_request", return_value=pois),
        ):
            result = tool.execute(
                VetClinicSearchInput(region="武汉市武昌区", day="any", species="cat"),
                household_id="default",
                idempotency_key=None,
            )
        self.assertEqual(result["species"], "cat")
        self.assertEqual(
            [(row["name"], row["service_evidence"]) for row in result["results"]],
            [("社区诊所", "猫咪接诊"), ("猫科诊室", None), ("预约诊所", None)],
        )

    def test_map_search_persists_context_for_the_same_household_and_turn(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(database, "DATABASE_PATH", root / "test.db"))
        self.enterContext(patch.object(database, "DATA_DIRECTORY", root))
        database.initialize_database()
        app = FastAPI()
        app.include_router(agent_route.router)
        household = "default"
        app.dependency_overrides[get_household_id] = lambda: household
        client = TestClient(app)
        search = "/vet-clinics/search"
        context = "/vet-clinics/context"
        parent_turn_id = "a" * 32
        agent_route.save_chat_history(
            parent_turn_id, household, "Mochi最近怎么样？", {"reply": "护理记录"}
        )
        with (
            patch.object(
                agent_route.PetService,
                "list",
                return_value=[{"id": "mochi", "name": "Mochi", "species": "cat"}],
            ),
            patch.object(
                agent_route.action_service.tool_registry,
                "execute",
                return_value={"results": []},
            ) as execute,
        ):
            response = client.post(
                search,
                json={
                    "message": "找附近的诊所",
                    "region": "武汉市武昌区",
                    "pet_id": "mochi",
                    "parent_turn_id": parent_turn_id,
                },
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(execute.call_args.args[1]["species"], "cat")
            payload = {
                "message": "找附近的宠物店",
                "parent_turn_id": response.json()["conversation_id"],
            }
            data = client.post(context, json=payload).json()
            self.assertEqual(data["turns"][0]["map_query"]["pet_id"], "mochi")
            self.assertEqual(data["turns"][0]["map_query"]["region"], "武汉市武昌区")
            self.assertEqual(data["turns"][1]["message"], "Mochi最近怎么样？")
            self.assertEqual(
                client.post(context, json={"message": "新会话"}).json()["turns"], []
            )
            household = "other-household"
            self.assertEqual(client.post(context, json=payload).status_code, 404)
