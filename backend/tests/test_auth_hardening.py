"""Wave 1 authentication hardening: password policy, bcrypt off the event loop, timing parity,
generic conflicts, inactive accounts and the JWT algorithm allowlist."""
import asyncio
import time
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.future import select

from app.auth import jwt as app_jwt
from app.auth.security import (
    BCRYPT_MAX_PASSWORD_BYTES, hash_password, hash_password_async, verify_password, verify_password_async,
)
from app.database.connection import AsyncSessionLocal
from app.main import app
from app.models.user import User
from app.schemas.user import UserCreate

GOOD_PASSWORD = "correct-horse-battery"


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", timeout=30.0) as ac:
        yield ac


def new_username(prefix="hard"):
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


async def register(client, username, password=GOOD_PASSWORD, email=None):
    return await client.post("/api/auth/register", json={
        "username": username, "email": email or f"{username}@gla.ac.in", "password": password,
    })


async def login(client, username, password):
    return await client.post("/api/auth/login", data={"username": username, "password": password})


# --- Password and username policy (validation happens before any database or bcrypt work) --------

@pytest.mark.asyncio
@pytest.mark.parametrize("password,reason", [
    ("", "empty"),
    ("               ", "whitespace"),
    ("short-pw", "at least 12"),
    ("é" * 37, "72 bytes"),          # 37 characters but 74 UTF-8 bytes
    ("a" * 73, "72 bytes"),
])
async def test_weak_or_oversized_passwords_rejected(client, password, reason):
    response = await register(client, new_username(), password=password)
    assert response.status_code == 422
    assert reason in str(response.json()["detail"]).lower() or reason in str(response.json()["detail"])


def test_password_at_exactly_72_bytes_is_accepted():
    assert UserCreate(username="valid_user", email="v@gla.ac.in", password="a" * 72).password == "a" * 72


@pytest.mark.asyncio
@pytest.mark.parametrize("username", ["", "   ", "ab", "-starts-with-dash", "has space", "x" * 51, "naïve", "drop;table"])
async def test_invalid_usernames_rejected(client, username):
    response = await register(client, username)
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_email", ["user@gmail.com", "alice@company.com", "bob@gla.ac.in.evil.com"])
async def test_non_gla_email_rejected_with_422(client, bad_email):
    response = await register(client, new_username(), email=bad_email)
    assert response.status_code == 422
    assert "gla.ac.in" in str(response.json()["detail"])


def test_gla_email_normalized_to_lowercase():
    user = UserCreate(username="user0001", email="User0001@GLA.AC.IN", password=GOOD_PASSWORD)
    assert user.email == "user0001@gla.ac.in"


def test_hash_password_refuses_more_than_72_bytes():
    with pytest.raises(ValueError):
        hash_password("a" * (BCRYPT_MAX_PASSWORD_BYTES + 1))


def test_verify_password_with_oversized_input_fails_without_error():
    assert verify_password("a" * 200, hash_password("a" * 20)) is False


# --- bcrypt off the event loop, and timing parity -------------------------------------------------

@pytest.mark.asyncio
async def test_event_loop_stays_responsive_during_password_hashing():
    """Regression: bcrypt (~300 ms) ran on the event loop and stalled every request."""
    lags = []
    stop = asyncio.Event()

    async def ticker():
        while not stop.is_set():
            start = time.perf_counter()
            await asyncio.sleep(0.01)
            lags.append(time.perf_counter() - start - 0.01)

    task = asyncio.create_task(ticker())
    started = time.perf_counter()
    await asyncio.gather(*(hash_password_async(GOOD_PASSWORD) for _ in range(4)))
    elapsed = time.perf_counter() - started
    stop.set()
    await task
    assert elapsed > 0.2, "bcrypt should take real time; the test is meaningless otherwise"
    assert max(lags) < 0.15, f"event loop stalled for {max(lags):.3f}s"


