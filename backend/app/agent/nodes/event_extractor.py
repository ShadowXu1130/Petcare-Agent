import json
import os
import re
from datetime import datetime
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from backend.app.services.model_adapter import (
    MCPAgentError,
    check_finish_reason,
    parse_json_object,
)


class ExtractionProviderError(Exception):
    """Raised when a configured extraction provider cannot return valid data."""


class EventExtractor(Protocol):
    def extract(self, message: str) -> dict[str, str | None]: ...


class RuleBasedEventExtractor:
    """Extract a small, explicit set of fields without an external model call."""

    _time_pattern = re.compile(
        r"(?<!\d)\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}"
        r"(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})(?!\d)"
    )
    _quantity_pattern = re.compile(
        r"半包|半袋|半片|一包|两包|一袋|两袋|一片|两片|一粒|两粒|"
        r"\d+(?:\.\d+)?\s?(?:毫升|克|公斤|千克|片|粒|包|袋|勺|ml|g|kg)"
        r"|\b(?:half|one|two|\d+(?:\.\d+)?)\s?"
        r"(?:pouches?|packets?|tablets?|pills?|ml|g|kg|scoops?)\b",
        re.IGNORECASE,
    )

    def extract(self, message: str) -> dict[str, str | None]:
        event_type = self._extract_event_type(message)
        quantity = self._extract_quantity(message)
        pet_name = self._extract_pet_name(message)
        return {
            "pet_name": pet_name,
            "event_type": event_type,
            "occurred_at": self._extract_time(message),
            "quantity": quantity,
            "description": (
                None
                if not any((pet_name, event_type, quantity))
                and self._extract_time(message)
                else message
            ),
        }

    @staticmethod
    def _extract_pet_name(message: str) -> str | None:
        patterns = (
            r"(?:宠物名字|宠物名|宠物|pet)\s*[:：]\s*([\w\u4e00-\u9fff-]{1,40})",
            r"名字是\s*([\w\u4e00-\u9fff-]{1,40})",
            r"(?:请)?(?:记录|登记|添加|新增)\s*([A-Z][A-Za-z0-9_-]{1,39})"
            r"(?=今天|昨天|在|于|喂|吃|用药|称重|测体重|\s)",
            r"帮(?:我\s*)?(?!记录)([\w\u4e00-\u9fff-]{1,40}?)\s*"
            r"(?=记录|新增|添加|喂|吃|用药|称重|测体重)",
            r"给\s*([\w\u4e00-\u9fff-]{1,40}?)\s*(?=喂|吃|用药|称重|测体重)",
            r"^([A-Z][A-Za-z0-9_-]{1,39})(?=在|于|\s+(?:was|has|had))",
            r"\b(?:record|weigh|log)\s+([A-Z][A-Za-z0-9_-]{1,39})(?:'s)?\b",
            r"\b(?:fed|feeding|for|to|gave)\s+([A-Z][A-Za-z0-9_-]{1,39})\b",
        )
        for pattern in patterns:
            match = re.search(pattern, message, re.IGNORECASE)
            if match:
                return match.group(1).strip()
        return None

    @staticmethod
    def _extract_event_type(message: str) -> str | None:
        text = message.casefold()
        if any(
            word in text
            for word in (
                "喂药",
                "吃药",
                "用药",
                "医生开的药",
                "medication",
                "medicine",
                "pill",
            )
        ):
            return "medication"
        if any(word in text for word in ("体重", "称重", "weight")):
            return "weight"
        if any(
            word in text
            for word in (
                "咳嗽",
                "呕吐",
                "吐了",
                "吐了一次",
                "腹泻",
                "症状",
                "symptom",
                "cough",
                "vomit",
            )
        ):
            return "symptom"
        if any(word in text for word in ("预约", "看诊", "appointment", "vet visit")):
            return "appointment"
        if any(
            word in text for word in ("喂", "吃了", "feeding", "fed", "ate", "gave")
        ):
            return "feeding"
        return None

    def _extract_time(self, message: str) -> str | None:
        match = self._time_pattern.search(message)
        if not match:
            return None
        value = match.group(0).replace(" ", "T", 1).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.isoformat()

    def _extract_quantity(self, message: str) -> str | None:
        match = self._quantity_pattern.search(message)
        return match.group(0).strip() if match else None


