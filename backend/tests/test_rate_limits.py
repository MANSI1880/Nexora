"""Wave 1 rate limiting and AI quotas.

API-level tests use the in-memory limiter with tight limits so they need no database; the
Postgres limiter (the production store) has its own database-backed tests, including
persistence across separate engines and a separate process.
"""
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import isolation_guard
from app.auth.dependencies import get_current_user
from app.database.connection import get_db
from app.main import app
from app.models.rate_limit import RateLimitCounter
from app.security import rate_limit
from app.security.client_ip import resolve_client_ip, trusted_proxies
from app.security.rate_limit import (
    MemoryRateLimiter, PostgresRateLimiter, RateLimiterUnavailable, enforce, get_rate_limiter, subject_key,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest_asyncio.fixture
async def client():
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_rate_limiter, None)


def as_user(user_id=7):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user_id, role="user", is_active=True)


def assert_429(response, code="RATE_LIMITED", limit=None):
    assert response.status_code == 429
    detail = response.json()["detail"]
    assert detail["code"] == code
    if limit:
        assert detail["limit"] == limit
    assert detail["message"]
    assert detail["retry_after_seconds"] >= 1
    assert int(response.headers["Retry-After"]) == detail["retry_after_seconds"]


# --- Client IP resolution -------------------------------------------------------------------------

def test_forwarded_for_ignored_without_trusted_proxies():
    assert resolve_client_ip("198.51.100.7", "203.0.113.50", trusted_proxies("")) == "198.51.100.7"


def test_forwarded_for_ignored_from_untrusted_peer():
    networks = trusted_proxies("10.0.0.0/8")
    assert resolve_client_ip("198.51.100.7", "203.0.113.50", networks) == "198.51.100.7"


def test_forwarded_for_honoured_from_trusted_proxy():
    assert resolve_client_ip("10.0.0.5", "203.0.113.50", trusted_proxies("10.0.0.5")) == "203.0.113.50"


def test_spoofed_leftmost_hops_are_not_trusted():
    """A client can prepend anything; only the hop added by our own proxy chain counts."""
    networks = trusted_proxies("10.0.0.0/8")
    assert resolve_client_ip("10.0.0.5", "1.2.3.4, 203.0.113.50, 10.0.0.9", networks) == "203.0.113.50"


def test_malformed_forwarded_for_falls_back_to_peer():
    assert resolve_client_ip("10.0.0.5", "not-an-ip, 203.0.113.50", trusted_proxies("10.0.0.5")) == "10.0.0.5"


def test_malformed_trusted_proxies_config_fails_loudly():
    with pytest.raises(ValueError):
        trusted_proxies("10.0.0.0/8, nonsense")


# --- Configuration --------------------------------------------------------------------------------

