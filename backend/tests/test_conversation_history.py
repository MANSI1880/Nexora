import pytest
import pytest_asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from httpx import AsyncClient, ASGITransport
from datetime import datetime, timezone

from app.main import app
from app.auth.dependencies import get_current_user
from app.database.connection import get_db
from app.models.conversation import Conversation, ChatMessage
from app.schemas.chat import ChatResponse

@pytest_asyncio.fixture
async def mock_chat_client():
    mock_db = AsyncMock()
    mock_user = SimpleNamespace(id=42, username="testuser", role="user", is_active=True)
    
    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[get_current_user] = lambda: mock_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac, mock_db, mock_user
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)

@pytest.mark.asyncio
async def test_chat_creates_new_conversation_when_none_provided(mock_chat_client):
    client, mock_db, mock_user = mock_chat_client

    ai_result = {
        "response": "Here is help with your VPN.",
        "intent": "vpn_troubleshooting",
        "confidence": 0.95,
        "sources": ["vpn.md"],
        "ticket_id": None,
        "action": None,
        "status": "resolved"
    }

    with patch("app.api.chat.process_chat_request", return_value=ai_result):
        resp = await client.post("/api/chat", json={"message": "My VPN does not work"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["response"] == "Here is help with your VPN."
    assert data["conversation_id"] is not None
    assert mock_db.commit.called

@pytest.mark.asyncio
async def test_chat_rejects_foreign_conversation(mock_chat_client):
    client, mock_db, mock_user = mock_chat_client

    mock_scalars = MagicMock()
    mock_scalars.first.return_value = None
    mock_exec = MagicMock()
    mock_exec.scalars.return_value = mock_scalars
    mock_db.execute.return_value = mock_exec

    resp = await client.post(
        "/api/chat",
        json={"message": "Hello", "conversation_id": "foreign-uuid-999"}
    )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Conversation not found"

@pytest.mark.asyncio
async def test_chat_idempotency_returns_cached_reply(mock_chat_client):
    client, mock_db, mock_user = mock_chat_client

    existing_conv = Conversation(id="conv-1", user_id=42, title="VPN issue")
    existing_reply = ChatMessage(
        id=10,
        conversation_id="conv-1",
        role="assistant",
        content="Cached reply to prevent duplicate submission",
        intent="vpn_troubleshooting",
        status="resolved"
    )

    with patch("app.api.chat._get_user_conversation", AsyncMock(return_value=existing_conv)), \
         patch("app.api.chat._get_duplicate_reply", AsyncMock(return_value=ChatResponse(
             response="Cached reply to prevent duplicate submission",
             intent="vpn_troubleshooting",
             confidence=0.9,
             sources=[],
             ticket_id=None,
             action=None,
             status="resolved",
             conversation_id="conv-1"
         ))), \
         patch("app.api.chat.process_chat_request") as mock_ai:

        resp = await client.post(
            "/api/chat",
            json={
                "message": "VPN issue",
                "conversation_id": "conv-1",
                "client_message_id": "client-idem-123"
            }
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["response"] == "Cached reply to prevent duplicate submission"
    assert data["conversation_id"] == "conv-1"
    mock_ai.assert_not_called()

@pytest.mark.asyncio
async def test_get_history_user_isolation_and_ordering(mock_chat_client):
    client, mock_db, mock_user = mock_chat_client

    existing_conv = Conversation(id="conv-1", user_id=42, title="Test Conv")
    msg1 = ChatMessage(id=1, conversation_id="conv-1", role="user", content="msg 1", created_at=datetime.now(timezone.utc))
    msg2 = ChatMessage(id=2, conversation_id="conv-1", role="assistant", content="reply 1", created_at=datetime.now(timezone.utc))

    with patch("app.api.chat._get_user_conversation", AsyncMock(return_value=existing_conv)):
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [msg1, msg2]
        mock_exec = MagicMock()
        mock_exec.scalars.return_value = mock_scalars
        mock_db.execute.return_value = mock_exec

        resp = await client.get("/api/chat/history?conversation_id=conv-1")

    assert resp.status_code == 200
    msgs = resp.json()
    assert len(msgs) == 2
    assert msgs[0]["content"] == "msg 1"
    assert msgs[1]["content"] == "reply 1"

@pytest.mark.asyncio
async def test_get_history_not_found_for_unauthorized_conversation(mock_chat_client):
    client, mock_db, mock_user = mock_chat_client

    with patch("app.api.chat._get_user_conversation", AsyncMock(return_value=None)):
        resp = await client.get("/api/chat/history?conversation_id=foreign-conv")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Conversation not found"

@pytest.mark.asyncio
async def test_list_conversations_user_isolation(mock_chat_client):
    client, mock_db, mock_user = mock_chat_client

    now = datetime.now(timezone.utc)
    conv1 = Conversation(id="conv-1", user_id=42, title="First Conversation", created_at=now, updated_at=now)

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [conv1]
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars
    mock_db.execute.return_value = mock_result
    mock_db.scalar = AsyncMock(return_value=4)

    resp = await client.get("/api/chat/conversations")
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert items[0]["id"] == "conv-1"
    assert items[0]["title"] == "First Conversation"
    assert items[0]["message_count"] == 4

@pytest.mark.asyncio
async def test_delete_conversation_user_isolation(mock_chat_client):
    client, mock_db, mock_user = mock_chat_client

    # Foreign conversation returns 404
    with patch("app.api.chat._get_user_conversation", AsyncMock(return_value=None)):
        resp = await client.delete("/api/chat/conversations/foreign-conv")
    assert resp.status_code == 404

    # Own conversation returns 204
    own_conv = Conversation(id="own-conv", user_id=42, title="My Conv")
    with patch("app.api.chat._get_user_conversation", AsyncMock(return_value=own_conv)):
        resp = await client.delete("/api/chat/conversations/own-conv")
    assert resp.status_code == 204
    assert mock_db.delete.called
    assert mock_db.commit.called
