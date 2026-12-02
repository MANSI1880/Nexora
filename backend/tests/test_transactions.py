"""Wave 1 transaction integrity: one logical operation = one transaction, and lock conflicts
classified by PostgreSQL SQLSTATE 55P03 rather than by message text."""
import asyncio
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.auth.dependencies import get_current_user
from app.database.connection import AsyncSessionLocal
from app.database.errors import LOCK_NOT_AVAILABLE, is_lock_not_available, sqlstate
from app.main import app
from app.models.audit_log import AuditLog
from app.models.ticket import Ticket, TicketStatus
from app.models.user import User
from app.schemas.ticket import TicketCreate
from app.services import ticket as ticket_service


# --- SQLSTATE classification (no database) ----------------------------------------------------------

class FakeDriverError(Exception):
    def __init__(self, message, code):
        super().__init__(message)
        self.sqlstate = code


def wrapped(message, code):
    return DBAPIError("SELECT 1", {}, FakeDriverError(message, code))


def test_lock_not_available_detected_by_sqlstate():
    assert is_lock_not_available(wrapped("could not obtain lock on row", LOCK_NOT_AVAILABLE))


def test_lock_wording_without_the_code_is_not_a_lock_conflict():
    """Regression: matching 'lock' in the message turned unrelated errors into 409s."""
    assert not is_lock_not_available(wrapped("deadlock detected", "40P01"))
    assert not is_lock_not_available(wrapped("lock timeout", None))
    assert not is_lock_not_available(RuntimeError("could not obtain lock"))


def test_sqlstate_found_on_chained_driver_error():
    orig = Exception("adapter")
    orig.__cause__ = FakeDriverError("lock", LOCK_NOT_AVAILABLE)
    assert sqlstate(DBAPIError("SELECT 1", {}, orig)) == LOCK_NOT_AVAILABLE


# --- Database-backed ----------------------------------------------------------------------------------

@pytest_asyncio.fixture
async def users():
    async with AsyncSessionLocal() as session:
        made = []
        for role in ("user", "it_support"):
            u = User(username=f"tx_{role}_{uuid.uuid4().hex[:8]}", email=f"{uuid.uuid4().hex[:10]}@test.example",
                     hashed_password="x", role=role, is_active=True)
            session.add(u)
            made.append(u)
        await session.commit()
        for u in made:
            await session.refresh(u)
    return SimpleNamespace(owner=made[0], staff=made[1])


async def count(model, *where):
    async with AsyncSessionLocal() as session:
        return (await session.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


def failing_on(action):
    """create_audit_log that fails for one audit action and behaves normally otherwise."""
    real = ticket_service.create_audit_log

    async def flaky(db, act, user_id=None, details=None):
        if act == action:
            raise RuntimeError(f"audit write failed for {act}")
        await real(db, act, user_id=user_id, details=details)

    return flaky


@pytest.mark.db
@pytest.mark.asyncio
async def test_ticket_and_audit_roll_back_together(users, monkeypatch):
    title = f"Rollback probe {uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(ticket_service, "create_audit_log", failing_on("ai_ticket_created"))
    async with AsyncSessionLocal() as session:
        with pytest.raises(RuntimeError):
            await ticket_service.create_ticket(
                session, TicketCreate(title=title, description="d"), users.owner.id,
                status=TicketStatus.PENDING_APPROVAL,
                extra_audit=[("ai_ticket_created", lambda tid: f"AI created ticket {tid}")],
            )
    assert await count(Ticket, Ticket.title == title) == 0
    assert await count(AuditLog, AuditLog.user_id == users.owner.id, AuditLog.action == "ticket_created") == 0


@pytest.mark.db
@pytest.mark.asyncio
async def test_successful_ticket_writes_ticket_and_all_audit_entries(users):
    title = f"Commit probe {uuid.uuid4().hex[:8]}"
    async with AsyncSessionLocal() as session:
        ticket = await ticket_service.create_ticket(
            session, TicketCreate(title=title, description="d"), users.owner.id,
            extra_audit=[("ticket_escalated", lambda tid: f"Employee escalated a chat to ticket {tid}")],
        )
    assert await count(Ticket, Ticket.id == ticket.id) == 1
    assert await count(AuditLog, AuditLog.details.contains(f"Ticket {ticket.id} created")) == 1
    assert await count(AuditLog, AuditLog.details.contains(f"to ticket {ticket.id}")) == 1


@pytest.mark.db
@pytest.mark.asyncio
async def test_failed_escalation_leaves_no_ticket(users, monkeypatch):
    monkeypatch.setattr(ticket_service, "create_audit_log", failing_on("ticket_escalated"))
    app.dependency_overrides[get_current_user] = lambda: users.owner
    before = await count(Ticket, Ticket.user_id == users.owner.id)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            with pytest.raises(RuntimeError):
                await ac.post("/api/chat/escalate", json={"message": "Printer on fire"})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert await count(Ticket, Ticket.user_id == users.owner.id) == before


@pytest.mark.db
@pytest.mark.asyncio
async def test_failed_registration_audit_leaves_no_user(monkeypatch):
    def broken_audit(*args, **kwargs):
        raise RuntimeError("audit write failed")

    monkeypatch.setattr("app.services.accounts.record_audit", broken_audit)
    username = f"rollback_{uuid.uuid4().hex[:10]}"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        with pytest.raises(RuntimeError):
            await ac.post("/api/auth/register", json={
                "username": username, "email": f"{username}@test.example", "password": "correct-horse-battery"})
    assert await count(User, User.username == username) == 0


async def locked_ticket(owner_id):
    """Opens a transaction holding FOR UPDATE on a fresh pending ticket; returns (session, ticket_id)."""
    async with AsyncSessionLocal() as setup:
        ticket = await ticket_service.create_ticket(
            setup, TicketCreate(title="Lock probe", description="d"), owner_id, status=TicketStatus.PENDING_APPROVAL)
    holder = AsyncSessionLocal()
    await holder.begin()
    await holder.execute(text("SELECT id FROM tickets WHERE id = :id FOR UPDATE"), {"id": ticket.id})
    return holder, ticket.id


@pytest.mark.db
@pytest.mark.asyncio
async def test_real_postgres_lock_conflict_has_sqlstate_55p03(users):
    holder, ticket_id = await locked_ticket(users.owner.id)
    try:
        async with AsyncSessionLocal() as contender:
            with pytest.raises(DBAPIError) as exc:
                await ticket_service.get_ticket_by_id(contender, ticket_id, for_update=True, nowait=True)
        assert sqlstate(exc.value) == LOCK_NOT_AVAILABLE
        assert is_lock_not_available(exc.value)
    finally:
        await holder.rollback()
        await holder.close()


@pytest.mark.db
@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_decision_on_locked_ticket_returns_409(users, decision):
    holder, ticket_id = await locked_ticket(users.owner.id)
    app.dependency_overrides[get_current_user] = lambda: users.staff
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            response = await ac.post(f"/api/tickets/{ticket_id}/{decision}")
        assert response.status_code == 409
        assert response.json()["detail"] == "Ticket is currently being processed by another transaction"
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        await holder.rollback()
        await holder.close()