def test_rule_override_and_validation(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_CHAT_USER", "5/30")
    rule = rate_limit.get_rule("chat_user")
    assert (rule.limit, rule.window_seconds) == (5, 30)
    monkeypatch.setenv("RATE_LIMIT_CHAT_USER", "lots")
    with pytest.raises(ValueError):
        rate_limit.get_rule("chat_user")


def test_memory_backend_refused_outside_tests(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(rate_limit, "is_test_process", lambda: False)
    with pytest.raises(RuntimeError, match="only allowed in tests"):
        rate_limit.build_rate_limiter()


def test_postgres_is_the_default_backend(monkeypatch):
    monkeypatch.delenv("RATE_LIMIT_BACKEND", raising=False)
    assert isinstance(rate_limit.build_rate_limiter(), PostgresRateLimiter)


def test_subject_is_hashed_in_keys():
    key = subject_key("login_username", "alice")
    assert key.startswith("login_username:") and "alice" not in key


# --- Limits on each endpoint ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_login_limited_by_ip_before_password_check(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_IP", "2/600")
    with patch("app.services.accounts.authenticate", AsyncMock(return_value=(None, False))) as auth, \
         patch("app.services.accounts.record_login", AsyncMock()):
        codes = [(await client.post("/api/auth/login", data={"username": f"u{i}", "password": "x" * 12})).status_code for i in range(3)]
        third = await client.post("/api/auth/login", data={"username": "u9", "password": "x" * 12})
    assert codes == [401, 401, 429]
    assert_429(third, limit="login_ip")
    assert auth.call_count == 2  # the limited attempts never reached bcrypt


@pytest.mark.asyncio
async def test_login_limited_by_normalized_username(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_USERNAME", "2/600")
    with patch("app.services.accounts.authenticate", AsyncMock(return_value=(None, False))), \
         patch("app.services.accounts.record_login", AsyncMock()):
        responses = [await client.post("/api/auth/login", data={"username": name, "password": "x" * 12})
                     for name in ("Alice", " alice", "ALICE ")]
    assert [r.status_code for r in responses] == [401, 401, 429]
    assert_429(responses[2], limit="login_username")


@pytest.mark.asyncio
async def test_rate_limited_login_looks_the_same_for_any_account(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_USERNAME", "1/600")
    with patch("app.services.accounts.authenticate", AsyncMock(return_value=(None, False))), \
         patch("app.services.accounts.record_login", AsyncMock()):
        for name in ("real_user", "ghost_user"):
            await client.post("/api/auth/login", data={"username": name, "password": "x" * 12})
        limited = [await client.post("/api/auth/login", data={"username": n, "password": "x" * 12}) for n in ("real_user", "ghost_user")]
    assert limited[0].json() == limited[1].json()


@pytest.mark.asyncio
async def test_registration_limited_by_ip(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REGISTER_IP", "1/3600")
    fake = SimpleNamespace(id=1, username="new_user", email="n@test.example", role="user", is_active=True,
                           created_at="2026-01-01T00:00:00")
    with patch("app.services.accounts.register_user", AsyncMock(return_value=fake)) as register:
        body = {"username": "new_user", "email": "n@test.example", "password": "x" * 12}
        first = await client.post("/api/auth/register", json=body)
        second = await client.post("/api/auth/register", json=body)
    assert first.status_code == 201
    assert_429(second, limit="register_ip")
    assert register.call_count == 1


@pytest.mark.asyncio
async def test_spoofed_forwarded_for_cannot_bypass_the_ip_limit(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_IP", "2/600")
    monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
    with patch("app.services.accounts.authenticate", AsyncMock(return_value=(None, False))), \
         patch("app.services.accounts.record_login", AsyncMock()):
        codes = [(await client.post("/api/auth/login", data={"username": f"u{i}", "password": "x" * 12},
                                    headers={"X-Forwarded-For": f"203.0.113.{i}"})).status_code for i in range(3)]
    assert codes[-1] == 429


@pytest.mark.asyncio
async def test_trusted_proxy_forwarded_for_separates_clients(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_IP", "1/600")
    monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1")  # the ASGI test client's peer address
    with patch("app.services.accounts.authenticate", AsyncMock(return_value=(None, False))), \
         patch("app.services.accounts.record_login", AsyncMock()):
        codes = [(await client.post("/api/auth/login", data={"username": f"u{i}", "password": "x" * 12},
                                    headers={"X-Forwarded-For": f"203.0.113.{i}"})).status_code for i in range(3)]
    assert codes == [401, 401, 401]


def chat_result(status="resolved"):
    return {"response": "ok", "intent": "vpn_troubleshooting", "confidence": 0.9, "sources": [],
            "ticket_id": None, "action": None, "status": status, "error": None}


@pytest.mark.asyncio
async def test_chat_limited_per_user_before_ai(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_CHAT_USER", "2/60")
    as_user()
    with patch("app.api.chat.process_chat_request", return_value=chat_result()) as ai:
        responses = [await client.post("/api/chat", json={"message": "vpn down"}) for _ in range(3)]
    assert [r.status_code for r in responses] == [200, 200, 429]
    assert_429(responses[2], limit="chat_user")
    assert ai.call_count == 2


@pytest.mark.asyncio
async def test_daily_ai_quota(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AI_DAILY_QUOTA", "1/86400")
    as_user()
    with patch("app.api.chat.process_chat_request", return_value=chat_result()) as ai:
        first = await client.post("/api/chat", json={"message": "vpn down"})
        second = await client.post("/api/chat", json={"message": "vpn still down"})
    assert first.status_code == 200
    assert_429(second, code="AI_QUOTA_EXCEEDED", limit="ai_daily_quota")
    assert ai.call_count == 1


@pytest.mark.asyncio
async def test_limits_are_per_user(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_CHAT_USER", "1/60")
    with patch("app.api.chat.process_chat_request", return_value=chat_result()):
        as_user(1)
        assert (await client.post("/api/chat", json={"message": "a"})).status_code == 200
        as_user(2)
        assert (await client.post("/api/chat", json={"message": "b"})).status_code == 200


@pytest.mark.asyncio
async def test_ticket_creation_limited_per_user(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_TICKET_CREATE_USER", "1/3600")
    as_user()
    created = SimpleNamespace(id=5, title="Laptop broken", description="d", priority="MEDIUM", status="OPEN",
                              user_id=7, created_at="2026-01-01T00:00:00", updated_at="2026-01-01T00:00:00")
    with patch("app.services.ticket.create_ticket", AsyncMock(return_value=created)) as create:
        body = {"title": "Laptop broken", "description": "Screen is black"}
        first = await client.post("/api/tickets", json=body)
        second = await client.post("/api/tickets", json=body)
    assert first.status_code == 201
    assert_429(second, limit="ticket_create_user")
    assert create.call_count == 1


@pytest.mark.asyncio
async def test_limiter_outage_fails_closed_with_503(client):
    unreachable = async_sessionmaker(create_async_engine(
        "postgresql+asyncpg://nexora_test:x@127.0.0.1:1/nexora_test", poolclass=NullPool, connect_args={"timeout": 2}))
    app.dependency_overrides[get_rate_limiter] = lambda: PostgresRateLimiter(unreachable)
    with patch("app.services.accounts.authenticate", AsyncMock(return_value=(None, False))) as auth:
        response = await client.post("/api/auth/login", data={"username": "u", "password": "x" * 12})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "RATE_LIMITER_UNAVAILABLE"
    auth.assert_not_called()


# --- Postgres limiter: the production store -------------------------------------------------------

def fresh_limiter():
    """A limiter on its own engine, standing in for a separate API worker or a restarted process."""
    engine = create_async_engine(isolation_guard.TEST_DATABASE_URL, poolclass=NullPool)
    return PostgresRateLimiter(async_sessionmaker(engine, expire_on_commit=False)), engine


@pytest.mark.db
@pytest.mark.asyncio
async def test_postgres_counts_are_shared_across_workers_and_restarts():
    subject = f"worker-test-{uuid.uuid4().hex}"
    worker_a, engine_a = fresh_limiter()
    worker_b, engine_b = fresh_limiter()
    try:
        counts = [(await worker_a.hit(subject_key("chat_user", subject), 60)).count,
                  (await worker_b.hit(subject_key("chat_user", subject), 60)).count]
        await engine_a.dispose()  # "restart" worker A
        restarted, engine_c = fresh_limiter()
        counts.append((await restarted.hit(subject_key("chat_user", subject), 60)).count)
        await engine_c.dispose()
    finally:
        await engine_b.dispose()
    assert counts == [1, 2, 3]


@pytest.mark.db
@pytest.mark.asyncio
async def test_postgres_counts_are_shared_with_a_separate_process():
    subject = f"process-test-{uuid.uuid4().hex}"
    script = (
        "import asyncio, sys\n"
        "from app.database.connection import AsyncSessionLocal\n"
        "from app.security.rate_limit import PostgresRateLimiter, subject_key\n"
        "r = asyncio.run(PostgresRateLimiter(AsyncSessionLocal).hit(subject_key('chat_user', sys.argv[1]), 60))\n"
        "print(r.count)\n"
    )
    env = {**os.environ, "NEXORA_TEST_MODE": "1", "TEST_DATABASE_URL": isolation_guard.TEST_DATABASE_URL,
           "PYTHONPATH": str(BACKEND_DIR), "PYTHONDONTWRITEBYTECODE": "1"}
    other = subprocess.run([sys.executable, "-c", script, subject], cwd=BACKEND_DIR, env=env,
                           capture_output=True, text=True, timeout=120)
    assert other.returncode == 0, other.stderr[-2000:]
    assert other.stdout.strip().splitlines()[-1] == "1"
    here, engine = fresh_limiter()
    try:
        assert (await here.hit(subject_key("chat_user", subject), 60)).count == 2
    finally:
        await engine.dispose()


@pytest.mark.db
@pytest.mark.asyncio
async def test_postgres_limit_enforced_through_the_api_and_survives_restart(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_USERNAME", "1/600")
    username = f"pg_limit_{uuid.uuid4().hex[:10]}"
    first_worker, engine_1 = fresh_limiter()
    app.dependency_overrides[get_rate_limiter] = lambda: first_worker
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            first = await ac.post("/api/auth/login", data={"username": username, "password": "x" * 12})
            await engine_1.dispose()
            restarted, engine_2 = fresh_limiter()
            app.dependency_overrides[get_rate_limiter] = lambda: restarted
            second = await ac.post("/api/auth/login", data={"username": username, "password": "x" * 12})
            await engine_2.dispose()
    finally:
        app.dependency_overrides.pop(get_rate_limiter, None)
    assert first.status_code == 401
    assert_429(second, limit="login_username")


@pytest.mark.db
@pytest.mark.asyncio
async def test_postgres_never_stores_raw_subjects_and_cleans_up(monkeypatch):
    subject = f"raw-subject-{uuid.uuid4().hex}"
    limiter, engine = fresh_limiter()
    try:
        await limiter.hit(subject_key("login_username", subject), 60)
        async with async_sessionmaker(engine)() as session:
            keys = (await session.execute(select(RateLimitCounter.key))).scalars().all()
            assert not any(subject in key for key in keys)
            await session.execute(text(
                "INSERT INTO rate_limit_counters (key, window_start, count, expires_at) "
                "VALUES (:k, now() - interval '2 days', 1, now() - interval '1 day')"), {"k": f"expired:{subject}"})
            await session.commit()
        monkeypatch.setattr(PostgresRateLimiter, "CLEANUP_PROBABILITY", 1.0)
        await limiter.hit(subject_key("login_username", subject), 60)
        async with async_sessionmaker(engine)() as session:
            left = (await session.execute(select(RateLimitCounter).where(RateLimitCounter.key == f"expired:{subject}"))).all()
        assert left == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_memory_limiter_enforce_raises_after_limit(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_CHAT_USER", "1/60")
    limiter = MemoryRateLimiter()
    await enforce(limiter, "chat_user", "u1")
    with pytest.raises(rate_limit.RateLimitExceeded):
        await enforce(limiter, "chat_user", "u1")
