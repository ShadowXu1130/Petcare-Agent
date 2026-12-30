from typing import Any

from backend.app.schemas.pet import PetListQuery
from backend.app.services.pet_service import PetService


class ListPetsTool:
    name = "list_pets"
    description = "List pet profiles available in the current household."
    input_model = PetListQuery

    def __init__(self, service: PetService | None = None) -> None:
        self.service = service or PetService()

    def execute(
        self,
        payload: PetListQuery,
        *,
        household_id: str,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        pets = self.service.list(household_id=household_id)
        public_fields = ("id", "name", "species", "created_at")
        return {
            "pets": [{field: pet[field] for field in public_fields} for pet in pets]
        }

    @staticmethod
    def audit_output(output: dict[str, Any]) -> dict[str, Any]:
        pets = output.get("pets", [])
        return {
            "pet_count": len(pets),
            "pet_ids": [pet["id"] for pet in pets],
        }
