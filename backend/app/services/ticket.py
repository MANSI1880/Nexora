from typing import Callable

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from datetime import datetime, timezone

from app.models.ticket import Ticket, TicketStatus
from app.models.approval import Approval
from app.schemas.ticket import TicketCreate, TicketUpdate
from app.services.audit import record_audit

# Statuses that only the approval workflow (AI request + approve/reject endpoints) may set.
WORKFLOW_ONLY_STATUSES = {TicketStatus.PENDING_APPROVAL, TicketStatus.APPROVED, TicketStatus.REJECTED}

# Status changes staff may make through the general update endpoint.
STAFF_STATUS_TRANSITIONS = {
    TicketStatus.OPEN: {TicketStatus.IN_PROGRESS, TicketStatus.RESOLVED, TicketStatus.CLOSED},
    TicketStatus.IN_PROGRESS: {TicketStatus.OPEN, TicketStatus.RESOLVED, TicketStatus.CLOSED},
    TicketStatus.APPROVED: {TicketStatus.IN_PROGRESS, TicketStatus.RESOLVED, TicketStatus.CLOSED},
    TicketStatus.REJECTED: {TicketStatus.CLOSED},
    TicketStatus.RESOLVED: {TicketStatus.OPEN, TicketStatus.CLOSED},
    TicketStatus.CLOSED: set(),
}

