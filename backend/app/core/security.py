from typing import Annotated

from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader

from backend.app.db.repositories.household_repository import HouseholdRepository

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
households = HouseholdRepository()


def get_household_id(api_key: Annotated[str | None, Security(api_key_header)]) -> str:
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Provide a valid X-API-Key header.",
        )
    household_id = households.resolve_api_key(api_key)
    if household_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key.",
        )
    return household_id
