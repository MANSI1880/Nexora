from pydantic import BaseModel, StringConstraints, field_validator
from typing import Annotated, Optional

from app.models.ticket import TicketPriority, TicketStatus
from app.schemas.types import UtcDatetime

TITLE_MIN_LENGTH = 3
TITLE_MAX_LENGTH = 200
DESCRIPTION_MAX_LENGTH = 10_000

# Request-side limits. Leading/trailing whitespace is stripped first, so "   " is empty.
TicketTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=TITLE_MIN_LENGTH, max_length=TITLE_MAX_LENGTH)]
TicketDescription = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=DESCRIPTION_MAX_LENGTH)]

def _uppercase(value):
    # Clients previously could send any casing (e.g. "high"); keep accepting it.
    return value.strip().upper() if isinstance(value, str) else value

class TicketBase(BaseModel):
    title: str
    description: str

class TicketCreate(BaseModel):
    title: TicketTitle
    description: TicketDescription
    priority: Optional[TicketPriority] = TicketPriority.MEDIUM

    _normalize_priority = field_validator("priority", mode="before")(_uppercase)

class TicketUpdate(BaseModel):
    title: Optional[TicketTitle] = None
    description: Optional[TicketDescription] = None
    status: Optional[TicketStatus] = None
    priority: Optional[TicketPriority] = None

    _normalize_enums = field_validator("status", "priority", mode="before")(_uppercase)

class TicketResponse(TicketBase):
    id: int
    # Plain strings so rows written before validation existed still serialize.
    priority: str
    status: str
    user_id: int
    created_at: UtcDatetime
    updated_at: UtcDatetime

    model_config = {"from_attributes": True}

class ApprovalResponse(BaseModel):
    id: int
    ticket_id: int
    approver_id: int
    status: str
    created_at: UtcDatetime
    updated_at: UtcDatetime

    model_config = {"from_attributes": True}
