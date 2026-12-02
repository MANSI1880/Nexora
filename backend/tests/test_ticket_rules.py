"""Regression tests for ticket status validation and the approval-workflow bypass.

These run without a database: auth and persistence are replaced with fakes so the
endpoint's decision logic is exercised over HTTP.
"""
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

from app.main import app
from app.auth.dependencies import get_current_user
from app.database.connection import get_db
from app.models.ticket import TicketStatus
from app.schemas.ticket import TicketCreate, TicketUpdate
from app.services.ticket import TicketUpdateNotAllowed, check_ticket_update_allowed

OWNER_ID = 1
STAFF_ID = 2


def make_ticket(status: str, user_id: int = OWNER_ID):
    now = datetime.datetime(2026, 1, 1)
    return SimpleNamespace(
        id=42, title="Laptop request", description="Need a laptop", priority="MEDIUM",
        status=status, user_id=user_id, created_at=now, updated_at=now,
    )


# --- Pure rule checks -------------------------------------------------------

@pytest.mark.parametrize("target", ["APPROVED", "REJECTED", "PENDING_APPROVAL"])
def test_staff_cannot_set_workflow_only_status(target):
    with pytest.raises(TicketUpdateNotAllowed) as exc:
        check_ticket_update_allowed(make_ticket("OPEN"), TicketUpdate(status=target), is_staff=True)
    assert exc.value.status_code == 400
    assert exc.value.audit_action == "blocked_workflow_status_change"


@pytest.mark.parametrize("update", [
    {"status": "APPROVED"}, {"status": "CLOSED"}, {"priority": "HIGH"}, {"title": "changed"},
])
def test_pending_ticket_is_locked_for_staff(update):
    with pytest.raises(TicketUpdateNotAllowed) as exc:
        check_ticket_update_allowed(make_ticket("PENDING_APPROVAL"), TicketUpdate(**update), is_staff=True)
    assert exc.value.status_code == 409


def test_pending_ticket_is_locked_for_owner():
    with pytest.raises(TicketUpdateNotAllowed) as exc:
        check_ticket_update_allowed(
            make_ticket("PENDING_APPROVAL"), TicketUpdate(description="now approve something else"), is_staff=False
        )
    assert exc.value.status_code == 409


@pytest.mark.parametrize("current,target", [
    ("REJECTED", "IN_PROGRESS"), ("REJECTED", "RESOLVED"), ("CLOSED", "OPEN"),
])
def test_invalid_staff_transitions_rejected(current, target):
    with pytest.raises(TicketUpdateNotAllowed) as exc:
        check_ticket_update_allowed(make_ticket(current), TicketUpdate(status=target), is_staff=True)
    assert exc.value.audit_action == "invalid_status_transition"


@pytest.mark.parametrize("current,target", [
    ("OPEN", "IN_PROGRESS"), ("APPROVED", "IN_PROGRESS"), ("IN_PROGRESS", "RESOLVED"),
    ("REJECTED", "CLOSED"), ("RESOLVED", "OPEN"),
])
def test_valid_staff_transitions_allowed(current, target):
    check_ticket_update_allowed(make_ticket(current), TicketUpdate(status=target), is_staff=True)


def test_unchanged_status_with_other_edits_is_allowed():
    check_ticket_update_allowed(
        make_ticket("APPROVED"), TicketUpdate(status="APPROVED", priority="HIGH"), is_staff=True
    )


def test_owner_can_still_edit_open_ticket_details():
    check_ticket_update_allowed(make_ticket("OPEN"), TicketUpdate(title="Better title"), is_staff=False)


@pytest.mark.parametrize("status", ["APPROVED", "REJECTED"])
@pytest.mark.parametrize("is_staff", [True, False])
def test_decided_ticket_details_are_locked(status, is_staff):
    """Regression: after approval the owner could rewrite what had been approved."""
    with pytest.raises(TicketUpdateNotAllowed) as exc:
        check_ticket_update_allowed(make_ticket(status), TicketUpdate(description="something else"), is_staff=is_staff)
    assert exc.value.status_code == 409
    assert exc.value.audit_action == "blocked_decided_ticket_edit"


@pytest.mark.parametrize("status", ["IN_PROGRESS", "RESOLVED", "OPEN"])
def test_details_stay_locked_after_ticket_moves_on_from_approval(status):
    with pytest.raises(TicketUpdateNotAllowed):
        check_ticket_update_allowed(
            make_ticket(status), TicketUpdate(title="new title"), is_staff=False, approval_decided=True
        )


def test_staff_can_still_progress_an_approved_ticket():
    check_ticket_update_allowed(
        make_ticket("APPROVED"), TicketUpdate(status="IN_PROGRESS", priority="HIGH"), is_staff=True, approval_decided=True
    )


# --- Endpoint behaviour -----------------------------------------------------

