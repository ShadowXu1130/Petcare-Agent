"""Read-only clinic search backed by Amap POI data."""

from collections import OrderedDict
from copy import deepcopy
import os
import re
from datetime import datetime, timezone
from random import random
from threading import Lock
from time import monotonic, sleep
from typing import Any, Literal
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from backend.app.core.outbound import bounded_json, endpoint_url
from backend.app.core.resilience import (
    is_transient_dependency_error,
    retry_after_seconds,
)
from backend.app.observability.traffic import dependency_attempt
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field


class VetSearchUnavailable(Exception):
    """Amap search is not configured or could not return results."""


WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
ClinicDay = Literal[
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
    "weekend",
    "today",
    "open_now",
    "any",
]


class VetClinicSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    region: str = Field(min_length=2, max_length=60)
    landmark: str | None = Field(default=None, min_length=2, max_length=100)
    day: ClinicDay = "weekend"
    require_phone: bool = False
    category: Literal["clinic", "pet_shop"] = "clinic"
    species: Literal["cat", "dog"] | None = None
    shop_need: Literal["food", "supplies", "grooming"] | None = None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _landmark_name(value: Any) -> str:
    return re.sub(r"[()（）\s]", "", _text(value)).casefold()


def _district_children(area: dict) -> list[dict]:
    children = area.get("districts")
    return (
        [child for child in children if isinstance(child, dict)]
        if isinstance(children, list)
        else []
    )


def _weekly_hours(hours: str) -> dict[str, str]:
    """Expand clearly stated Amap schedules without guessing missing days."""
    hours = hours.replace("星期", "周").replace("礼拜", "周").replace("周天", "周日")
    time_range = r"\d{1,2}:\d{2}\s*[-–—~至]\s*\d{1,2}:\d{2}"
    windows = rf"(?:{time_range}(?:[、,，\s]+{time_range})*|24\s*小时(?:营业)?|全天(?:营业)?|休息|不营业)"
    whole_week = {"每天", "每日"}
    output: dict[str, str] = {}
    conflicting_days = set()
    for clause in re.split(r"[；;\n]|[，,](?=\s*(?:周|每天|每日))", hours):
        clause = clause.strip()
        if re.fullmatch(r"24\s*小时营业|全天营业", clause):
            selector, value = "每天", clause
        else:
            match = re.fullmatch(
                rf"(每天|每日|周末|周[一二三四五六日](?:\s*[-–—~至到]\s*周?[一二三四五六日])?)\s*[:：]?\s*({windows})",
                clause,
            )
            if not match:
                continue
            selector, value = match.groups()
        if selector in whole_week:
            days = WEEKDAYS
        elif selector == "周末":
            days = WEEKDAYS[-2:]
        else:
            first, last = (
                ("一二三四五六日".index(ch)) for ch in (selector[1], selector[-1])
            )
            days = (
                WEEKDAYS[first : last + 1]
                if first <= last
                else WEEKDAYS[first:] + WEEKDAYS[: last + 1]
            )
        for day in days:
            if day in output and output[day] != value:
                conflicting_days.add(day)
            output[day] = value
    return {day: hours for day, hours in output.items() if day not in conflicting_days}


def _open_at(hours: str, minute: int, *, previous_day: bool = False) -> bool:
    if re.fullmatch(r"24\s*小时(?:营业)?|全天(?:营业)?", hours):
        return not previous_day
    for h1, m1, h2, m2 in re.findall(
        r"(\d{1,2}):(\d{2})\s*[-–—~至]\s*(\d{1,2}):(\d{2})", hours
    ):
        h1, m1, h2, m2 = map(int, (h1, m1, h2, m2))
        if h1 > 23 or m1 > 59 or h2 > 24 or m2 > 59 or (h2 == 24 and m2 != 0):
            continue
        start, end = h1 * 60 + m1, h2 * 60 + m2
        if previous_day:
            if end < start and minute < end:
                return True
        elif start <= minute < end or (end < start and minute >= start):
            return True
    return False


