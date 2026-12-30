from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class PetCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100, examples=["DouDou"])
    species: str | None = Field(default=None, max_length=50, examples=["cat"])


class PetRead(BaseModel):
    id: str
    name: str
    species: str | None
    created_at: datetime


class PetSpeciesUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    species: str = Field(min_length=1, max_length=50, examples=["cat"])


class PetListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
