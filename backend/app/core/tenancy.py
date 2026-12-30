import hashlib
import json
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class HouseholdConfig:
    id: str
    name: str
    api_key: str

    @property
    def api_key_hash(self) -> str:
        return hashlib.sha256(self.api_key.encode("utf-8")).hexdigest()


def load_households() -> list[HouseholdConfig]:
    raw = os.getenv("PETCARE_HOUSEHOLDS_JSON")
    if not raw:
        raw = json.dumps(
            [
                {
                    "id": "default",
                    "name": "Local Household",
                    "api_key": os.getenv("PETCARE_API_KEY", "local-dev-key-change-me"),
                }
            ]
        )

    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("PETCARE_HOUSEHOLDS_JSON must be valid JSON.") from exc
    if not isinstance(entries, list) or not entries:
        raise ValueError("PETCARE_HOUSEHOLDS_JSON must be a non-empty JSON list.")

    households = []
    ids = set()
    hashes = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each household entry must be a JSON object.")
        household_id = str(entry.get("id", "")).strip()
        name = str(entry.get("name", "")).strip()
        api_key = str(entry.get("api_key", ""))
        if not household_id or not name or len(api_key) < 16:
            raise ValueError(
                "Each household needs an id, name, and API key of at least 16 characters."
            )
        config = HouseholdConfig(id=household_id, name=name, api_key=api_key)
        if config.id in ids or config.api_key_hash in hashes:
            raise ValueError("Household ids and API keys must be unique.")
        ids.add(config.id)
        hashes.add(config.api_key_hash)
        households.append(config)

    if "default" not in ids:
        raise ValueError(
            "PETCARE_HOUSEHOLDS_JSON must include the 'default' household for legacy data."
        )
    return households