def _service_evidence(
    poi: dict, species: str | None, category: str, need: str | None
) -> str | None:
    if not species:
        return None
    animal = "猫" if species == "cat" else "狗|犬"
    if category == "clinic":
        service = "科|专科|门诊|诊疗|接诊|诊室"
    else:
        service = {
            "food": "粮|罐头|食品",
            "supplies": "用品|砂|玩具",
            "grooming": "洗护|洗澡|美容",
        }.get(need, "粮|罐头|用品|洗护|洗澡|美容")
    business = poi.get("business")
    business = business if isinstance(business, dict) else {}
    for value in (poi.get("type"), poi.get("tag"), business.get("tag")):
        for clause in re.split(r"[;；|，,]", _text(value)):
            if re.search(r"不|仅|暂停|除外|限制|拒绝", clause):
                continue
            match = re.search(rf"(?:{animal})(?:咪|科)?(?:{service})", clause)
            if match:
                return match.group()
    return None


class SearchVetClinicsTool:
    name = "search_vet_clinics"
    description = "Search mainland China veterinary clinics or pet shops by city or district and optional landmark. Returns Amap links and reported opening hours."
    input_model = VetClinicSearchInput
    _cache: OrderedDict[tuple[str, str], tuple[float, dict[str, Any]]] = OrderedDict()
    _cache_lock = Lock()
    _cache_ttl_seconds = 900
    _cache_max_entries = 128

    @staticmethod
    def _request_data(path: str, key: str, params: dict) -> dict:
        query = urlencode({"key": key, **params})
        for attempt in range(2):
            try:
                with dependency_attempt("amap"):
                    data = bounded_json(
                        endpoint_url(
                            f"https://restapi.amap.com/{path}?{query}",
                            host="restapi.amap.com",
                        ),
                        timeout=4,
                    )
                break
            except (URLError, OSError, ValueError) as exc:
                delay = max(0.05 * random(), retry_after_seconds(exc))
                if attempt or not is_transient_dependency_error(exc) or delay > 1.0:
                    raise VetSearchUnavailable(
                        "暂时无法查询高德地图，请稍后再试。"
                    ) from None
                sleep(delay)
        if not isinstance(data, dict) or data.get("status") != "1":
            raise VetSearchUnavailable(
                "高德地图查询失败，请检查 Web 服务 Key 或调用额度。"
            )
        return data

    @classmethod
    def _request(cls, path: str, key: str, params: dict) -> list[dict]:
        data = cls._request_data(f"v5/place/{path}", key, params)
        if not isinstance(data.get("pois"), list):
            raise VetSearchUnavailable("高德地图没有返回有效的地点列表。")
        return [poi for poi in data["pois"] if isinstance(poi, dict)]

    @classmethod
    def _resolve_region(cls, region: str, key: str) -> tuple[str, set[str]]:
        region = region.removeprefix("在").strip()
        city, separator, district = region.partition("市")
        lookup = city + separator if separator and district else region
        data = cls._request_data(
            "v3/config/district", key, {"keywords": lookup, "subdistrict": 2}
        )
        districts = data.get("districts")
        if not isinstance(districts, list):
            raise VetSearchUnavailable("高德地图没有返回有效的行政区列表。")
        matches = [
            item
            for item in districts
            if isinstance(item, dict)
            and (
                item.get("name") == lookup
                or item.get("adcode") == lookup
                or _text(item.get("name")).removesuffix("市") == lookup
            )
        ]
        if len(matches) != 1:
            raise ValueError(
                "无法确认地区，请填写完整城市名、城市加区县或六位行政区编码。"
            )
        area = matches[0]
        children = _district_children(area)
        # Amap nests municipal districts below an intermediate city node
        # such as 上海市 / 市辖区 / 浦东新区.
        descendants = [
            *children,
            *(child for parent in children for child in _district_children(parent)),
        ]
        if separator and district:
            matches = [item for item in descendants if item.get("name") == district]
            if len(matches) != 1:
                raise ValueError("找不到该城市下的区县，请核对地区名称。")
            area = matches[0]
        code = _text(area.get("adcode"))
        accepted = {code}
        if area.get("level") in {"city", "province"}:
            if area.get("level") == "province" and area.get("name") not in {
                "北京市",
                "上海市",
                "天津市",
                "重庆市",
            }:
                raise ValueError("请将搜索范围缩小到城市或区县。")
            accepted.update(_text(child.get("adcode")) for child in descendants)
        if not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("无法确认地区的行政区编码。")
        return code, accepted - {""}

    def execute(
        self,
        payload: VetClinicSearchInput,
        *,
        household_id: str,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        key = os.getenv("PETCARE_AMAP_KEY", "").strip()
        if not key:
            raise VetSearchUnavailable("尚未配置高德地图查询。")
        if payload.region in {"附近", "周边", "中国", "全国", "国内", "中国大陆"}:
            raise ValueError("请提供具体城市或区县。")

        # Serve only a previous place search with the exact same household and
        # criteria. Schedule-sensitive queries always need fresh data.
        cache_key = (household_id, payload.model_dump_json())
        try:
            output = self._search(payload, key)
        except VetSearchUnavailable:
            if payload.day == "any":
                with self._cache_lock:
                    cached = self._cache.get(cache_key)
                    if cached and monotonic() - cached[0] < self._cache_ttl_seconds:
                        self._cache.move_to_end(cache_key)
                        return deepcopy(cached[1])
                    self._cache.pop(cache_key, None)
            raise
        if payload.day == "any" and not output["results"]:
            with self._cache_lock:
                self._cache.pop(cache_key, None)
        if payload.day == "any" and output["results"]:
            historical = {**deepcopy(output), "is_live": False}
            historical.pop("today_weekday", None)
            for item in historical["results"]:
                for field in ("hours", "today_hours", "weekly_hours", "field_sources"):
                    item.pop(field, None)
                item["requested_day_reported_open"] = False
                item["requested_day_status"] = "unknown"
            with self._cache_lock:
                self._cache[cache_key] = (monotonic(), historical)
                self._cache.move_to_end(cache_key)
                if len(self._cache) > self._cache_max_entries:
                    self._cache.popitem(last=False)
        return output

    def _search(self, payload: VetClinicSearchInput, key: str) -> dict[str, Any]:
        code, accepted_codes = self._resolve_region(payload.region, key)
        params = {
            "region": code,
            "city_limit": "true",
            "keywords": (
                {
                    "food": "宠物食品",
                    "supplies": "宠物用品",
                    "grooming": "宠物洗护",
                }.get(payload.shop_need, "宠物店")
                if payload.category == "pet_shop"
                else "宠物医院"
            ),
            "show_fields": "business",
            "page_size": 25,
        }
        path = "text"
        if payload.landmark:
            landmark_name = _landmark_name(payload.landmark)
            station_name = landmark_name.removesuffix("地铁站")
            keywords = (
                station_name if station_name != landmark_name else payload.landmark
            )
            matches = [
                poi
                for poi in self._request(
                    "text", key, {**params, "keywords": keywords, "page_size": 15}
                )
                if _text(poi.get("adcode")) in accepted_codes
            ]
            exact = [
                poi
                for poi in matches
                if _landmark_name(poi.get("name")) == landmark_name
                or (
                    station_name != landmark_name
                    and _landmark_name(poi.get("name")) == station_name
                    and "地铁站" in _text(poi.get("type"))
                    and "出入口" not in _text(poi.get("type"))
                )
            ]
            candidates = exact or (matches if station_name == landmark_name else [])
            locations = {_text(p.get("location")) for p in candidates} - {""}
            if len(locations) != 1:
                raise ValueError("地标无法唯一定位，请补充更准确的地标或只按地区查询。")
            center = locations.pop()
            if not re.fullmatch(r"-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?", center):
                raise ValueError("地标没有可用坐标，请只按地区查询。")
            path = "around"
            params.update(location=center, radius=5000, sortrule="distance")
        pois = self._request(path, key, params)
        checked_at = datetime.now(timezone.utc)
        local_time = checked_at.astimezone(ZoneInfo("Asia/Shanghai"))
        today_weekday = WEEKDAYS[local_time.weekday()]
        results = []
        for poi in pois:
            if _text(poi.get("adcode")) not in accepted_codes:
                continue
            name = _text(poi.get("name"))
            if not name:
                continue
            business = poi.get("business")
            business = business if isinstance(business, dict) else {}
            phone = _text(business.get("tel"))
            if payload.require_phone and not phone:
                continue
            hours = _text(business.get("opentime_week"))
            weekly_hours = _weekly_hours(hours)
            open_days = {
                day
                for day, hours in weekly_hours.items()
                if hours not in {"休息", "不营业"}
            }
            today_hours = _text(business.get("opentime_today"))
            closed = {"休息", "不营业"}
            day_status: Literal["yes", "no", "unknown"] = "unknown"
            if payload.day in {"today", "open_now"}:
                schedule = (
                    _weekly_hours(f"每天 {today_hours}").get(today_weekday)
                    if today_hours
                    else weekly_hours.get(today_weekday)
                )
                if schedule:
                    day_status = "no" if schedule in closed else "yes"
            elif payload.day == "weekend":
                if open_days.intersection(WEEKDAYS[-2:]):
                    day_status = "yes"
                elif all(weekly_hours.get(day) in closed for day in WEEKDAYS[-2:]):
                    day_status = "no"
            elif payload.day in weekly_hours:
                day_status = "yes" if payload.day in open_days else "no"
            if payload.day == "open_now":
                minute = local_time.hour * 60 + local_time.minute
                previous_weekday = WEEKDAYS[(local_time.weekday() - 1) % 7]
                overnight = (
                    not today_hours
                    and schedule not in {"休息", "不营业"}
                    and _open_at(
                        weekly_hours.get(previous_weekday, ""),
                        minute,
                        previous_day=True,
                    )
                )
                if not overnight and not _open_at(schedule or "", minute):
                    continue
                day_status = "yes"
            link = "https://uri.amap.com/search?" + urlencode(
                {
                    "keyword": name + " " + _text(poi.get("address")),
                    "city": _text(poi.get("citycode")) or payload.region,
                    "src": "PetCare",
                    "callnative": 0,
                }
            )
            results.append(
                {
                    "poi_id": _text(poi.get("id")) or None,
                    "name": name,
                    "address": " ".join(
                        filter(
                            None,
                            (
                                _text(poi.get(k))
                                for k in ("cityname", "adname", "address")
                            ),
                        )
                    ),
                    "phone": phone,
                    "hours": hours,
                    "weekly_hours": weekly_hours,
                    "today_hours": today_hours,
                    "distance_m": _text(poi.get("distance"))
                    if payload.landmark
                    else "",
                    # Retained for older clients. Unknown is never presented as open.
                    "requested_day_reported_open": day_status == "yes",
                    "requested_day_status": day_status,
                    "service_evidence": _service_evidence(
                        poi, payload.species, payload.category, payload.shop_need
                    ),
                    "url": link,
                    "field_sources": {
                        "poi_id": "amap.poi.id" if _text(poi.get("id")) else "unknown",
                        "name": "amap.poi.name",
                        "address": "amap.poi.address",
                        "phone": "amap.poi.business.tel" if phone else "unknown",
                        "hours": "amap.poi.business.opentime_week"
                        if hours
                        else "unknown",
                        "today_hours": "amap.poi.business.opentime_today"
                        if today_hours
                        else "unknown",
                        "distance_m": "amap.poi.distance"
                        if payload.landmark and _text(poi.get("distance"))
                        else "unknown",
                        "service_evidence": "amap.poi.type_or_tag"
                        if _service_evidence(
                            poi, payload.species, payload.category, payload.shop_need
                        )
                        else "unknown",
                    },
                }
            )
        results.sort(
            key=lambda item: (
                payload.day != "any" and not item["requested_day_reported_open"],
                not item["service_evidence"],
            )
        )
        output = {
            "source": "高德地图",
            "is_live": True,
            "checked_at": checked_at.isoformat(),
            "today_weekday": today_weekday,
            "day": payload.day,
            "category": payload.category,
            "species": payload.species,
            "results": results[:10],
        }
        self._validate_grounded_output(output)
        return output

    @staticmethod
    def _validate_grounded_output(output: dict[str, Any]) -> None:
        """Reject malformed or ungrounded POI output before it reaches the UI/model."""
        if output.get("source") != "高德地图":
            raise VetSearchUnavailable("地图结果缺少可信来源。")
        for item in output.get("results", []):
            if not item.get("name") or item.get("requested_day_status") not in {
                "yes",
                "no",
                "unknown",
            }:
                raise VetSearchUnavailable("地图结果字段不完整。")
            parsed = urlsplit(item.get("url", ""))
            if parsed.scheme != "https" or parsed.netloc != "uri.amap.com":
                raise VetSearchUnavailable("地图结果包含非高德链接。")
            sources = item.get("field_sources")
            if not isinstance(sources, dict) or any(
                value != "unknown" and not str(value).startswith("amap.")
                for value in sources.values()
            ):
                raise VetSearchUnavailable("地图结果字段来源无效。")

    @staticmethod
    def audit_output(output: dict[str, Any]) -> dict[str, Any]:
        return {"result_count": len(output["results"])}
