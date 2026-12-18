from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field


class BillInquiryRequest(BaseModel):
    service_id: UUID
    input_values: dict[str, str]
    customer_id: UUID | None = None


class BillInquiryRead(BaseModel):
    reference: str
    biller_code: str
    service_code: str
    bill_amount: Decimal
    fee_amount: Decimal
    total_amount: Decimal
    biller_reference: str | None = None
    expires_at: datetime


class PaymentCreateRequest(BaseModel):
    inquiry_reference: str = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=255)
    customer_id: UUID | None = None


class PaymentRead(BaseModel):
    id: UUID
    reference: str
    status: str
    amount: Decimal
    fee_amount: Decimal
    commission_amount: Decimal = Decimal("0.00")
    total_amount: Decimal
    customer_id: UUID
    customer_name: str | None = None
    customer_phone: str | None = None
    agent_id: UUID | None = None
    biller_reference: str | None = None
    failure_code: str | None = None
    failure_reason: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
    duplicate: bool = False


class PaymentFieldValueRead(BaseModel):
    field_key: str
    label: str
    value: str


class PaymentStatusHistoryRead(BaseModel):
    from_status: str | None
    to_status: str
    reason: str
    actor_user_id: UUID | None = None
    actor_role: str
    details: dict | None = None
    created_at: datetime


class PaymentDetailRead(PaymentRead):
    biller_code: str | None = None
    biller_name: str | None = None
    service_code: str | None = None
    service_name: str | None = None
    field_values: list[PaymentFieldValueRead]
    history: list[PaymentStatusHistoryRead]


class PaymentSearchItemRead(BaseModel):
    id: UUID
    reference: str
    status: str
    amount: Decimal
    fee_amount: Decimal
    commission_amount: Decimal = Decimal("0.00")
    total_amount: Decimal
    customer_id: UUID
    customer_name: str | None = None
    customer_phone: str | None = None
    agent_id: UUID | None = None
    biller_code: str | None = None
    biller_name: str | None = None
    service_code: str | None = None
    service_name: str | None = None
    biller_reference: str | None = None
    failure_code: str | None = None
    failure_reason: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class PaymentSearchResponse(BaseModel):
    items: list[PaymentSearchItemRead]
    total: int
    page: int
    page_size: int
    message: str | None = None
