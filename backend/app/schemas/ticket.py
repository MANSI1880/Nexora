from pydantic import BaseModel, field_validator
from typing import Optional
from datetime import datetime

from app.models.ticket import TicketPriority, TicketStatus

def _uppercase(value):
    # Clients previously could send any casing (e.g. "high"); keep accepting it.
    return value.strip().upper() if isinstance(value, str) else value

class TicketBase(BaseModel):
    title: str
    description: str

class TicketCreate(TicketBase):
    priority: Optional[TicketPriority] = TicketPriority.MEDIUM

    _normalize_priority = field_validator("priority", mode="before")(_uppercase)

class TicketUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[TicketStatus] = None
    priority: Optional[TicketPriority] = None

    _normalize_enums = field_validator("status", "priority", mode="before")(_uppercase)

class TicketResponse(TicketBase):
    id: int
    # Plain strings so rows written before validation existed still serialize.
    priority: str
    status: str
    user_id: int
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}

class ApprovalResponse(BaseModel):
    id: int
    ticket_id: int
    approver_id: int
    status: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
