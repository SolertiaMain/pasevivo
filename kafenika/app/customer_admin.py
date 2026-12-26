"""Strict staff profile input; internal balances, identifiers and tokens are excluded."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .membership import contact_fields


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    phone: str = Field(min_length=7, max_length=30)
    email: str = Field(min_length=3, max_length=254)
    birth_date: str = Field(default="", max_length=10)
    favorite_drink: str = Field(default="", max_length=50)
    promotions_consent: bool | None = None

    @model_validator(mode="after")
    def clean(self):
        self.name = " ".join(self.name.split())
        self.favorite_drink = " ".join(self.favorite_drink.split())
        if not self.name:
            raise ValueError("Escribe el nombre del cliente.")
        contact = contact_fields(self.phone, self.email, self.birth_date)
        self.phone, self.email, self.birth_date = contact["phone"], contact["email"], contact["birth_date"]
        return self
