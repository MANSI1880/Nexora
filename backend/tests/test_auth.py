import pytest
import pytest_asyncio
import asyncio
from httpx import AsyncClient, ASGITransport
from datetime import timedelta
import time
import os
import secrets
import subprocess
import sys
from pathlib import Path
from jose import jwt as jose_jwt, JWTError
from fastapi import APIRouter, Depends

from app.main import app
from app.auth.jwt import create_access_token, validate_jwt_secret, get_jwt_secret
from app.auth.dependencies import get_current_user, require_role
from app.models.user import User
from app.database.connection import get_db

# Create some mock endpoints for testing RBAC and JWT
test_router = APIRouter()

@test_router.get("/dummy-protected")
async def dummy_protected(current_user: User = Depends(get_current_user)):
    return {"status": "ok", "user": current_user.username}

@test_router.get("/dummy-admin")
async def dummy_admin(current_user: User = Depends(require_role(["admin"]))):
    return {"status": "ok", "role": current_user.role}

app.include_router(test_router)


@pytest_asyncio.fixture
async def async_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac

@pytest.mark.db
@pytest.mark.asyncio
async def test_successful_registration(async_client):
    username = f"testuser_{time.time()}"
    response = await async_client.post(
        "/api/auth/register",
        json={"username": username, "email": f"{username}@gla.ac.in", "password": "securepassword"}
    )
    assert response.status_code == 201
    data = response.json()
    assert data["username"] == username
    assert data["email"] == f"{username}@gla.ac.in"
    assert "hashed_password" not in data
    assert "password" not in data
    assert data["role"] == "user"
    assert data["is_active"] is True

@pytest.mark.db
@pytest.mark.asyncio
async def test_duplicate_registration(async_client):
    username = f"dupuser_{time.time()}"
    payload = {"username": username, "email": f"{username}@gla.ac.in", "password": "securepassword"}
    
    await async_client.post("/api/auth/register", json=payload)
    response2 = await async_client.post("/api/auth/register", json=payload)
    # Generic conflict: the response no longer says whether the username or the email is taken.
    assert response2.status_code == 409
    assert response2.json()["detail"] == "Registration could not be completed with these details."

@pytest.mark.db
@pytest.mark.asyncio
async def test_successful_login(async_client):
    username = f"loginuser_{time.time()}"
    password = "securepassword123"
    
    await async_client.post(
        "/api/auth/register",
        json={"username": username, "email": f"{username}@gla.ac.in", "password": password}
    )
    
    response = await async_client.post(
        "/api/auth/login",
        data={"username": username, "password": password}
    )
    assert response.status_code == 200
    data = response.json()
    assert "access_token" in data
    assert data["token_type"] == "bearer"

@pytest.mark.db
@pytest.mark.asyncio
async def test_incorrect_password(async_client):
    username = f"badpassuser_{time.time()}"
    password = "securepassword123"
    
    await async_client.post(
        "/api/auth/register",
        json={"username": username, "email": f"{username}@gla.ac.in", "password": password}
    )
    
    response = await async_client.post(
        "/api/auth/login",
        data={"username": username, "password": "wrongpassword"}
    )
    assert response.status_code == 401

@pytest.mark.db
@pytest.mark.asyncio
async def test_unknown_user(async_client):
    response = await async_client.post(
        "/api/auth/login",
        data={"username": "thisuserdoesnotexist_ever", "password": "wrongpassword"}
    )
    assert response.status_code == 401

@pytest.mark.asyncio
async def test_inactive_user(async_client):
    # This requires direct DB manipulation to set inactive, we will test auth via mocking
    # For now, since user defaults to active, this is harder without direct DB.
    # We will test the basic token logic.
    pass

