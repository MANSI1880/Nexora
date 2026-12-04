from pydantic import BaseModel, Field, StringConstraints
from typing import Annotated, List, Literal, Optional

from app.schemas.types import UtcDatetime

MESSAGE_MAX_LENGTH = 4_000

ChatMessage = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MESSAGE_MAX_LENGTH)]

# Every outcome of a chat turn. Only "escalated" (OPEN) and "pending_approval" (PENDING_APPROVAL)
# create a ticket; an AI outage is a 503, never a ticket.
ChatStatus = Literal["resolved", "needs_clarification", "no_match", "escalated", "pending_approval"]

class ChatRequest(BaseModel):
    message: ChatMessage
    conversation_id: Optional[Annotated[str, StringConstraints(max_length=100)]] = None
    client_message_id: Optional[Annotated[str, StringConstraints(max_length=100)]] = None

class RetrievedDocTrace(BaseModel):
    source: str
    title: str
    score: Optional[float] = None

class AgentTrace(BaseModel):
    rewritten_query: Optional[str] = None
    detected_intent: str
    retrieved_docs: List[RetrievedDocTrace] = Field(default_factory=list)
    extracted_slots: dict[str, str] = Field(default_factory=dict)
    governance_action: str

class ChatResponse(BaseModel):
    response: str
    intent: str
    confidence: float
    sources: List[str] = Field(default_factory=list)
    ticket_id: Optional[str] = None
    action: Optional[str] = None
    status: ChatStatus
    conversation_id: Optional[str] = None
    agent_trace: Optional[AgentTrace] = None

class EscalationRequest(BaseModel):
    """An explicit request from the employee to open a ticket (the "Create Ticket" action)."""
    message: ChatMessage
    # The assistant's last reply, kept on the ticket so support staff see what was already tried.
    assistant_response: Optional[Annotated[str, StringConstraints(max_length=MESSAGE_MAX_LENGTH)]] = None

class EscalationResponse(BaseModel):
    ticket_id: str
    status: Literal["escalated"] = "escalated"
    # True when an identical recent escalation already existed and was returned instead of a duplicate.
    duplicate: bool = False
    response: str

class ChatMessageItem(BaseModel):
    id: int
    conversation_id: str
    role: str
    content: str
    intent: Optional[str] = None
    confidence: Optional[float] = None
    status: Optional[str] = None
    sources: List[str] = Field(default_factory=list)
    ticket_id: Optional[str] = None
    action: Optional[str] = None
    client_message_id: Optional[str] = None
    created_at: UtcDatetime
    agent_trace: Optional[AgentTrace] = None

    model_config = {"from_attributes": True}

class ConversationSummary(BaseModel):
    id: str
    title: str
    created_at: UtcDatetime
    updated_at: UtcDatetime
    message_count: int = 0
    last_message: Optional[str] = None

    model_config = {"from_attributes": True}