class TicketUpdateNotAllowed(Exception):
    def __init__(self, status_code: int, detail: str, audit_action: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.audit_action = audit_action

def check_ticket_update_allowed(
    db_ticket: Ticket, ticket_update: TicketUpdate, is_staff: bool, approval_decided: bool = False
) -> None:
    """Raises TicketUpdateNotAllowed if the general update endpoint must not apply this change.

    approval_decided: an approve/reject decision has been recorded for this ticket.
    """
    if not is_staff and (ticket_update.status is not None or ticket_update.priority is not None):
        raise TicketUpdateNotAllowed(
            403, "Only IT Support or Admin can alter ticket status or priority", "unauthorized_status_change"
        )

    if db_ticket.status == TicketStatus.PENDING_APPROVAL and ticket_update.model_dump(exclude_none=True):
        raise TicketUpdateNotAllowed(
            409,
            "Ticket is pending approval and cannot be modified; use the approve or reject endpoints",
            "blocked_pending_ticket_update",
        )

    # Keep the request text exactly as the approver saw it, even after the ticket moves on.
    decided = approval_decided or db_ticket.status in (TicketStatus.APPROVED, TicketStatus.REJECTED)
    if decided and (ticket_update.title is not None or ticket_update.description is not None):
        raise TicketUpdateNotAllowed(
            409,
            "Ticket title and description are locked after an approval decision",
            "blocked_decided_ticket_edit",
        )

    new_status = ticket_update.status
    if new_status is None or new_status == db_ticket.status:
        return
    if new_status in WORKFLOW_ONLY_STATUSES:
        raise TicketUpdateNotAllowed(
            400,
            f"Status '{new_status}' can only be set by the approval workflow",
            "blocked_workflow_status_change",
        )
    if new_status not in STAFF_STATUS_TRANSITIONS.get(db_ticket.status, set()):
        raise TicketUpdateNotAllowed(
            400,
            f"Invalid status transition from '{db_ticket.status}' to '{new_status}'",
            "invalid_status_transition",
        )

async def create_audit_log(db: AsyncSession, action: str, user_id: int | None = None, details: str | None = None):
    record_audit(db, action, user_id=user_id, details=details)

async def create_ticket(
    db: AsyncSession,
    ticket_in: TicketCreate,
    user_id: int,
    status: TicketStatus = TicketStatus.OPEN,
    *,
    extra_audit: list[tuple[str, Callable[[int], str]]] | None = None,
) -> Ticket:
    """Creates the ticket, its audit entry and any extra audit entries in one transaction.

    extra_audit: (action, details-from-ticket-id) pairs for audit entries that belong to the same
    logical operation (e.g. "ai_ticket_created"). Any failure rolls back all of it.
    """
    db_ticket = Ticket(
        title=ticket_in.title,
        description=ticket_in.description,
        priority=ticket_in.priority or "MEDIUM",
        user_id=user_id,
        status=status
    )
    db.add(db_ticket)
    try:
        await db.flush()  # assigns the id without committing
        await create_audit_log(db, "ticket_created", user_id=user_id, details=f"Ticket {db_ticket.id} created with status {status}.")
        for action, details in extra_audit or []:
            await create_audit_log(db, action, user_id=user_id, details=details(db_ticket.id))
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await db.refresh(db_ticket)
    return db_ticket

async def get_ticket_by_id(db: AsyncSession, ticket_id: int, for_update: bool = False, nowait: bool = False) -> Ticket | None:
    stmt = select(Ticket).where(Ticket.id == ticket_id)
    if for_update:
        stmt = stmt.with_for_update(nowait=nowait)
    result = await db.execute(stmt)
    return result.scalars().first()

async def get_user_tickets(db: AsyncSession, user_id: int):
    result = await db.execute(select(Ticket).where(Ticket.user_id == user_id))
    return result.scalars().all()

async def get_all_tickets(db: AsyncSession):
    result = await db.execute(select(Ticket))
    return result.scalars().all()

async def update_ticket(db: AsyncSession, db_ticket: Ticket, ticket_update: TicketUpdate, user_id: int) -> Ticket:
    changes = []
    if ticket_update.title and ticket_update.title != db_ticket.title:
        changes.append(f"title: '{db_ticket.title}' -> '{ticket_update.title}'")
        db_ticket.title = ticket_update.title
    if ticket_update.description and ticket_update.description != db_ticket.description:
        changes.append("description updated")
        db_ticket.description = ticket_update.description
    if ticket_update.status and ticket_update.status != db_ticket.status:
        changes.append(f"status: '{db_ticket.status}' -> '{ticket_update.status}'")
        db_ticket.status = ticket_update.status
    if ticket_update.priority and ticket_update.priority != db_ticket.priority:
        changes.append(f"priority: '{db_ticket.priority}' -> '{ticket_update.priority}'")
        db_ticket.priority = ticket_update.priority

    db.add(db_ticket)
    details_msg = f"Ticket {db_ticket.id} updated: {', '.join(changes)}" if changes else f"Ticket {db_ticket.id} updated."
    await create_audit_log(db, "ticket_updated", user_id=user_id, details=details_msg)
    await db.commit()
    await db.refresh(db_ticket)
    return db_ticket

async def get_approval_by_ticket_id(db: AsyncSession, ticket_id: int) -> Approval | None:
    result = await db.execute(select(Approval).where(Approval.ticket_id == ticket_id))
    return result.scalars().first()

async def process_ticket_approval(
    db: AsyncSession,
    db_ticket: Ticket,
    approver_id: int,
    approved: bool
) -> tuple[Ticket, Approval]:
    new_ticket_status = TicketStatus.APPROVED if approved else TicketStatus.REJECTED
    approval_status = "APPROVED" if approved else "DENIED"

    db_ticket.status = new_ticket_status
    db.add(db_ticket)

    existing_approval = await get_approval_by_ticket_id(db, db_ticket.id)
    if existing_approval:
        existing_approval.status = approval_status
        existing_approval.approver_id = approver_id
        existing_approval.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add(existing_approval)
        approval_record = existing_approval
    else:
        approval_record = Approval(
            ticket_id=db_ticket.id,
            approver_id=approver_id,
            status=approval_status
        )
        db.add(approval_record)

    action_name = "ticket_approved" if approved else "ticket_rejected"
    await create_audit_log(
        db,
        action_name,
        user_id=approver_id,
        details=f"Ticket {db_ticket.id} {action_name.split('_')[1]} by user {approver_id}. Ticket status transitioned to {new_ticket_status}."
    )
    await db.commit()
    await db.refresh(db_ticket)
    await db.refresh(approval_record)
    return db_ticket, approval_record
