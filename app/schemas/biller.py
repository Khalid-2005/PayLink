
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.biller import BillerCategory
from app.models.service_input_field import InputDataType


class BillerCreate(BaseModel):
    code: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    category: BillerCategory
    settlement_account_ref: str | None = Field(
        default=None,
        max_length=255,
    )


class BillerUpdate(BaseModel):
    code: str | None = Field(default=None, min_length=1, max_length=100)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    category: BillerCategory | None = None
    settlement_account_ref: str | None = Field(default=None, max_length=255)


class BillerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    name: str
    category: BillerCategory
    is_active: bool
    settlement_account_ref: str | None
    created_at: object


class BillerServiceCreate(BaseModel):
    code: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    min_amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    max_amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)

    @model_validator(mode="after")
    def validate_amount_range(self):
        if self.min_amount > self.max_amount:
            raise ValueError(
                "Minimum amount cannot exceed maximum amount"
            )
        return self


class BillerServiceUpdate(BaseModel):
    code: str | None = Field(default=None, min_length=1, max_length=100)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    min_amount: Decimal | None = Field(
        default=None,
        gt=0,
        max_digits=12,
        decimal_places=2,
    )
    max_amount: Decimal | None = Field(
        default=None,
        gt=0,
        max_digits=12,
        decimal_places=2,
    )


class BillerServiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    biller_id: UUID
    code: str
    name: str
    min_amount: Decimal
    max_amount: Decimal
    is_active: bool
    created_at: object


class ServiceInputFieldCreate(BaseModel):
    field_key: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=255)
    data_type: InputDataType
    is_required: bool = True
    validation_regex: str | None = Field(default=None, max_length=500)
    display_order: int = Field(ge=0)


class ServiceInputFieldUpdate(BaseModel):
    field_key: str | None = Field(default=None, min_length=1, max_length=100)
    label: str | None = Field(default=None, min_length=1, max_length=255)
    data_type: InputDataType | None = None
    is_required: bool | None = None
    validation_regex: str | None = Field(default=None, max_length=500)
    display_order: int | None = Field(default=None, ge=0)


class ServiceInputFieldRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    service_id: UUID
    field_key: str
    label: str
    data_type: InputDataType
    is_required: bool
    validation_regex: str | None
    display_order: int
