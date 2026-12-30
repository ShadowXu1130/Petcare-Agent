from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ReminderCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    pet_name: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=200)
    due_at: datetime
    recurrence: Literal["none", "daily", "weekly"] = "none"
    timezone: str = Field(default="UTC", min_length=1, max_length=100)

    @field_validator("due_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("due_at must include a timezone offset")
        return value

    @field_validator("timezone")
    @classmethod
    def require_valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("timezone must be a valid IANA timezone") from exc
        return value


class ReminderReschedule(BaseModel):
    due_at: datetime
    timezone: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("due_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("due_at must include a timezone offset")
        return value

    @field_validator("timezone")
    @classmethod
    def require_valid_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("timezone must be a valid IANA timezone") from exc
        return value


class ReminderRename(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=200)


def safe_delivery_error(raw_error: str) -> str:
    raw_error = raw_error.lower()
    if "no active browser push subscription" in raw_error:
        return "没有有效的浏览器推送订阅，请重新开启后台提醒。"
    if "vapid" in raw_error or "401" in raw_error or "403" in raw_error:
        return "服务器推送凭证验证失败，请检查 VAPID 配置。"
    if "404" in raw_error or "410" in raw_error or "subscription" in raw_error:
        return "浏览器推送订阅已失效，请重新开启后台提醒。"
    if "timeout" in raw_error or "connection" in raw_error or "network" in raw_error:
        return "连接推送服务失败，系统会按计划重试。"
    return "推送未成功，系统会按计划重试；也可以手动重试。"


class ReminderRead(BaseModel):
    id: str
    pet_id: str
    pet_name: str
    title: str
    due_at: datetime
    recurrence: Literal["none", "daily", "weekly"] = "none"
    timezone: str = "UTC"
    status: Literal["scheduled", "cancelled", "completed"]
    due_state: Literal["upcoming", "due", "cancelled", "completed"]
    created_at: datetime
    cancelled_at: datetime | None
    completed_at: datetime | None = None
    delivery_status: Literal["pending", "sending", "delivered", "failed"] = "pending"
    delivery_attempts: int = 0
    delivered_at: datetime | None = None
    last_delivered_at: datetime | None = None
    delivery_error: str | None = None

    @model_validator(mode="before")
    @classmethod
    def map_delivery_error(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        value = dict(value)
        raw_error = str(value.pop("last_delivery_error", "") or "").lower()
        if not value.get("delivery_error") and raw_error:
            value["delivery_error"] = safe_delivery_error(raw_error)
        return value


class ReminderDeliveryRead(BaseModel):
    id: str
    reminder_id: str
    occurrence_due_at: datetime
    attempted_at: datetime
    channel: Literal["web_push", "browser"]
    outcome: Literal["success", "failure"]
    attempt: int
    detail: str


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=512)
    auth: str = Field(min_length=1, max_length=512)


class PushSubscriptionCreate(BaseModel):
    endpoint: str = Field(min_length=1, max_length=4096)
    keys: PushSubscriptionKeys


class PushSubscriptionDelete(BaseModel):
    endpoint: str = Field(min_length=1, max_length=4096)
