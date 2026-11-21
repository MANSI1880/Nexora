"""Wave 1 product rules for chat outcomes.

  uncertain intent      -> needs_clarification, no ticket
  no relevant KB result -> no_match, no LLM call, no ticket
  explicit escalation   -> OPEN ticket
  privileged action     -> PENDING_APPROVAL ticket (nothing executed)
  AI unavailable        -> 503, no ticket (also covered in test_ai_failures.py)
"""
import uuid
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func
from sqlalchemy.future import select

from app.agents.orchestrator import CLARIFICATION_QUESTION, process_chat_request
from app.agents.router import DEFAULT_INTENT_CONFIDENCE_THRESHOLD
from app.auth.dependencies import get_current_user
from app.database.connection import AsyncSessionLocal, get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.ticket import Ticket
from app.models.user import User
from app.rag.retriever import NO_MATCH_ANSWER


def routed(intent, confidence=0.95):
    return patch("app.agents.orchestrator.route_intent", return_value={"intent": intent, "confidence": confidence})


def relevant_store(*docs):
    store = MagicMock()
    store.as_retriever.return_value.invoke.return_value = list(docs)
    return patch("app.rag.retriever.get_vector_store", return_value=store)


VPN_DOC = SimpleNamespace(
    page_content="Restart Cisco AnyConnect and sign in again.",
    metadata={"source": "/app/knowledge-base/vpn.md", "title": "VPN Troubleshooting Guide"},
)


# --- Workflow outcomes ------------------------------------------------------------------------------

@pytest.mark.parametrize("intent,confidence", [("unknown", 0.99), ("vpn_troubleshooting", 0.4), ("hardware_request", 0.69)])
def test_uncertain_intent_asks_for_clarification(intent, confidence):
    with routed(intent, confidence), patch("app.agents.orchestrator.get_llm", MagicMock()):
        result = process_chat_request("it's broken")
    assert result["status"] == "needs_clarification"
    assert result["response"] == CLARIFICATION_QUESTION
    assert result["action"] is None


def test_one_threshold_governs_routing(monkeypatch):
    with routed("hardware_request", DEFAULT_INTENT_CONFIDENCE_THRESHOLD), patch("app.agents.orchestrator.get_llm", MagicMock()):
        assert process_chat_request("I need a laptop")["status"] == "pending_approval"
    monkeypatch.setenv("INTENT_CONFIDENCE_THRESHOLD", "0.95")
    with routed("hardware_request", 0.9), patch("app.agents.orchestrator.get_llm", MagicMock()):
        assert process_chat_request("I need a laptop")["status"] == "needs_clarification"


def test_invalid_threshold_is_rejected(monkeypatch):
    monkeypatch.setenv("INTENT_CONFIDENCE_THRESHOLD", "7")
    with routed("vpn_troubleshooting"), patch("app.agents.orchestrator.get_llm", MagicMock()):
        # Misconfiguration surfaces as an AI failure (503), never as a silent default.
        assert process_chat_request("vpn")["status"] == "ai_unavailable"


def test_no_relevant_article_returns_no_match_without_calling_the_llm():
    get_llm = MagicMock()
    with routed("vpn_troubleshooting"), relevant_store(), patch("app.agents.orchestrator.get_llm", get_llm), \
         patch("app.agents.orchestrator.answer_from_documents") as answer:
        result = process_chat_request("How do I bake bread?")
    assert result["status"] == "no_match"
    assert result["response"] == NO_MATCH_ANSWER
    assert result["sources"] == []
    answer.assert_not_called()            # no answer-generation call
    assert get_llm.call_count == 1        # only the intent classifier's client was built


def test_relevant_article_is_answered_once_with_titles_not_paths():
    llm = MagicMock()
    llm.return_value = SimpleNamespace(content="Restart AnyConnect.")
    with routed("vpn_troubleshooting"), relevant_store(VPN_DOC, VPN_DOC), \
         patch("app.agents.orchestrator.get_llm", return_value=llm) as get_llm:
        result = process_chat_request("My VPN won't connect")
    assert result["status"] == "resolved"
    assert get_llm.call_count == 2        # classifier + answer
    assert llm.call_count == 1            # exactly one answer-generation call
    assert result["sources"] == ["VPN Troubleshooting Guide"]
    assert not any("/" in s or "\\" in s for s in result["sources"])


@pytest.mark.parametrize("intent", ["account_unlock", "software_access", "application_access", "hardware_request"])
def test_privileged_action_is_pending_approval_and_not_executed(intent):
    with routed(intent), patch("app.agents.orchestrator.get_llm", MagicMock()):
        result = process_chat_request("Please give me admin access to Jira")
    assert result["status"] == "pending_approval"
    assert result["action"] == intent
    assert "approve" in result["response"].lower()


def test_explicit_ticket_request_is_escalated():
    with routed("ticket_creation"), patch("app.agents.orchestrator.get_llm", MagicMock()):
        result = process_chat_request("Please open a ticket, I want to talk to a person")
    assert result["status"] == "escalated"


# --- Chat endpoint: which outcomes create tickets -----------------------------------------------------

