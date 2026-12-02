"""When a chat turn becomes a ticket.

Tickets are created only for:
  * "pending_approval": a clearly classified privileged-action request (PENDING_APPROVAL). Creating
    the ticket never performs the action; that needs an approval decision by authorized staff.
  * "escalated": a clearly classified ticket request, or the employee's explicit "Create Ticket"
    action (OPEN).
Uncertain intent ("needs_clarification"), no knowledge-base match ("no_match"), answered
questions ("resolved") and AI outages never create one.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.models.ticket import Ticket, TicketPriority, TicketStatus
from app.schemas.ticket import DESCRIPTION_MAX_LENGTH, TITLE_MAX_LENGTH, TicketCreate
from app.services import ticket as ticket_service

TICKET_STATUS_BY_OUTCOME = {
    "pending_approval": TicketStatus.PENDING_APPROVAL,
    "escalated": TicketStatus.OPEN,
}
# A repeated explicit escalation of the same message within this window returns the earlier ticket.
DUPLICATE_ESCALATION_WINDOW = timedelta(minutes=10)

def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."

def _title(prefix: str, message: str) -> str:
    first_line = message.strip().splitlines()[0] if message.strip() else "IT request"
    return _clip(f"{prefix}: {first_line}", TITLE_MAX_LENGTH)

def _description(
    message: str,
    assistant_response: str | None,
    action: str | None = None,
    extracted_details: dict | None = None,
) -> str:
    parts = [f"Employee message:\n{message.strip()}"]
    if action:
        parts.append(f"Requested action: {action}")
    if extracted_details:
        details_str = ", ".join(f"{k}: {v}" for k, v in extracted_details.items() if v)
        if details_str:
            parts.append(f"Extracted details: {details_str}")
    if assistant_response:
        parts.append(f"Assistant response:\n{assistant_response.strip()}")
    return _clip("\n\n".join(parts), DESCRIPTION_MAX_LENGTH)

async def create_ticket_for_outcome(db: AsyncSession, user_id: int, message: str, ai_result: dict) -> Ticket | None:
    """The ticket the workflow outcome calls for, or None. Ticket and audit entries commit together."""
    status = TICKET_STATUS_BY_OUTCOME.get(ai_result.get("status"))
    if status is None:
        return None
    intent = ai_result.get("intent") or "general"
    prefix = "Approval request" if status == TicketStatus.PENDING_APPROVAL else "Support request"
    ticket_in = TicketCreate(
        title=_title(f"{prefix} ({intent})", message),
        description=_description(
            message,
            ai_result.get("response"),
            ai_result.get("action"),
            extracted_details=ai_result.get("extracted_details"),
        ),
        priority=TicketPriority.MEDIUM,
    )
    return await ticket_service.create_ticket(
        db, ticket_in, user_id, status=status,
        extra_audit=[("ai_ticket_created", lambda ticket_id: f"AI created ticket {ticket_id} with status {status}")],
    )

async def escalate(db: AsyncSession, user_id: int, message: str, assistant_response: str | None) -> tuple[Ticket, bool]:
    """(ticket, was_duplicate) for the employee's explicit "Create Ticket" action."""
    title = _title("Escalated", message)
    description = _description(message, assistant_response)
    since = datetime.now(timezone.utc).replace(tzinfo=None) - DUPLICATE_ESCALATION_WINDOW
    existing = (await db.execute(
        select(Ticket)
        .where(Ticket.user_id == user_id, Ticket.title == title, Ticket.description == description, Ticket.created_at >= since)
        .order_by(desc(Ticket.created_at))
        .limit(1)
    )).scalars().first()
    if existing is not None:
        return existing, True
    ticket = await ticket_service.create_ticket(
        db, TicketCreate(title=title, description=description, priority=TicketPriority.MEDIUM), user_id,
        status=TicketStatus.OPEN,
        extra_audit=[("ticket_escalated", lambda ticket_id: f"Employee escalated a chat to ticket {ticket_id}")],
    )
    return ticket, False
