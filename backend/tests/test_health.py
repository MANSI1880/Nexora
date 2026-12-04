import pytest
from httpx import AsyncClient, ASGITransport
from unittest.mock import patch, AsyncMock

from app.main import app, get_cors_origin_regex, get_cors_origins

@pytest.mark.asyncio
async def test_health_endpoint_success():
    with patch("app.main.AsyncSessionLocal") as mock_session_local:
        mock_session = AsyncMock()
        mock_session_local.return_value = mock_session

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            response = await ac.get("/health")
            assert response.status_code == 200
            assert response.json() == {"status": "healthy", "database": "connected"}

@pytest.mark.db
@pytest.mark.asyncio
async def test_health_endpoint_live_db_probing():
    # Tests un-mocked live probe against the configured database
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await ac.get("/health")
        assert response.status_code in [200, 503]
        if response.status_code == 200:
            assert response.json() == {"status": "healthy", "database": "connected"}
        else:
            assert response.json() == {"status": "unhealthy", "database": "disconnected"}


@pytest.mark.asyncio
async def test_health_endpoint_db_failure():
    with patch("app.main.AsyncSessionLocal") as mock_session_local:
        mock_session = AsyncMock()
        mock_session.__aenter__.side_effect = Exception("DB Connection Refused")
        mock_session_local.return_value = mock_session

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            response = await ac.get("/health")
            assert response.status_code == 503
            data = response.json()
            assert data == {"status": "unhealthy", "database": "disconnected"}
            # Ensure internal error message is not leaked in response
            assert "DB Connection Refused" not in str(data)

def test_cors_default_fallback():
    assert get_cors_origins(None) == ["http://localhost:3000", "http://127.0.0.1:3000"]
    assert get_cors_origins("") == ["http://localhost:3000", "http://127.0.0.1:3000"]
    assert get_cors_origins("   ") == ["http://localhost:3000", "http://127.0.0.1:3000"]

def test_cors_custom_origins():
    origins = get_cors_origins("https://nexora.vercel.app, https://app.nexora.com")
    assert origins == ["https://nexora.vercel.app", "https://app.nexora.com"]

def test_cors_excludes_wildcard_origin():
    # Disallowing wildcard when credentials enabled
    assert get_cors_origins("*") == ["http://localhost:3000", "http://127.0.0.1:3000"]
    origins_mixed = get_cors_origins("https://nexora.vercel.app, *, https://app.nexora.com")
    assert origins_mixed == ["https://nexora.vercel.app", "https://app.nexora.com"]

def test_cors_normalizes_bare_render_hostnames():
    assert get_cors_origins("nexora-frontend.onrender.com") == ["https://nexora-frontend.onrender.com"]
    assert get_cors_origins("nexora-frontend.onrender.com/, http://localhost:3000/") == [
        "https://nexora-frontend.onrender.com",
        "http://localhost:3000",
    ]

def test_cors_origin_regex():
    import re
    from app.main import DEFAULT_PROD_CORS_ORIGIN_REGEX

    assert get_cors_origin_regex(None, environment="development") is None
    assert get_cors_origin_regex("   ", environment="development") is None
    assert get_cors_origin_regex(None, environment="production") == DEFAULT_PROD_CORS_ORIGIN_REGEX
    assert (
        get_cors_origin_regex(r"^https://([a-z0-9-]+\.vercel\.app|nexora-frontend(-[a-z0-9]+)?\.onrender\.com)$")
        == DEFAULT_PROD_CORS_ORIGIN_REGEX
    )
    pattern = re.compile(DEFAULT_PROD_CORS_ORIGIN_REGEX)
    assert pattern.match("https://nexora.vercel.app")
    assert pattern.match("https://nexora-git-main-mansi1880.vercel.app")
    assert pattern.match("https://nexora-frontend.onrender.com")
    assert pattern.match("https://nexora-frontend-a1b2.onrender.com")
    assert not pattern.match("https://evil.com")
    assert not pattern.match("https://evil.onrender.com")


def test_normalize_database_url_for_neon_and_local():
    from app.database.connection import _normalize_database_url

    url, args = _normalize_database_url(
        "postgresql://user:secret@ep-demo.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    assert url == "postgresql+asyncpg://user:secret@ep-demo.aws.neon.tech/neondb"
    assert args == {"ssl": "require"}

    url_pg, args_pg = _normalize_database_url("postgres://user:secret@host/db?sslmode=require&timeout=5")
    assert url_pg == "postgresql+asyncpg://user:secret@host/db?timeout=5"
    assert args_pg == {"timeout": 5.0, "ssl": "require"}

    local_url, local_args = _normalize_database_url("postgresql+asyncpg://user:pass@localhost:5432/nexora_db")
    assert local_url == "postgresql+asyncpg://user:pass@localhost:5432/nexora_db"
    assert local_args == {}

def test_schemas_serialize_naive_datetimes_as_utc_z():
    from datetime import datetime
    from app.schemas.chat import ChatMessageItem, ConversationSummary
    from app.schemas.ticket import ApprovalResponse, TicketResponse
    from app.schemas.user import UserResponse

    naive = datetime(2026, 12, 4, 11, 0, 0)
    ticket_json = TicketResponse(
        id=1, title="VPN", description="Help", priority="MEDIUM", status="OPEN", user_id=1,
        created_at=naive, updated_at=naive
    ).model_dump_json()
    approval_json = ApprovalResponse(
        id=1, ticket_id=1, approver_id=2, status="APPROVED", created_at=naive, updated_at=naive
    ).model_dump_json()
    user_json = UserResponse(
        id=1, username="user0001", email="user0001@gla.ac.in", role="user", is_active=True, created_at=naive
    ).model_dump_json()
    msg_json = ChatMessageItem(
        id=1, conversation_id="c1", role="assistant", content="Hi", created_at=naive
    ).model_dump_json()
    conv_json = ConversationSummary(
        id="c1", title="VPN", created_at=naive, updated_at=naive
    ).model_dump_json()

    for payload in (ticket_json, approval_json, user_json, msg_json, conv_json):
        assert "2026-12-04T11:00:00Z" in payload
