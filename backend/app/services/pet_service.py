from backend.app.db.repositories.pet_repository import PetRepository


class PetNotFound(Exception):
    """Raised when a care event refers to an unregistered pet."""


class PetService:
    def __init__(self, repository: PetRepository | None = None) -> None:
        self.repository = repository or PetRepository()

    def create(self, *, household_id: str, name: str, species: str | None) -> dict:
        return self.repository.create(
            household_id=household_id,
            name=name,
            species=species,
        )

    def get_by_name(self, *, household_id: str, name: str) -> dict:
        pet = self.repository.get_by_name(household_id=household_id, name=name)
        if pet is None:
            raise PetNotFound(name)
        return pet

    def list(self, *, household_id: str) -> list[dict]:
        return self.repository.list(household_id=household_id)

    def update_species(self, *, household_id: str, pet_id: str, species: str) -> dict:
        pet = self.repository.update_species(
            household_id=household_id,
            pet_id=pet_id,
            species=species,
        )
        if pet is None:
            raise PetNotFound(pet_id)
        return pet
