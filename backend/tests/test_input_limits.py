"""Wave 1 input validation: field lengths, empty values, and request body size (413)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.auth.dependencies import get_current_user
from app.database.connection import get_db
from app.main import app
from app.schemas.chat import MESSAGE_MAX_LENGTH
from app.schemas.ticket import DESCRIPTION_MAX_LENGTH, TITLE_MAX_LENGTH
from app.security.request_limits import DEFAULT_MAX_REQUEST_BODY_BYTES

CREATED = SimpleNamespace(id=1, title="Printer jammed", description="d", priority="MEDIUM", status="OPEN",
                          user_id=7, created_at="2026-01-01T00:00:00", updated_at="2026-01-01T00:00:00")


@pytest_asyncio.fixture
async def client():
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7, role="user", is_active=True)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def ai_ok():
    return patch("app.api.chat.process_chat_request", return_value={
        "response": "ok", "intent": "vpn_troubleshooting", "confidence": 0.9, "sources": [],
        "ticket_id": None, "action": None, "status": "resolved", "error": None})


def validation_messages(response):
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list) and all({"loc", "msg"} <= set(item) for item in detail)
    return " ".join(item["msg"] for item in detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["", "   ", "\n\t", "x" * (MESSAGE_MAX_LENGTH + 1)])
async def test_invalid_chat_messages_rejected_before_ai(client, message):
    with ai_ok() as ai:
        response = await client.post("/api/chat", json={"message": message})
    validation_messages(response)
    ai.assert_not_called()


@pytest.mark.asyncio
async def test_longest_allowed_chat_message_accepted(client):
    with ai_ok():
        assert (await client.post("/api/chat", json={"message": "x" * MESSAGE_MAX_LENGTH})).status_code == 200


@pytest.mark.asyncio
async def test_conversation_id_is_bounded(client):
    with ai_ok():
        validation_messages(await client.post("/api/chat", json={"message": "hi", "conversation_id": "c" * 101}))


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"title": "", "description": "d"},
    {"title": "     ", "description": "d"},
    {"title": "ab", "description": "d"},
    {"title": "x" * (TITLE_MAX_LENGTH + 1), "description": "d"},
    {"title": "Printer jammed", "description": ""},
    {"title": "Printer jammed", "description": "   "},
    {"title": "Printer jammed", "description": "x" * (DESCRIPTION_MAX_LENGTH + 1)},
])
async def test_invalid_ticket_fields_rejected(client, body):
    with patch("app.services.ticket.create_ticket", AsyncMock(return_value=CREATED)) as create:
        validation_messages(await client.post("/api/tickets", json=body))
    create.assert_not_called()


@pytest.mark.asyncio
async def test_ticket_titles_are_trimmed_and_normal_requests_still_work(client):
    with patch("app.services.ticket.create_ticket", AsyncMock(return_value=CREATED)) as create:
        response = await client.post("/api/tickets", json={"title": "  Printer jammed  ", "description": "Tray 2", "priority": "high"})
    assert response.status_code == 201
    sent = create.call_args.args[1]
    assert (sent.title, sent.description, sent.priority) == ("Printer jammed", "Tray 2", "HIGH")


@pytest.mark.asyncio
async def test_ticket_update_fields_are_validated(client):
    validation_messages(await client.put("/api/tickets/1", json={"title": "  "}))


@pytest.mark.asyncio
async def test_oversized_body_rejected_with_413(client):
    huge = {"message": "x" * (DEFAULT_MAX_REQUEST_BODY_BYTES + 10)}
    with ai_ok() as ai:
        response = await client.post("/api/chat", json=huge)
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "REQUEST_TOO_LARGE"
    ai.assert_not_called()


@pytest.mark.asyncio
async def test_oversized_streamed_body_without_content_length_rejected(client):
    async def chunks():
        for _ in range(DEFAULT_MAX_REQUEST_BODY_BYTES // 1024 + 4):
            yield b"x" * 1024

    with ai_ok() as ai:
        response = await client.post("/api/chat", content=chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    ai.assert_not_called()


@pytest.mark.asyncio
async def test_largest_legitimate_ticket_fits_the_body_limit(client):
    """Worst case: maximum lengths of emoji, \\u-escaped by the client (12 bytes per character)."""
    import json
    body = json.dumps({"title": "😀" * TITLE_MAX_LENGTH, "description": "😀" * DESCRIPTION_MAX_LENGTH}, ensure_ascii=True)
    assert len(body.encode()) < DEFAULT_MAX_REQUEST_BODY_BYTES
    with patch("app.services.ticket.create_ticket", AsyncMock(return_value=CREATED)):
        response = await client.post("/api/tickets", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 201
