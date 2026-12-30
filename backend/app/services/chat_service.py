import re
from datetime import datetime

from pydantic import ValidationError

from backend.app.agent.nodes.event_extractor import (
    EventExtractor,
    ExtractionProviderError,
    RuleBasedEventExtractor,
)
from backend.app.db.database import repository_transaction
from backend.app.db.repositories.conversation_repository import (
    ConversationHouseholdConflict,
    ConversationRepository,
)
from backend.app.schemas.care_event import CareEventCreate
from backend.app.services.care_event_service import CareEventService
from backend.app.services.pet_service import PetNotFound, PetService
from backend.app.tools.registry import ToolExecutionContext, ToolRegistry


class ChatService:
    MAX_CLARIFICATION_ROUNDS = 4
    _CLARIFICATION_COUNT = "_clarification_rounds"
    REQUIRED_FIELDS = ("pet_name", "event_type", "occurred_at", "description")
    FIELD_LABELS = {
        "pet_name": "宠物名字",
        "event_type": "护理事件类型",
        "occurred_at": "带时区的发生时间（如 2026-12-07T17:00:00+08:00）",
        "description": "事件描述",
    }
    _description_prefix = re.compile(
        r"^(?:请)?(?:帮(?:我)?\s*)?(?:(?:给)?[\w\u4e00-\u9fff-]{1,40}\s*)?"
        r"(?:记录一下|记录|记一下|记下|添加|新增)\s*"
    )
    _description_time_prefix = re.compile(
        r"^(?:今天|昨天|刚刚|刚才|this morning|today)\s*", re.I
    )
    _description_timestamp_prefix = re.compile(
        r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}"
        r"(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})\s*",
        re.I,
    )

    def __init__(
        self,
        conversations: ConversationRepository | None = None,
        tool_registry: ToolRegistry | None = None,
        extractor: EventExtractor | None = None,
        pets: PetService | None = None,
        care_events: CareEventService | None = None,
    ) -> None:
        self.conversations = conversations or ConversationRepository()
        self.tool_registry = tool_registry or ToolRegistry()
        self.extractor = extractor or RuleBasedEventExtractor()
        self.pets = pets or PetService()
        self.care_events = care_events or CareEventService(pets=self.pets)

    def handle(
        self,
        message: str,
        conversation_id: str,
        *,
        household_id: str,
        allow_resolution: bool = True,
    ) -> dict:
        result = self._handle(
            message,
            conversation_id,
            household_id=household_id,
            allow_resolution=allow_resolution,
        )
        return {
            **result,
            "draft": {
                key: value
                for key, value in result["draft"].items()
                if key != self._CLARIFICATION_COUNT
            },
        }

    def _handle(
        self,
        message: str,
        conversation_id: str,
        *,
        household_id: str,
        allow_resolution: bool = True,
    ) -> dict:
        state = self.conversations.get(conversation_id, household_id=household_id)
        if state and state["draft"].get("kind") in {
            "calendar_appointment",
            "visit_summary_email",
            "visit_plan",
        }:
            raise ConversationHouseholdConflict(conversation_id)
        normalized_message = message.strip()

        if state is None and self._is_history_query(normalized_message):
            return self._answer_history_query(
                normalized_message,
                conversation_id,
                household_id=household_id,
            )

        if state and state["status"] == "completed":
            return {
                "conversation_id": conversation_id,
                "status": "completed",
                "reply": "这条护理记录已经保存，不会重复创建。",
                "draft": state["draft"],
                "care_event_id": state["care_event_id"],
            }
        if state and state["status"] == "cancelled":
            return {
                "conversation_id": conversation_id,
                "status": "cancelled",
                "reply": "这次记录已取消。需要重新记录时，请开始新的对话。",
                "draft": state["draft"],
                "care_event_id": None,
            }
        if state and state["status"] == "duplicate_warning":
            if allow_resolution and self._is_duplicate_override(normalized_message):
                return self._confirm(
                    state,
                    conversation_id,
                    household_id=household_id,
                    allow_duplicate=True,
                )
            if allow_resolution and self._is_cancellation(normalized_message):
                if not self.conversations.transition_pending(
                    conversation_id,
                    household_id=household_id,
                    expected_status=state["status"],
                    status="cancelled",
                    expected_draft=state["draft"],
                    draft=state["draft"],
                ):
                    raise RuntimeError("护理草稿状态已变更，请刷新确认结果。")
                return {
                    "conversation_id": conversation_id,
                    "status": "cancelled",
                    "reply": "好的，我没有保存这条记录。",
                    "draft": state["draft"],
                    "care_event_id": None,
                }
            return {
                "conversation_id": conversation_id,
                "status": "duplicate_warning",
                "reply": "这条记录仍可能重复。回复“仍然保存”以继续，或回复“取消”放弃保存。",
                "draft": state["draft"],
                "care_event_id": None,
            }
        if state and state["status"] == "awaiting_confirmation":
            if not allow_resolution and (
                self._is_confirmation(normalized_message)
                or self._is_cancellation(normalized_message)
            ):
                return {
                    "conversation_id": conversation_id,
                    "status": "awaiting_confirmation",
                    "reply": self._confirmation_prompt(state["draft"]),
                    "draft": state["draft"],
                    "care_event_id": None,
                }
            if allow_resolution and self._is_confirmation(normalized_message):
                return self._confirm(state, conversation_id, household_id=household_id)
            if allow_resolution and self._is_cancellation(normalized_message):
                if not self.conversations.transition_pending(
                    conversation_id,
                    household_id=household_id,
                    expected_status=state["status"],
                    status="cancelled",
                    expected_draft=state["draft"],
                    draft=state["draft"],
                ):
                    raise RuntimeError("护理草稿状态已变更，请刷新确认结果。")
                return {
                    "conversation_id": conversation_id,
                    "status": "cancelled",
                    "reply": "好的，我没有保存这条记录。",
                    "draft": state["draft"],
                    "care_event_id": None,
                }

        draft = (
            state["draft"]
            if state
            else {
                "pet_name": None,
                "event_type": None,
                "occurred_at": None,
                "description": self._clean_description(normalized_message)
                or normalized_message,
                "quantity": None,
            }
        )
        pet_name = None
        if state and state["status"] == "collecting":
            name_key = "".join(normalized_message.casefold().split())
            names = [
                pet["name"]
                for pet in self.pets.list(household_id=household_id)
                if "".join(pet["name"].casefold().split()) == name_key
            ]
            if len(names) == 1:
                pet_name = names[0]
        if pet_name:
            extracted = {"pet_name": pet_name}
        else:
            extracted = self._extract_update(normalized_message)
        if extracted is None:
            return {
                "conversation_id": conversation_id,
                "status": "error",
                "reply": (
                    "记录解析服务暂时不可用，这条记录尚未保存。"
                    + ("当前草稿仍保留。" if state else "原消息尚未处理，请稍后重试。")
                    + "如需补充时间，请使用带时区的具体时间。"
                ),
                "draft": state["draft"] if state else {},
                "care_event_id": None,
            }
        for field, value in extracted.items():
            if value is not None:
                if field == "description":
                    value = self._clean_description(value)
                    if value is None:
                        continue
                draft[field] = value
        if not draft.get("description"):
            draft["description"] = normalized_message

        missing = [field for field in self.REQUIRED_FIELDS if not draft.get(field)]
        if missing:
            rounds = int(draft.get(self._CLARIFICATION_COUNT, 0))
            if state and state["status"] == "collecting":
                rounds += 1
            draft[self._CLARIFICATION_COUNT] = rounds
            if rounds >= self.MAX_CLARIFICATION_ROUNDS:
                self.conversations.save(
                    conversation_id=conversation_id,
                    household_id=household_id,
                    status="cancelled",
                    draft=draft,
                    original_message=state["original_message"]
                    if state
                    else normalized_message,
                )
                return {
                    "conversation_id": conversation_id,
                    "status": "cancelled",
                    "reply": (
                        "连续多轮仍无法获得完整且可验证的信息，本次记录已停止，"
                        "没有写入数据库。请整理好宠物、类型、带时区时间和描述后重新发起。"
                    ),
                    "draft": draft,
                    "care_event_id": None,
                }
            self.conversations.save(
                conversation_id=conversation_id,
                household_id=household_id,
                status="collecting",
                draft=draft,
                original_message=state["original_message"]
                if state
                else normalized_message,
            )
            next_field = missing[0]
            return {
                "conversation_id": conversation_id,
                "status": "collecting",
                "reply": (
                    f"我还需要确认{self.FIELD_LABELS[next_field]}。"
                    f"请只补充这一项（澄清 {rounds + 1}/{self.MAX_CLARIFICATION_ROUNDS}）。"
                ),
                "draft": draft,
                "care_event_id": None,
            }

        try:
            CareEventCreate.model_validate(draft)
        except ValidationError as exc:
            rounds = int(draft.get(self._CLARIFICATION_COUNT, 0)) + 1
            draft[self._CLARIFICATION_COUNT] = rounds
            if rounds >= self.MAX_CLARIFICATION_ROUNDS:
                self.conversations.save(
                    conversation_id=conversation_id,
                    household_id=household_id,
                    status="cancelled",
                    draft=draft,
                    original_message=state["original_message"]
                    if state
                    else normalized_message,
                )
                return {
                    "conversation_id": conversation_id,
                    "status": "cancelled",
                    "reply": "连续多轮仍未通过字段校验，本次记录已停止且没有写入数据库。",
                    "draft": draft,
                    "care_event_id": None,
                }
            self.conversations.save(
                conversation_id=conversation_id,
                household_id=household_id,
                status="collecting",
                draft=draft,
                original_message=state["original_message"]
                if state
                else normalized_message,
            )
            return {
                "conversation_id": conversation_id,
                "status": "collecting",
                "reply": f"这条记录还需要调整：{self._validation_message(exc)}",
                "draft": draft,
                "care_event_id": None,
            }

        try:
            self.pets.get_by_name(household_id=household_id, name=draft["pet_name"])
        except PetNotFound:
            rounds = int(draft.get(self._CLARIFICATION_COUNT, 0)) + 1
            draft[self._CLARIFICATION_COUNT] = rounds
            if rounds >= self.MAX_CLARIFICATION_ROUNDS:
                self.conversations.save(
                    conversation_id=conversation_id,
                    household_id=household_id,
                    status="cancelled",
                    draft=draft,
                    original_message=state["original_message"]
                    if state
                    else normalized_message,
                )
                return {
                    "conversation_id": conversation_id,
                    "status": "cancelled",
                    "reply": "连续多轮仍无法匹配已登记宠物，本次记录已停止且没有写入数据库。",
                    "draft": draft,
                    "care_event_id": None,
                }
            self.conversations.save(
                conversation_id=conversation_id,
                household_id=household_id,
                status="collecting",
                draft=draft,
                original_message=state["original_message"]
                if state
                else normalized_message,
            )
            return {
                "conversation_id": conversation_id,
                "status": "collecting",
                "reply": (
                    f"我还没有找到名为“{draft['pet_name']}”的宠物档案。"
                    "请先通过 POST /api/v1/pets 登记宠物，再在本对话回复“继续”。"
                ),
                "draft": draft,
                "care_event_id": None,
            }

        draft.pop(self._CLARIFICATION_COUNT, None)

        duplicate = self._find_similar_event(
            draft,
            household_id=household_id,
        )
        if duplicate:
            self.conversations.save(
                conversation_id=conversation_id,
                household_id=household_id,
                status="duplicate_warning",
                draft=draft,
                original_message=state["original_message"]
                if state
                else normalized_message,
            )
            return {
                "conversation_id": conversation_id,
                "status": "duplicate_warning",
                "reply": self._duplicate_warning_prompt(duplicate),
                "draft": draft,
                "care_event_id": None,
            }

        self.conversations.save(
            conversation_id=conversation_id,
            household_id=household_id,
            status="awaiting_confirmation",
            draft=draft,
            original_message=state["original_message"] if state else normalized_message,
        )
        return {
            "conversation_id": conversation_id,
            "status": "awaiting_confirmation",
            "reply": self._confirmation_prompt(draft),
            "draft": draft,
            "care_event_id": None,
        }

    def _extract_update(self, normalized_message: str) -> dict | None:
        rule_extracted = RuleBasedEventExtractor().extract(normalized_message)
        recognized_fields = (
            "pet_name",
            "event_type",
            "occurred_at",
            "quantity",
        )
        try:
            extracted = self.extractor.extract(normalized_message)
        except ExtractionProviderError:
            # Use deterministic extraction when the provider is unavailable,
            # but only when the message contains at least one recognizable
            # event field. This covers explicit timestamps and simple record
            # requests without guessing from arbitrary text.
            if any(
                rule_extracted.get(field) is not None for field in recognized_fields
            ):
                extracted = rule_extracted
            else:
                return None
        else:
            # Models can return valid JSON while omitting a field that is
            # explicitly present in the message. Fill only missing structured
            # values from deterministic extraction; also prefer an explicit
            # rule-based event type over the model's generic "other" label.
            for field in recognized_fields:
                if (
                    extracted.get(field) is None
                    and rule_extracted.get(field) is not None
                ):
                    extracted[field] = rule_extracted[field]
                elif (
                    field == "event_type"
                    and extracted.get(field) == "other"
                    and rule_extracted.get(field) not in (None, "other")
                ):
                    extracted[field] = rule_extracted[field]
        return extracted

    def _confirm(
        self,
        state: dict,
        conversation_id: str,
        *,
        household_id: str,
        allow_duplicate: bool = False,
    ) -> dict:
        with repository_transaction():
            if not self.conversations.transition_pending(
                conversation_id,
                household_id=household_id,
                expected_status=state["status"],
                status=state["status"],
                expected_draft=state["draft"],
                draft=state["draft"],
            ):
                latest = self.conversations.get(
                    conversation_id, household_id=household_id
                )
                if latest and latest["status"] in {
                    "completed",
                    "cancelled",
                    "duplicate_warning",
                }:
                    return self._handle(
                        "确认保存",
                        conversation_id,
                        household_id=household_id,
                        allow_resolution=False,
                    )
                raise RuntimeError("护理草稿状态已变更，请刷新确认结果。")
            draft = state["draft"]
            key = f"chat:{conversation_id}"
            record = self.care_events.replay_creation(
                CareEventCreate.model_validate(draft),
                household_id=household_id,
                idempotency_key=key,
            )
            if record is None and not allow_duplicate:
                duplicate = self._find_similar_event(
                    draft,
                    household_id=household_id,
                )
                if duplicate:
                    self.conversations.save(
                        conversation_id=conversation_id,
                        household_id=household_id,
                        status="duplicate_warning",
                        draft=draft,
                        original_message=state["original_message"],
                    )
                    return {
                        "conversation_id": conversation_id,
                        "status": "duplicate_warning",
                        "reply": self._duplicate_warning_prompt(duplicate),
                        "draft": draft,
                        "care_event_id": None,
                    }

            if record is None:
                result = self.tool_registry.execute(
                    "create_care_event",
                    draft,
                    context=ToolExecutionContext(
                        household_id=household_id,
                        conversation_id=conversation_id,
                        idempotency_key=key,
                    ),
                )
                event_id = result["care_event_id"]
            else:
                event_id = record["id"]
            self.conversations.save(
                conversation_id=conversation_id,
                household_id=household_id,
                status="completed",
                draft=draft,
                original_message=state["original_message"],
                care_event_id=event_id,
            )
            return {
                "conversation_id": conversation_id,
                "status": "completed",
                "reply": "已确认并保存这条护理记录。",
                "draft": draft,
                "care_event_id": event_id,
            }

    def _find_similar_event(
        self,
        draft: dict,
        *,
        household_id: str,
    ) -> dict | None:
        events = self.care_events.list(
            household_id=household_id,
            pet_name=draft["pet_name"],
            limit=20,
        )
        expected_time = datetime.fromisoformat(draft["occurred_at"])
        expected_type = self._effective_event_type(
            draft["event_type"], draft["description"]
        )
        expected_description = self._normalize_event_text(
            self._clean_description(draft.get("description", ""))
        )
        expected_quantity = self._normalize_event_text(draft.get("quantity"))

        for event in events:
            if event["pet_name"].casefold() != draft["pet_name"].casefold():
                continue
            if datetime.fromisoformat(event["occurred_at"]) != expected_time:
                continue

            existing_type = self._effective_event_type(
                event["event_type"], event.get("description", "")
            )
            same_description = (
                expected_description
                and expected_description
                == self._normalize_event_text(
                    self._clean_description(event.get("description", ""))
                )
            )
            same_quantity = (
                expected_quantity
                and expected_quantity
                == self._normalize_event_text(event.get("quantity"))
            )
            if (
                existing_type == expected_type and (same_description or same_quantity)
            ) or (same_description):
                return event
        return None

    @staticmethod
    def _effective_event_type(event_type: str, description: str) -> str:
        inferred = RuleBasedEventExtractor().extract(description).get("event_type")
        if event_type == "other" and inferred:
            return inferred
        return event_type

    @staticmethod
    def _normalize_event_text(value: str | None) -> str:
        if not value:
            return ""
        return re.sub(r"\s+", "", value).casefold().strip("，。；;:：")

    @staticmethod
    def _duplicate_warning_prompt(duplicate: dict) -> str:
        when = datetime.fromisoformat(duplicate["occurred_at"]).isoformat()
        return (
            f"发现一条可能重复的记录：{duplicate['pet_name']}，"
            f"类型：{duplicate['event_type']}，时间：{when}，"
            f"描述：{duplicate['description']}。"
            "如果这确实是另一件护理事件，请回复“仍然保存”；"
            "如果是重复记录，请回复“取消”。"
        )

    def _answer_history_query(
        self,
        message: str,
        conversation_id: str,
        *,
        household_id: str,
    ) -> dict:
        matching_pets = [
            pet
            for pet in self.pets.list(household_id=household_id)
            if pet["name"].casefold() in message.casefold()
        ]
        if not matching_pets:
            return {
                "conversation_id": conversation_id,
                "status": "answered",
                "reply": "请在问题中写出当前家庭里已登记的宠物名字，我才能查询对应记录。",
                "draft": {"query": "care_history"},
                "care_event_id": None,
            }
        if len(matching_pets) > 1:
            names = "、".join(pet["name"] for pet in matching_pets)
            return {
                "conversation_id": conversation_id,
                "status": "answered",
                "reply": f"问题中匹配到多个宠物（{names}），请明确要查询哪一只。",
                "draft": {"query": "care_history"},
                "care_event_id": None,
            }

        pet_name = matching_pets[0]["name"]
        result = self.tool_registry.execute(
            "list_care_events",
            {"pet_name": pet_name, "limit": 5},
            context=ToolExecutionContext(
                household_id=household_id,
                conversation_id=conversation_id,
            ),
        )
        events = result["events"]
        if not events:
            reply = f"我没有找到{pet_name}的护理记录。"
        else:
            type_labels = {
                "feeding": "喂食",
                "medication": "用药",
                "symptom": "症状",
                "weight": "体重",
                "appointment": "预约",
                "other": "其他",
            }
            lines = [f"{pet_name}最近的护理记录（最多5条）："]
            for event in events:
                occurred_at = datetime.fromisoformat(event["occurred_at"]).isoformat()
                quantity = (
                    f"；数量：{event['quantity']}" if event.get("quantity") else ""
                )
                lines.append(
                    f"- {occurred_at}｜{type_labels.get(event['event_type'], '其他')}"
                    f"｜{event['description']}{quantity}"
                )
            reply = "\n".join(lines)

        return {
            "conversation_id": conversation_id,
            "status": "answered",
            "reply": reply,
            "draft": {"query": "care_history", "pet_name": pet_name, "events": events},
            "care_event_id": None,
        }

    @staticmethod
    def _is_history_query(message: str) -> bool:
        text = message.casefold()
        if any(
            phrase in text for phrase in ("记录一下", "帮我记录", "帮我记", "记下来")
        ):
            return False
        has_care_topic = any(
            topic in text
            for topic in ("记录", "喂", "吃", "用药", "喂药", "症状", "体重", "看诊")
        )
        explicit_query = any(
            phrase in text
            for phrase in ("查询", "查看", "查一下", "列出", "历史", "回顾")
        )
        recent_question = any(term in text for term in ("最近", "之前", "过去")) and (
            any(
                term in text
                for term in ("什么", "哪些", "几条", "几次", "有没有", "吗", "么")
            )
            or re.search(r"最近.{0,12}记录", text) is not None
        )
        return has_care_topic and (explicit_query or recent_question)

    @classmethod
    def _clean_description(cls, description: str) -> str | None:
        """Strip common request phrasing so records describe the care event itself."""
        cleaned = description.strip()
        cleaned = cls._description_prefix.sub("", cleaned, count=1)
        cleaned = cls._description_timestamp_prefix.sub("", cleaned, count=1)
        cleaned = cls._description_time_prefix.sub("", cleaned, count=1)
        cleaned = re.sub(r"^[\s，,。:：；;]+|[\s，,。:：；;]+$", "", cleaned)
        return cleaned or None

    @staticmethod
    def _is_confirmation(message: str) -> bool:
        return message.casefold() in {
            "确认",
            "确认保存",
            "是",
            "yes",
            "confirm",
            "save",
        }

    @staticmethod
    def _is_cancellation(message: str) -> bool:
        return message.casefold() in {"取消", "不保存", "cancel", "no"}

    @staticmethod
    def _is_duplicate_override(message: str) -> bool:
        return message.casefold() in {
            "仍然保存",
            "还是保存",
            "继续保存",
            "确认仍然保存",
            "save anyway",
            "save duplicate",
        }

    @staticmethod
    def _confirmation_prompt(draft: dict) -> str:
        occurred_at = datetime.fromisoformat(draft["occurred_at"]).isoformat()
        quantity = f"，数量：{draft['quantity']}" if draft.get("quantity") else ""
        return (
            "请确认这条记录："
            f"{draft['pet_name']}，类型：{draft['event_type']}，"
            f"发生时间：{occurred_at}{quantity}，描述：{draft['description']}。"
            "回复“确认保存”后我才会写入记录；回复“取消”则不保存。"
        )

    @staticmethod
    def _validation_message(error: ValidationError) -> str:
        first_error = error.errors()[0]
        return str(first_error["msg"])
