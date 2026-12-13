
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class UserManagementRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class UserManagementResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    is_blocked: bool
    blocked_until: datetime | None
    block_reason: str | None
    updated_at: datetime