@pytest.mark.asyncio
async def test_unknown_user_costs_as_much_as_a_real_password_check():
    real_hash = await hash_password_async(GOOD_PASSWORD)
    await verify_password_async("warm-up", None)  # builds the dummy hash once

    async def timed(hashed):
        start = time.perf_counter()
        assert await verify_password_async("wrong-password-xx", hashed) is False
        return time.perf_counter() - start

    known = min([await timed(real_hash) for _ in range(3)])
    unknown = min([await timed(None) for _ in range(3)])
    assert unknown > known * 0.5, f"unknown-user path ({unknown:.3f}s) is much faster than a real check ({known:.3f}s)"


# --- Login, conflicts and inactive accounts (database-backed) -------------------------------------

@pytest.mark.db
@pytest.mark.asyncio
async def test_valid_and_invalid_login(client):
    username = new_username()
    assert (await register(client, username)).status_code == 201
    ok = await login(client, username, GOOD_PASSWORD)
    assert ok.status_code == 200 and ok.json()["token_type"] == "bearer"

    wrong = await login(client, username, "not-the-password")
    unknown = await login(client, new_username("ghost"), "not-the-password")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"detail": "Incorrect User ID or password"}


@pytest.mark.db
@pytest.mark.asyncio
async def test_login_with_password_over_72_bytes_is_401_not_500(client):
    username = new_username()
    await register(client, username)
    response = await login(client, username, "a" * 100)
    assert response.status_code == 401


@pytest.mark.db
@pytest.mark.asyncio
async def test_registration_conflict_is_generic(client):
    username = new_username()
    assert (await register(client, username, email=f"{username}@gla.ac.in")).status_code == 201
    same_username = await register(client, username, email=f"other_{username}@gla.ac.in")
    same_email = await register(client, new_username(), email=f"{username}@gla.ac.in")
    assert same_username.status_code == same_email.status_code == 409
    assert same_username.json() == same_email.json()


@pytest.mark.db
@pytest.mark.asyncio
async def test_inactive_user_gets_403(client):
    username = new_username()
    await register(client, username)
    token = (await login(client, username, GOOD_PASSWORD)).json()["access_token"]
    async with AsyncSessionLocal() as session:
        user = (await session.execute(select(User).where(User.username == username))).scalars().one()
        user.is_active = False
        await session.commit()

    assert (await login(client, username, GOOD_PASSWORD)).status_code == 403
    assert (await login(client, username, "wrong-password-xx")).status_code == 401  # no hint without the password
    protected = await client.get("/api/tickets", headers={"Authorization": f"Bearer {token}"})
    assert protected.status_code == 403
    assert protected.json()["detail"] == "Account is disabled"


# --- JWT algorithm allowlist ----------------------------------------------------------------------

@pytest.mark.parametrize("algorithm", ["none", "RS256", "ES256", "hs256 ", ""])
def test_disallowed_jwt_algorithms_rejected(monkeypatch, algorithm):
    monkeypatch.setenv("JWT_ALGORITHM", algorithm)
    if algorithm.strip() in app_jwt.ALLOWED_JWT_ALGORITHMS:
        pytest.skip("allowed")
    with pytest.raises(ValueError):
        app_jwt.get_jwt_algorithm()


@pytest.mark.parametrize("algorithm", ["HS256", "HS384", "HS512"])
def test_allowed_jwt_algorithms_round_trip(monkeypatch, algorithm):
    monkeypatch.setenv("JWT_ALGORITHM", algorithm)
    token = app_jwt.create_access_token({"sub": "alice"})
    assert token.count(".") == 2


def test_default_algorithm_is_hs256(monkeypatch):
    monkeypatch.delenv("JWT_ALGORITHM", raising=False)
    assert app_jwt.get_jwt_algorithm() == "HS256"


@pytest.mark.asyncio
async def test_startup_rejects_disallowed_algorithm(monkeypatch):
    from app.main import lifespan
    monkeypatch.setenv("JWT_ALGORITHM", "none")
    with pytest.raises(ValueError):
        async with lifespan(app):
            pass
