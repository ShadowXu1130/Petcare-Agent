"""Trusted model profiles and reproducible release fingerprints."""

import hashlib
import json
import os
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, TypeAdapter


class ModelProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: HttpUrl
    model: str = Field(min_length=1)
    api_key_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    context_window_tokens: int | None = Field(default=None, gt=0)
    provider: Literal["openai_compatible", "anthropic"] = "openai_compatible"
    tool_schema_dialect: Literal["openai", "gemini"] | None = None
    max_output_tokens: int | None = Field(default=None, gt=0)
    output_token_field: Literal["max_tokens", "max_completion_tokens"] | None = None


def active_model_profile() -> tuple[str, ModelProfile] | None:
    return configured_model_profile("AGENT_ACTIVE_MODEL_PROFILE")


def configured_model_profile(setting: str) -> tuple[str, ModelProfile] | None:
    name = os.getenv(setting)
    if not name:
        return None
    profiles = TypeAdapter(dict[str, ModelProfile]).validate_json(
        os.getenv("AGENT_MODEL_PROFILES_JSON", "{}")
    )
    if name not in profiles:
        raise ValueError(f"{setting} names an unknown profile.")
    return name, profiles[name]


def fingerprint(value) -> str:
    encoded = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()
    return hashlib.sha256(encoded).hexdigest()
