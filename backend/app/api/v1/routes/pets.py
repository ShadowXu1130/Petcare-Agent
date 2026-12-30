from fastapi import APIRouter, Depends, HTTPException, status

from backend.app.core.security import get_household_id
from backend.app.schemas.pet import PetCreate, PetRead, PetSpeciesUpdate
from backend.app.db.repositories.pet_repository import PetAlreadyExists
from backend.app.services.pet_service import PetNotFound, PetService

router = APIRouter()
service = PetService()


@router.post("", response_model=PetRead, status_code=status.HTTP_201_CREATED)
def create_pet(
    payload: PetCreate,
    household_id: str = Depends(get_household_id),
) -> PetRead:
    try:
        pet = service.create(
            household_id=household_id,
            name=payload.name,
            species=payload.species,
        )
    except PetAlreadyExists as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    return PetRead(**pet)


@router.get("", response_model=list[PetRead])
def list_pets(household_id: str = Depends(get_household_id)) -> list[PetRead]:
    return [PetRead(**pet) for pet in service.list(household_id=household_id)]


@router.patch("/{pet_id}/species", response_model=PetRead)
def update_pet_species(
    pet_id: str,
    payload: PetSpeciesUpdate,
    household_id: str = Depends(get_household_id),
) -> PetRead:
    try:
        pet = service.update_species(
            household_id=household_id,
            pet_id=pet_id,
            species=payload.species,
        )
    except PetNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pet profile not found.",
        ) from exc
    return PetRead(**pet)
