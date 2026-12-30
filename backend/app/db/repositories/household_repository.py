import hashlib
from sqlalchemy import select

from backend.app.db.database import repository_connect
from backend.app.db.models import Household, HouseholdAPIKey


class HouseholdRepository:
    def resolve_api_key(self, api_key: str) -> str | None:
        key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        with repository_connect() as connection:
            return connection.execute(
                select(HouseholdAPIKey.household_id).where(
                    HouseholdAPIKey.key_hash == key_hash,
                    HouseholdAPIKey.revoked_at.is_(None),
                )
            ).scalar_one_or_none()

    def exists(self, household_id: str) -> bool:
        with repository_connect() as connection:
            return (
                connection.execute(
                    select(Household.id).where(Household.id == household_id)
                ).scalar_one_or_none()
                is not None
            )

    def active_key_id(self, *, household_id: str, api_key: str) -> str | None:
        digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        with repository_connect() as connection:
            return connection.execute(
                select(HouseholdAPIKey.id).where(
                    HouseholdAPIKey.household_id == household_id,
                    HouseholdAPIKey.key_hash == digest,
                    HouseholdAPIKey.revoked_at.is_(None),
                )
            ).scalar_one_or_none()

    def key_is_active(self, *, household_id: str, key_id: str) -> bool:
        with repository_connect() as connection:
            return (
                connection.execute(
                    select(HouseholdAPIKey.id).where(
                        HouseholdAPIKey.household_id == household_id,
                        HouseholdAPIKey.id == key_id,
                        HouseholdAPIKey.revoked_at.is_(None),
                    )
                ).scalar_one_or_none()
                is not None
            )