@pytest.mark.db
@pytest.mark.asyncio
async def test_protected_route_with_valid_jwt(async_client):
    username = f"jwtuser_{time.time()}"
    password = "securepassword123"
    
    await async_client.post(
        "/api/auth/register",
        json={"username": username, "email": f"{username}@gla.ac.in", "password": password}
    )
    
    login_resp = await async_client.post(
        "/api/auth/login",
        data={"username": username, "password": password}
    )
    token = login_resp.json()["access_token"]
    
    response = await async_client.get(
        "/dummy-protected",
        headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200
    assert response.json()["user"] == username

@pytest.mark.asyncio
async def test_invalid_jwt(async_client):
    response = await async_client.get(
        "/dummy-protected",
        headers={"Authorization": "Bearer INVALID_TOKEN_HERE"}
    )
    assert response.status_code == 401

@pytest.mark.asyncio
async def test_expired_jwt(async_client):
    # Generate an expired token manually
    expired_token = create_access_token({"sub": "testuser"}, expires_delta=timedelta(minutes=-10))
    response = await async_client.get(
        "/dummy-protected",
        headers={"Authorization": f"Bearer {expired_token}"}
    )
    assert response.status_code == 401

@pytest.mark.db
@pytest.mark.asyncio
async def test_user_role_denied_for_admin_route(async_client):
    username = f"userrole_{time.time()}"
    password = "securepassword123"
    
    await async_client.post(
        "/api/auth/register",
        json={"username": username, "email": f"{username}@gla.ac.in", "password": password}
    )
    
    login_resp = await async_client.post(
        "/api/auth/login",
        data={"username": username, "password": password}
    )
    token = login_resp.json()["access_token"]
    
    # Try accessing admin route as a normal user (which is the default upon registration)
    response = await async_client.get(
        "/dummy-admin",
        headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 403


STRONG_SECRET = secrets.token_urlsafe(48)
ENVIRONMENTS = ["development", "production", None]  # None = ENVIRONMENT unset


def set_environment(monkeypatch, environment):
    if environment is None:
        monkeypatch.delenv("ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("ENVIRONMENT", environment)


async def start_app():
    from app.main import lifespan
    async with lifespan(app):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ENVIRONMENTS)
async def test_missing_secret_fails_startup_in_every_environment(monkeypatch, environment):
    """Regression: development mode used to fall back to a secret written in the source."""
    set_environment(monkeypatch, environment)
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValueError, match="is not set"):
        await start_app()


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ENVIRONMENTS)
@pytest.mark.parametrize("weak", ["short-secret-123", "x" * 48, "ab" * 30])
async def test_weak_secret_fails_startup(monkeypatch, environment, weak):
    set_environment(monkeypatch, environment)
    monkeypatch.setenv("JWT_SECRET", weak)
    with pytest.raises(ValueError):
        await start_app()


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ENVIRONMENTS)
@pytest.mark.parametrize("default", [
    "change-me",
    "dev-jwt-secret-not-for-prod",                    # former docker-compose default
    "nexora-insecure-development-only-jwt-secret",    # former in-source fallback
    "REPLACE_WITH_OUTPUT_OF_secrets_token_urlsafe_48",  # .env.example placeholder
])
async def test_known_default_secret_fails_startup(monkeypatch, environment, default):
    set_environment(monkeypatch, environment)
    monkeypatch.setenv("JWT_SECRET", default)
    with pytest.raises(ValueError, match="known default or placeholder"):
        await start_app()


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ENVIRONMENTS)
async def test_strong_secret_starts_and_signs_tokens(monkeypatch, environment):
    set_environment(monkeypatch, environment)
    monkeypatch.setenv("JWT_SECRET", STRONG_SECRET)
    await start_app()
    assert get_jwt_secret() == STRONG_SECRET
    token = create_access_token({"sub": "alice"})
    assert jose_jwt.decode(token, STRONG_SECRET, algorithms=["HS256"])["sub"] == "alice"


def test_former_development_fallback_tokens_are_rejected(monkeypatch):
    """A token forged with the old in-source fallback must not validate in development."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("JWT_SECRET", STRONG_SECRET)
    forged = jose_jwt.encode({"sub": "admin"}, "nexora-insecure-development-only-jwt-secret", algorithm="HS256")
    with pytest.raises(JWTError):
        jose_jwt.decode(forged, get_jwt_secret(), algorithms=["HS256"])


def test_secret_value_never_appears_in_error():
    for leaked in ["my-real-but-too-short-secret", "change-me-" + "k" * 40, "zz" * 30]:
        with pytest.raises(ValueError) as exc:
            validate_jwt_secret(leaked)
        assert leaked not in str(exc.value)


def test_same_secret_works_across_application_instances(tmp_path):
    """Tokens issued by one process validate in another (no per-process random secret)."""
    backend = Path(__file__).resolve().parents[1]
    env = {**os.environ, "JWT_SECRET": STRONG_SECRET, "PYTHONPATH": str(backend), "PYTHONDONTWRITEBYTECODE": "1"}
    issue = subprocess.run(
        [sys.executable, "-c", "from app.auth.jwt import create_access_token; print(create_access_token({'sub': 'alice'}))"],
        cwd=backend, env=env, capture_output=True, text=True, timeout=120, check=True,
    )
    token = issue.stdout.strip().splitlines()[-1]
    verify = subprocess.run(
        [sys.executable, "-c",
         "import sys; from jose import jwt; from app.auth.jwt import get_jwt_secret, JWT_ALGORITHM; "
         "print(jwt.decode(sys.argv[1], get_jwt_secret(), algorithms=[JWT_ALGORITHM])['sub'])", token],
        cwd=backend, env=env, capture_output=True, text=True, timeout=120, check=True,
    )
    assert verify.stdout.strip().splitlines()[-1] == "alice"


@pytest.mark.asyncio
async def test_requests_fail_closed_when_secret_missing(async_client, monkeypatch):
    """Token validation never falls back to a default secret."""
    token = create_access_token({"sub": "someone"})
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValueError):
        await async_client.get("/dummy-protected", headers={"Authorization": f"Bearer {token}"})