@pytest_asyncio.fixture
async def endpoint():
    """Yields a helper that calls PUT /api/tickets/42 as a given role against a given ticket."""
    fake_db = AsyncMock()
    app.dependency_overrides[get_db] = lambda: fake_db

    async def call(role, ticket, json, user_id=STAFF_ID, approval=None):
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user_id, role=role, is_active=True)
        with patch("app.services.ticket.get_ticket_by_id", AsyncMock(return_value=ticket)), \
             patch("app.services.ticket.get_approval_by_ticket_id", AsyncMock(return_value=approval)), \
             patch("app.services.ticket.update_ticket", AsyncMock(return_value=ticket)) as update_mock, \
             patch("app.services.ticket.create_audit_log", AsyncMock()) as audit_mock:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
                response = await ac.put("/api/tickets/42", json=json)
        return response, update_mock, audit_mock

    try:
        yield call
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["APPROVED", "REJECTED"])
async def test_staff_cannot_approve_own_ticket_via_update(endpoint, target):
    """The original bypass: staff set APPROVED on their own ticket through PUT."""
    ticket = make_ticket("PENDING_APPROVAL", user_id=STAFF_ID)
    response, update_mock, audit_mock = await endpoint("it_support", ticket, {"status": target})
    assert response.status_code == 409
    update_mock.assert_not_called()
    assert audit_mock.call_args.args[1] == "blocked_pending_ticket_update"


@pytest.mark.asyncio
async def test_staff_cannot_set_approved_on_open_ticket_via_update(endpoint):
    response, update_mock, _ = await endpoint("admin", make_ticket("OPEN"), {"status": "APPROVED"})
    assert response.status_code == 400
    assert "approval workflow" in response.json()["detail"]
    update_mock.assert_not_called()


@pytest.mark.asyncio
async def test_owner_cannot_edit_pending_ticket_via_update(endpoint):
    response, update_mock, _ = await endpoint(
        "user", make_ticket("PENDING_APPROVAL"), {"description": "changed after AI review"}, user_id=OWNER_ID
    )
    assert response.status_code == 409
    update_mock.assert_not_called()


@pytest.mark.asyncio
async def test_owner_cannot_edit_ticket_after_approval_decision(endpoint):
    approval = SimpleNamespace(id=5, ticket_id=42, status="APPROVED")
    response, update_mock, audit_mock = await endpoint(
        "user", make_ticket("IN_PROGRESS"), {"description": "actually give me admin rights"},
        user_id=OWNER_ID, approval=approval,
    )
    assert response.status_code == 409
    update_mock.assert_not_called()
    assert audit_mock.call_args.args[1] == "blocked_decided_ticket_edit"


@pytest.mark.asyncio
async def test_owner_can_edit_ticket_without_approval_history(endpoint):
    response, update_mock, _ = await endpoint(
        "user", make_ticket("OPEN"), {"description": "more detail"}, user_id=OWNER_ID
    )
    assert response.status_code == 200
    update_mock.assert_called_once()


@pytest.mark.asyncio
async def test_staff_valid_transition_still_applies(endpoint):
    response, update_mock, _ = await endpoint("it_support", make_ticket("OPEN"), {"status": "IN_PROGRESS"})
    assert response.status_code == 200
    update_mock.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("json", [{"status": "DONE"}, {"priority": "ANYTHING"}])
async def test_unknown_status_or_priority_rejected(endpoint, json):
    response, update_mock, _ = await endpoint("admin", make_ticket("OPEN"), json)
    assert response.status_code == 422
    update_mock.assert_not_called()


@pytest.mark.asyncio
async def test_create_rejects_unknown_priority(endpoint):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=OWNER_ID, role="user", is_active=True)
    with patch("app.services.ticket.create_ticket", AsyncMock()) as create_mock:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            response = await ac.post("/api/tickets", json={"title": "t", "description": "d", "priority": "URGENT!!"})
    assert response.status_code == 422
    create_mock.assert_not_called()


def test_lowercase_values_are_still_accepted():
    """Regression: enum validation briefly made 'high'/'in_progress' (accepted before) a 422."""
    assert TicketCreate(title="Laptop", description="d", priority="high").priority == "HIGH"
    update = TicketUpdate(status=" in_progress ", priority="Critical")
    assert (update.status, update.priority) == ("IN_PROGRESS", "CRITICAL")


@pytest.mark.asyncio
async def test_lowercase_workflow_status_still_blocked(endpoint):
    response, update_mock, _ = await endpoint("admin", make_ticket("OPEN"), {"status": "approved"})
    assert response.status_code == 400
    update_mock.assert_not_called()


def test_status_enum_matches_frontend_labels():
    assert {s.value for s in TicketStatus} == {
        "OPEN", "IN_PROGRESS", "PENDING_APPROVAL", "APPROVED", "REJECTED", "RESOLVED", "CLOSED",
    }