class OpenAICompatibleEventExtractor:
    """Extract event fields from an OpenAI Chat Completions compatible endpoint."""

    _allowed_event_types = {
        "feeding",
        "medication",
        "symptom",
        "weight",
        "appointment",
        "other",
    }

    def __init__(
        self,
        *,
        base_url: str | None,
        model: str | None,
        api_key: str | None = None,
        timeout_seconds: float = 20,
    ) -> None:
        self.base_url = base_url.rstrip("/") if base_url else None
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.output_token_field = os.getenv("AGENT_OUTPUT_TOKEN_FIELD", "max_tokens")
        if self.output_token_field not in {"max_tokens", "max_completion_tokens"}:
            raise ValueError("Invalid provider output token configuration")

    def extract(self, message: str) -> dict[str, str | None]:
        if not self.base_url or not self.model:
            raise ExtractionProviderError(
                "Set MODEL_BASE_URL and MODEL_NAME to use the configured model provider."
            )

        request_body = {
            "model": self.model,
            "temperature": 0,
            self.output_token_field: 512,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Extract a pet-care event from the user's message. Return one JSON object "
                        "with exactly these keys: pet_name, event_type, occurred_at, quantity, "
                        "description. "
                        "Use null when a value is missing or ambiguous. event_type must be one of "
                        "feeding, medication, symptom, weight, appointment, other. Do not guess "
                        "a pet name, event type, quantity, or time. occurred_at must be an ISO-8601 "
                        "timestamp with an explicit UTC offset; if the user gives only a relative "
                        "time such as 'this morning', return null. description must be a concise, "
                        "factual event phrase in the user's language. Remove request framing such "
                        "as '帮我记录' or 'please record', the pet name, and time wording. Keep the "
                        "care action and stated amount in the description when present. For example, "
                        "for '帮DouDou记录今天喂了一包猫粮', use description '喂了一包猫粮' and "
                        "quantity '一包'; do not shorten the description to only '喂猫粮'. Do not "
                        "invent details. Return null for description when the message only supplies "
                        "a clarification and contains no event details. Preserve the user's language "
                        "for pet_name and quantity. Do not give medical advice."
                    ),
                },
                {"role": "user", "content": message},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(request_body).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                provider_response = json.loads(response.read().decode("utf-8"))
            choice = provider_response["choices"][0]
            check_finish_reason(choice.get("finish_reason"))
            extracted = parse_json_object(choice["message"]["content"])
        except HTTPError as exc:
            raise ExtractionProviderError(
                f"The model provider returned HTTP {exc.code}."
            ) from exc
        except (URLError, TimeoutError) as exc:
            raise ExtractionProviderError(
                "The model provider could not be reached or timed out."
            ) from exc
        except (
            KeyError,
            IndexError,
            TypeError,
            UnicodeDecodeError,
            ValueError,
            AttributeError,
            MCPAgentError,
        ) as exc:
            raise ExtractionProviderError(
                "The model provider returned an invalid extraction response."
            ) from exc

        fields = self._validate_fields(extracted)
        normalized_message = "".join(message.casefold().split())
        for field in ("pet_name", "quantity"):
            value = extracted.get(field)
            if value is not None and (
                not isinstance(value, str)
                or fields[field] is None
                or "".join(value.casefold().split()) not in normalized_message
            ):
                raise ExtractionProviderError(
                    f"The model extraction field {field} is not supported by the input."
                )
        return fields

    @classmethod
    def _validate_fields(cls, extracted: dict) -> dict[str, str | None]:
        pet_name = cls._optional_text(extracted.get("pet_name"), limit=100)
        quantity = cls._optional_text(extracted.get("quantity"), limit=200)
        event_type = cls._optional_text(extracted.get("event_type"), limit=30)
        occurred_at = cls._optional_text(extracted.get("occurred_at"), limit=80)
        description = cls._optional_text(extracted.get("description"), limit=500)

        if event_type not in cls._allowed_event_types:
            event_type = None
        if occurred_at:
            try:
                parsed_time = datetime.fromisoformat(occurred_at.replace("Z", "+00:00"))
            except ValueError:
                occurred_at = None
            else:
                if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                    occurred_at = None
                else:
                    occurred_at = parsed_time.isoformat()

        return {
            "pet_name": pet_name,
            "event_type": event_type,
            "occurred_at": occurred_at,
            "quantity": quantity,
            "description": description,
        }

    @staticmethod
    def _optional_text(value: object, *, limit: int) -> str | None:
        if not isinstance(value, str):
            return None
        value = value.strip()
        return value if 0 < len(value) <= limit else None


def create_event_extractor(*, timeout_seconds: float | None = None) -> EventExtractor:
    provider = os.getenv("MODEL_PROVIDER", "rule_based").strip().lower()
    if provider == "rule_based":
        return RuleBasedEventExtractor()
    if provider in {"openai_compatible", "gemini"}:
        is_gemini = provider == "gemini"
        return OpenAICompatibleEventExtractor(
            base_url=os.getenv("MODEL_BASE_URL")
            or (
                "https://generativelanguage.googleapis.com/v1beta/openai"
                if is_gemini
                else None
            ),
            model=os.getenv("MODEL_NAME")
            or ("gemini-3.6-flash" if is_gemini else None),
            api_key=os.getenv("MODEL_API_KEY") or os.getenv("GEMINI_API_KEY"),
            timeout_seconds=20 if timeout_seconds is None else timeout_seconds,
        )
    raise ValueError(
        "Unsupported MODEL_PROVIDER. Choose 'rule_based', 'gemini', or 'openai_compatible'."
    )
