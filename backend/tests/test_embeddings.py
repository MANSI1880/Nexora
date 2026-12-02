"""Tests for the bounded Gemini embeddings adapter.

The real google-genai SDK runs against an in-process httpx.MockTransport (passed through the
SDK's public HttpOptions.client_args), so timeouts, retries and error mapping are exercised
for real without any network access or real credentials.
"""
import functools
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.agents.errors import AIUnavailableError, RETRIEVAL_ERROR
from app.auth.dependencies import get_current_user
from app.database.connection import get_db
from app.main import app
from app.rag import retriever
from app.rag.embeddings import BoundedGeminiEmbeddings

FAKE_KEY = "fake-key-mock-transport-only"


class FakeGemini:
    """Records requests and answers with scripted responses (callables or httpx.Response)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return step(request) if callable(step) else step

    @property
    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


def ok(request):
    body = json.loads(request.content)
    n = len(body["requests"]) if "requests" in body else 1
    return httpx.Response(200, json={"embeddings": [{"values": [float(i), 0.5]} for i in range(n)]})


def status(code):
    return httpx.Response(code, json={"error": {"code": code, "message": "scripted", "status": "SCRIPTED"}})


def timeout(request):
    raise httpx.ReadTimeout("scripted timeout", request=request)


def adapter(fake, **kwargs):
    kwargs.setdefault("timeout_seconds", 3.0)
    kwargs.setdefault("max_retries", 1)
    return BoundedGeminiEmbeddings(
        api_key=FAKE_KEY, retry_initial_delay=0.01, client_args={"transport": httpx.MockTransport(fake)}, **kwargs
    )


# --- Adapter ----------------------------------------------------------------

def test_successful_embedding_sends_one_item_per_text_with_bounded_timeout():
    fake = FakeGemini(ok)
    vectors = adapter(fake).embed_documents(["vpn", "email", "password"])
    assert vectors == [[0.0, 0.5], [1.0, 0.5], [2.0, 0.5]]
    [body] = fake.bodies
    assert [item["content"]["parts"][0]["text"] for item in body["requests"]] == ["vpn", "email", "password"]
    assert {item["taskType"] for item in body["requests"]} == {"RETRIEVAL_DOCUMENT"}
    # Regression: requests used to carry timeout=None (wait forever).
    assert fake.requests[0].extensions["timeout"] == {"connect": 3.0, "read": 3.0, "write": 3.0, "pool": 3.0}


def test_query_embedding_uses_query_task_type():
    fake = FakeGemini(ok)
    assert adapter(fake).embed_query("my vpn is down") == [0.0, 0.5]
    assert "RETRIEVAL_QUERY" in json.dumps(fake.bodies[0])


def test_large_inputs_are_batched():
    fake = FakeGemini(ok)
    assert len(adapter(fake).embed_documents([f"doc {i}" for i in range(205)])) == 205
    assert [len(b["requests"]) for b in fake.bodies] == [100, 100, 5]


def test_timeout_is_retried_then_reported_as_retrieval_error():
    fake = FakeGemini(timeout)
    with pytest.raises(AIUnavailableError) as exc:
        adapter(fake, max_retries=1).embed_query("q")
    assert exc.value.reason == RETRIEVAL_ERROR
    assert len(fake.requests) == 2


def test_non_retryable_provider_error_is_not_retried():
    fake = FakeGemini(status(400))
    with pytest.raises(AIUnavailableError):
        adapter(fake, max_retries=3).embed_query("q")
    assert len(fake.requests) == 1


@pytest.mark.parametrize("max_retries,expected_attempts", [(0, 1), (2, 3)])
def test_retry_limit_is_respected(max_retries, expected_attempts):
    fake = FakeGemini(status(503))
    with pytest.raises(AIUnavailableError):
        adapter(fake, max_retries=max_retries).embed_documents(["a"])
    assert len(fake.requests) == expected_attempts


def test_transient_error_recovers_within_retry_budget():
    fake = FakeGemini(status(503), ok)
    assert adapter(fake, max_retries=1).embed_query("q") == [0.0, 0.5]
    assert len(fake.requests) == 2


def test_incomplete_response_is_an_error():
    fake = FakeGemini(httpx.Response(200, json={"embeddings": [{"values": [1.0]}]}))
    with pytest.raises(AIUnavailableError):
        adapter(fake).embed_documents(["a", "b"])


def test_bounds_default_to_gemini_settings(monkeypatch):
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "7")
    monkeypatch.setenv("GEMINI_MAX_RETRIES", "0")
    fake = FakeGemini(status(503))
    embeddings = BoundedGeminiEmbeddings(
        api_key=FAKE_KEY, retry_initial_delay=0.01, client_args={"transport": httpx.MockTransport(fake)}
    )
    with pytest.raises(AIUnavailableError):
        embeddings.embed_query("q")
    assert len(fake.requests) == 1
    assert fake.requests[0].extensions["timeout"]["read"] == 7.0
    embeddings.close()


# --- RAG, chat and startup --------------------------------------------------

@pytest.fixture(autouse=True)
def fresh_vector_store_cache(monkeypatch):
    monkeypatch.setenv("ANONYMIZED_TELEMETRY", "False")
    retriever.clear_vector_store_cache()
    yield
    retriever.clear_vector_store_cache()


def use_fake_gemini(monkeypatch, fake):
    """Makes init_vector_store build the real adapter against the fake transport."""
    monkeypatch.setattr(retriever, "get_gemini_api_key", lambda: FAKE_KEY)
    monkeypatch.setattr(retriever, "BoundedGeminiEmbeddings", functools.partial(
        BoundedGeminiEmbeddings, retry_initial_delay=0.01, client_args={"transport": httpx.MockTransport(fake)},
    ))


def test_rag_reports_retrieval_error_when_query_embedding_fails(monkeypatch, tmp_path):
    (tmp_path / "vpn.md").write_text("Restart the VPN client and sign in again.", encoding="utf-8")
    fake = FakeGemini(ok, timeout)  # index builds, then every query embedding times out
    use_fake_gemini(monkeypatch, fake)
    store = retriever.init_vector_store(kb_dir=str(tmp_path))
    assert store is not None
    with patch.object(retriever, "get_vector_store", return_value=store):
        with pytest.raises(AIUnavailableError) as exc:
            retriever.get_rag_answer("vpn broken", "vpn_troubleshooting", MagicMock())
    assert exc.value.reason == RETRIEVAL_ERROR


def test_failed_index_build_returns_none_and_closes_client(monkeypatch, tmp_path):
    (tmp_path / "vpn.md").write_text("Restart the VPN client.", encoding="utf-8")
    closed = []

    class Tracking(BoundedGeminiEmbeddings):
        def close(self):
            closed.append(True)
            super().close()

    monkeypatch.setattr(retriever, "get_gemini_api_key", lambda: FAKE_KEY)
    monkeypatch.setattr(retriever, "BoundedGeminiEmbeddings", functools.partial(
        Tracking, retry_initial_delay=0.01, client_args={"transport": httpx.MockTransport(FakeGemini(status(503)))},
    ))
    assert retriever.init_vector_store(kb_dir=str(tmp_path)) is None
    assert closed == [True]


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
async def test_startup_survives_embedding_failure_and_chat_creates_no_ticket(monkeypatch, chat_client):
    """Embedding outage at startup: the app still starts, and chat answers 503 without a ticket."""
    from app.main import lifespan

    use_fake_gemini(monkeypatch, FakeGemini(status(503)))
    async with lifespan(app):
        pass
    assert retriever._cached_vector_store is None

    with patch("app.agents.orchestrator.route_intent", return_value={"intent": "vpn_troubleshooting", "confidence": 0.95}), \
         patch("app.agents.orchestrator.get_llm", MagicMock()), \
         patch("app.services.ticket.create_ticket", AsyncMock()) as create_ticket:
        response = await chat_client.post("/api/chat", json={"message": "My VPN is broken"})
    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == RETRIEVAL_ERROR
    create_ticket.assert_not_called()
