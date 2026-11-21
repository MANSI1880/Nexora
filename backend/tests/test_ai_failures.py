"""Regression tests: AI outages must not create tickets or be reported as successful.

No database or network is used: the LLM, vector store, auth and persistence are faked.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from langchain_core.runnables import RunnableLambda

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

from app.main import app
from app.auth.dependencies import get_current_user
from app.database.connection import get_db
from app.agents.errors import AIUnavailableError, AI_UNAVAILABLE_STATUS, LLM_ERROR, NOT_CONFIGURED, RETRIEVAL_ERROR
from app.agents.orchestrator import get_llm, process_chat_request
from app.agents.router import route_intent
from app.rag.retriever import clear_vector_store_cache


def classifier_llm(behaviour):
    """A fake LLM whose structured-output runnable runs `behaviour` on the prompt value."""
    llm = MagicMock()
    llm.with_structured_output.return_value = RunnableLambda(behaviour)
    return llm


def raise_(exc):
    def _raise(_):
        raise exc
    return _raise


@pytest.fixture(autouse=True)
def fresh_vector_store_cache():
    clear_vector_store_cache()
    yield
    clear_vector_store_cache()


# --- Orchestrator -----------------------------------------------------------

def test_missing_api_key_reports_not_configured(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with patch("app.agents.orchestrator.ChatGoogleGenerativeAI") as llm_cls:
        result = process_chat_request("My VPN is broken")
    llm_cls.assert_not_called()
    assert result["status"] == AI_UNAVAILABLE_STATUS
    assert result["error"] == NOT_CONFIGURED
    assert result["action"] is None


def test_llm_calls_are_bounded_by_default(monkeypatch):
    """Regression: the client defaulted to no timeout and 6 retries, so outages hung requests."""
    monkeypatch.setattr("app.agents.orchestrator.get_gemini_api_key", lambda: "fake-key-client-is-not-called")
    monkeypatch.delenv("GEMINI_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("GEMINI_MAX_RETRIES", raising=False)
    llm = get_llm()
    assert llm.timeout == 20.0
    assert llm.max_retries == 1


def test_llm_bounds_are_configurable(monkeypatch):
    monkeypatch.setattr("app.agents.orchestrator.get_gemini_api_key", lambda: "fake-key-client-is-not-called")
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("GEMINI_MAX_RETRIES", "0")
    llm = get_llm()
    assert (llm.timeout, llm.max_retries) == (5.0, 0)


def test_router_llm_failure_is_not_treated_as_unknown_intent():
    """Regression: an LLM exception used to become intent=unknown -> needs_escalation -> ticket."""
    failing_llm = classifier_llm(raise_(RuntimeError("429 quota exceeded")))
    with patch("app.agents.orchestrator.get_llm", return_value=failing_llm):
        result = process_chat_request("My VPN is broken")
    assert result["status"] == AI_UNAVAILABLE_STATUS
    assert result["error"] == LLM_ERROR
    assert result["status"] != "needs_escalation"


def test_route_intent_raises_on_llm_error():
    failing_llm = classifier_llm(raise_(TimeoutError()))
    with pytest.raises(AIUnavailableError) as exc:
        route_intent({"user_message": "hi"}, failing_llm)
    assert exc.value.reason == LLM_ERROR


def test_unrecognised_intent_is_treated_as_unknown():
    llm = classifier_llm(lambda _: SimpleNamespace(intent="delete_all_users", confidence=0.99))
    assert route_intent({"user_message": "x"}, llm) == {"intent": "unknown", "confidence": 0.0}


def test_recognised_intent_passes_through():
    llm = classifier_llm(lambda _: SimpleNamespace(intent="vpn_troubleshooting", confidence=0.93))
    assert route_intent({"user_message": "x"}, llm) == {"intent": "vpn_troubleshooting", "confidence": 0.93}


@patch("app.agents.orchestrator.route_intent", return_value={"intent": "vpn_troubleshooting", "confidence": 0.95})
@patch("app.agents.orchestrator.get_llm", MagicMock())
def test_rag_retrieval_failure_is_not_reported_as_resolved(_route):
    with patch("app.rag.retriever.get_vector_store", return_value=None):
        result = process_chat_request("My VPN is broken")
    assert result["status"] == AI_UNAVAILABLE_STATUS
    assert result["error"] == RETRIEVAL_ERROR
    assert result["response"] == ""


@patch("app.agents.orchestrator.route_intent", return_value={"intent": "vpn_troubleshooting", "confidence": 0.95})
def test_rag_generation_failure_is_reported(_route):
    # A relevant chunk is found, so the LLM is called (and fails). With no relevant chunk the
    # workflow returns no_match without calling the LLM at all (see test_wave1_outcomes.py).
    store = MagicMock()
    store.as_retriever.return_value.invoke.return_value = [
        SimpleNamespace(page_content="Restart the VPN client.", metadata={"title": "VPN Troubleshooting Guide"})
    ]
    llm = MagicMock()
    llm.invoke.side_effect = RuntimeError("503 from provider")
    llm.side_effect = RuntimeError("503 from provider")
    with patch("app.agents.orchestrator.get_llm", return_value=llm), \
         patch("app.rag.retriever.get_vector_store", return_value=store):
        result = process_chat_request("My VPN is broken")
    assert result["status"] == AI_UNAVAILABLE_STATUS
    assert result["error"] == LLM_ERROR


def test_unexpected_workflow_crash_is_contained():
    with patch("app.agents.orchestrator.app_workflow") as workflow:
        workflow.invoke.side_effect = KeyError("boom")
        result = process_chat_request("hello")
    assert result["status"] == AI_UNAVAILABLE_STATUS


# --- Chat endpoint ----------------------------------------------------------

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


def ai_result(status, **extra):
    return {"response": "", "intent": "unknown", "confidence": 0.0, "sources": [], "ticket_id": None,
            "action": None, "status": status, "error": None, **extra}


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [NOT_CONFIGURED, LLM_ERROR, RETRIEVAL_ERROR])
async def test_chat_returns_structured_503_and_creates_no_ticket(chat_client, reason):
    with patch("app.api.chat.process_chat_request", return_value=ai_result(AI_UNAVAILABLE_STATUS, error=reason)), \
         patch("app.services.ticket.create_ticket", AsyncMock()) as create_ticket:
        response = await chat_client.post("/api/chat", json={"message": "My VPN is broken"})
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["code"] == "AI_UNAVAILABLE"
    assert detail["reason"] == reason
    assert "no ticket was created" in detail["message"]
    create_ticket.assert_not_called()


@pytest.mark.asyncio
async def test_chat_with_missing_key_end_to_end_creates_no_ticket(chat_client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with patch("app.services.ticket.create_ticket", AsyncMock()) as create_ticket:
        response = await chat_client.post("/api/chat", json={"message": "I need a new laptop"})
    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == NOT_CONFIGURED
    create_ticket.assert_not_called()


@pytest.mark.asyncio
async def test_resolved_answer_with_stray_action_creates_no_ticket(chat_client):
    """Only workflow outcomes create tickets, not the mere presence of an action field."""
    result = ai_result("resolved", action="something", response="Try reconnecting.")
    with patch("app.api.chat.process_chat_request", return_value=result), \
         patch("app.services.ticket.create_ticket", AsyncMock()) as create_ticket:
        response = await chat_client.post("/api/chat", json={"message": "VPN?"})
    assert response.status_code == 200
    create_ticket.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,expected_status", [("pending_approval", "PENDING_APPROVAL"), ("escalated", "OPEN")])
async def test_escalation_outcomes_still_create_tickets(chat_client, outcome, expected_status):
    result = ai_result(outcome, intent="hardware_request", confidence=0.9)
    with patch("app.api.chat.process_chat_request", return_value=result), \
         patch("app.services.ticket.create_ticket", AsyncMock(return_value=SimpleNamespace(id=99))) as create_ticket, \
         patch("app.services.ticket.create_audit_log", AsyncMock()):
        response = await chat_client.post("/api/chat", json={"message": "I need a new laptop"})
    assert response.status_code == 200
    assert response.json()["ticket_id"] == "99"
    assert create_ticket.call_args.kwargs["status"] == expected_status
