from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.app.db.database import repository_connect
from backend.app.db.models import Pet


class PetRepository:
    def create(self, *, household_id: str, name: str, species: str | None) -> dict:
        pet = {
            "id": str(uuid4()),
            "household_id": household_id,
            "name": name,
            "species": species,
            "created_at": datetime.now(timezone.utc),
        }
        with repository_connect() as connection:
            insert_statement = (
                pg_insert(Pet)
                if connection.dialect.name == "postgresql"
                else sqlite_insert(Pet)
            )
            connection.execute(insert_statement.values(**pet).on_conflict_do_nothing())
            existing = connection.execute(
                select(Pet.id).where(
                    Pet.household_id == household_id,
                    func.lower(Pet.name) == name.lower(),
                )
            ).scalar_one_or_none()
            if existing is not None and existing != pet["id"]:
                raise PetAlreadyExists(name)
            if existing is None:
                raise RuntimeError("Pet insert conflicted with an existing key.")
        return _public_pet(pet)

    def get_by_name(self, *, household_id: str, name: str) -> dict | None:
        with repository_connect() as connection:
            row = (
                connection.execute(
                    select(Pet.__table__).where(
                        Pet.household_id == household_id,
                        func.lower(Pet.name) == name.lower(),
                    )
                )
                .mappings()
                .first()
            )
        return _public_pet(dict(row)) if row else None

    def list(self, *, household_id: str) -> list[dict]:
        with repository_connect() as connection:
            rows = (
                connection.execute(
                    select(Pet.__table__)
                    .where(Pet.household_id == household_id)
                    .order_by(func.lower(Pet.name))
                )
                .mappings()
                .all()
            )
        return [_public_pet(dict(row)) for row in rows]

    def update_species(
        self, *, household_id: str, pet_id: str, species: str
    ) -> dict | None:
        with repository_connect() as connection:
            changed = connection.execute(
                update(Pet)
                .where(Pet.id == pet_id, Pet.household_id == household_id)
                .values(species=species)
            ).rowcount
            if changed == 0:
                return None
            row = (
                connection.execute(
                    select(Pet.__table__).where(
                        Pet.id == pet_id, Pet.household_id == household_id
                    )
                )
                .mappings()
                .first()
            )
        return _public_pet(dict(row)) if row else None


def _public_pet(pet: dict) -> dict:
    created_at = pet.get("created_at")
    if isinstance(created_at, datetime):
        pet["created_at"] = created_at.isoformat()
    return pet


class PetAlreadyExists(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(f"A pet named '{name}' is already registered.")