@pytest_asyncio.fixture
async def chat_client():
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7, role="user", is_active=True)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["clarify", "no_match"])
async def test_clarification_and_no_match_create_no_ticket(chat_client, scenario):
    with ExitStack() as stack:
        if scenario == "clarify":
            stack.enter_context(routed("unknown", 0.2))
        else:
            stack.enter_context(routed("vpn_troubleshooting"))
            stack.enter_context(relevant_store())
        stack.enter_context(patch("app.agents.orchestrator.get_llm", MagicMock()))
        create_ticket = stack.enter_context(patch("app.services.ticket.create_ticket", AsyncMock()))
        response = await chat_client.post("/api/chat", json={"message": "help"})
    assert response.status_code == 200
    assert response.json()["status"] == ("needs_clarification" if scenario == "clarify" else "no_match")
    assert response.json()["ticket_id"] is None
    create_ticket.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("intent,expected", [("hardware_request", "PENDING_APPROVAL"), ("ticket_creation", "OPEN")])
async def test_ticketing_outcomes_create_the_right_ticket(chat_client, intent, expected):
    with routed(intent), patch("app.agents.orchestrator.get_llm", MagicMock()), \
         patch("app.services.ticket.create_ticket", AsyncMock(return_value=SimpleNamespace(id=41))) as create_ticket:
        response = await chat_client.post("/api/chat", json={"message": "I need a new laptop"})
    assert response.status_code == 200
    assert response.json()["ticket_id"] == "41"
    assert create_ticket.call_args.kwargs["status"] == expected


@pytest.mark.asyncio
async def test_escalation_request_validation(chat_client):
    assert (await chat_client.post("/api/chat/escalate", json={"message": "   "})).status_code == 422
    assert (await chat_client.post("/api/chat/escalate", json={"message": "x" * 4001})).status_code == 422


# --- Database-backed: real tickets, audit entries and duplicate protection ---------------------------

@pytest_asyncio.fixture
async def real_user():
    async with AsyncSessionLocal() as session:
        user = User(username=f"outcome_{uuid.uuid4().hex[:10]}", email=f"{uuid.uuid4().hex[:10]}@test.example",
                    hashed_password="x", role="user", is_active=True)
        session.add(user)
        await session.commit()
        await session.refresh(user)
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        yield user
    finally:
        app.dependency_overrides.pop(get_current_user, None)


async def ticket_count(user_id):
    async with AsyncSessionLocal() as session:
        return (await session.execute(select(func.count()).select_from(Ticket).where(Ticket.user_id == user_id))).scalar_one()


@pytest.mark.db
@pytest.mark.asyncio
async def test_privileged_request_persists_pending_ticket_with_audit(real_user):
    with routed("application_access"), patch("app.agents.orchestrator.get_llm", MagicMock()):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            response = await ac.post("/api/chat", json={"message": "I need admin access to Jira"})
    ticket_id = int(response.json()["ticket_id"])
    async with AsyncSessionLocal() as session:
        ticket = await session.get(Ticket, ticket_id)
        actions = (await session.execute(select(AuditLog.action).where(AuditLog.details.contains(f"ticket {ticket_id}")))).scalars().all()
    assert ticket.status == "PENDING_APPROVAL" and ticket.user_id == real_user.id
    assert "ai_ticket_created" in actions
    assert any(a == "ticket_created" for a in (await _ticket_created_actions(ticket_id)))


async def _ticket_created_actions(ticket_id):
    async with AsyncSessionLocal() as session:
        return (await session.execute(select(AuditLog.action).where(AuditLog.details.contains(f"Ticket {ticket_id} created")))).scalars().all()


@pytest.mark.db
@pytest.mark.asyncio
async def test_uncertain_message_creates_nothing_in_the_database(real_user):
    before = await ticket_count(real_user.id)
    with routed("unknown", 0.1), patch("app.agents.orchestrator.get_llm", MagicMock()):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            response = await ac.post("/api/chat", json={"message": "asdfgh"})
    assert response.json()["status"] == "needs_clarification"
    assert await ticket_count(real_user.id) == before


@pytest.mark.db
@pytest.mark.asyncio
async def test_explicit_escalation_creates_open_ticket_and_retries_do_not_duplicate(real_user):
    body = {"message": "My laptop won't boot after the update", "assistant_response": NO_MATCH_ANSWER}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        first = await ac.post("/api/chat/escalate", json=body)
        retry = await ac.post("/api/chat/escalate", json=body)
        different = await ac.post("/api/chat/escalate", json={"message": "Also my monitor flickers"})
    assert first.status_code == 201 and first.json()["duplicate"] is False
    assert retry.status_code == 200 and retry.json() == {**first.json(), "duplicate": True}
    assert different.status_code == 201 and different.json()["ticket_id"] != first.json()["ticket_id"]
    async with AsyncSessionLocal() as session:
        ticket = await session.get(Ticket, int(first.json()["ticket_id"]))
    assert ticket.status == "OPEN"
    assert "laptop won't boot" in ticket.description and NO_MATCH_ANSWER in ticket.description
    assert await ticket_count(real_user.id) == 2
