"""Test-session safety net for the backend suite.

Lives beside the tests (and is loaded by backend/tests/conftest.py) so it applies
however pytest is started: from the repo root, from backend/, with a different
rootdir, or from a copy of backend/ without the repo-root files. Importing it pins
the configuration before any test module imports the app:

* DATABASE_URL always points at a local database whose name contains "test"
  (TEST_DATABASE_URL, default: the container in docker-compose.test.yml). A
  remote URL such as the Neon one in .env is refused outright.
* Outbound DNS resolution is blocked for anything but loopback, so Gemini and
  remote databases are unreachable even if a code path slips through.
* Tests marked ``db`` are skipped when the test database is unreachable, and
  tests marked ``live_llm`` only run with RUN_LIVE_LLM_TESTS=1.

The hooks are idempotent because both conftests re-export them.
"""
import asyncio
import os
import socket

import pytest
from sqlalchemy.engine import make_url

from app.database import config as db_config

DEFAULT_TEST_DATABASE_URL = db_config.DEFAULT_TEST_DATABASE_URL
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
LIVE_LLM = os.environ.get("RUN_LIVE_LLM_TESTS") == "1"
ALEMBIC_INI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "alembic.ini")

MARKERS = [
    "db: needs the isolated Postgres test database (TEST_DATABASE_URL); skipped when it is unreachable",
    "live_llm: calls the real Gemini API; skipped unless RUN_LIVE_LLM_TESTS=1",
    "docker: needs a local Docker daemon (set DOCKER to the CLI path if it is not on PATH); skipped otherwise",
]


def validate_test_database_url(url: str) -> str:
    """Return url if it is safe for tests to write to; raise otherwise. Never echoes credentials.

    Same rule the app applies itself (app.database.config), surfaced as a pytest usage error.
    """
    try:
        return db_config.validate_test_database_url(url)
    except db_config.UnsafeTestDatabaseError as exc:
        raise pytest.UsageError(f"Refusing to run tests: {exc}") from None


def describe_database(url: str) -> str:
    parsed = make_url(url)
    return f"{parsed.host}:{parsed.port or 5432}/{parsed.database}"


if (os.environ.get("ENVIRONMENT") or "").strip().lower() in {"production", "prod"}:
    raise pytest.UsageError("Refusing to run tests in an environment configured with ENVIRONMENT=production.")

TEST_DATABASE_URL = validate_test_database_url(os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL))

# Explicit values win over .env files, which the app loads without override. The app also
# enforces the test database and hides the Gemini key on its own (app.runtime.is_test_process);
# NEXORA_TEST_MODE carries that into subprocesses that tests start.
os.environ["NEXORA_TEST_MODE"] = "1"
os.environ["TEST_DATABASE_URL"] = TEST_DATABASE_URL
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["ENVIRONMENT"] = "test"
os.environ["JWT_SECRET"] = "nexora-test-suite-only-jwt-secret-not-used-anywhere-else"
# Per-process counters reset before every test (reset_rate_limits below); the Postgres limiter
# has its own tests (test_rate_limits.py), which select it explicitly.
os.environ["RATE_LIMIT_BACKEND"] = "memory"
if not LIVE_LLM:
    os.environ["GEMINI_API_KEY"] = ""
    os.environ.pop("GOOGLE_API_KEY", None)

@pytest.fixture(autouse=True)
def reset_rate_limits():
    """Every test starts with empty rate-limit counters, so earlier tests can't trip later ones."""
    from app.security.rate_limit import MemoryRateLimiter, get_rate_limiter

    limiter = get_rate_limiter()
    if isinstance(limiter, MemoryRateLimiter):
        limiter.reset()
    yield

_real_getaddrinfo = socket.getaddrinfo


def _loopback_only_getaddrinfo(host, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if name is not None and name not in LOCAL_HOSTS:
        raise OSError(f"Network access to {name!r} is blocked during tests")
    return _real_getaddrinfo(host, *args, **kwargs)


def pytest_configure(config):
    registered = config.getini("markers")
    for marker in MARKERS:
        if marker not in registered:
            config.addinivalue_line("markers", marker)
    if not LIVE_LLM:
        socket.getaddrinfo = _loopback_only_getaddrinfo


def pytest_unconfigure(config):
    socket.getaddrinfo = _real_getaddrinfo


def alembic_config():
    from alembic.config import Config

    cfg = Config(ALEMBIC_INI)
    cfg.attributes["configure_logger"] = False
    return cfg


async def _probe_test_database(url: str) -> None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(url, poolclass=NullPool, connect_args={"timeout": 3})
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    finally:
        await engine.dispose()


def _prepare_test_database(url: str) -> None:
    """Fail fast if the test database is unreachable, then bring it to head with the real migrations."""
    from alembic import command

    asyncio.run(_probe_test_database(url))
    command.upgrade(alembic_config(), "head")


_UNCHECKED = object()
_db_unavailable_reason = _UNCHECKED


def database_unavailable_reason():
    """None if the test database is ready; otherwise why not. Prepared at most once per session."""
    global _db_unavailable_reason
    if _db_unavailable_reason is _UNCHECKED:
        try:
            _prepare_test_database(TEST_DATABASE_URL)
            _db_unavailable_reason = None
        except Exception as exc:
            _db_unavailable_reason = (
                f"test database unavailable at {describe_database(TEST_DATABASE_URL)} ({type(exc).__name__}); "
                "start it with: docker compose -f docker-compose.test.yml up -d"
            )
    return _db_unavailable_reason


def pytest_collection_modifyitems(config, items):
    if not LIVE_LLM:
        skip_live = pytest.mark.skip(reason="calls the real Gemini API; set RUN_LIVE_LLM_TESTS=1 to run")
        for item in items:
            if "live_llm" in item.keywords:
                item.add_marker(skip_live)

    db_items = [item for item in items if "db" in item.keywords]
    if not db_items:
        return
    reason = database_unavailable_reason()
    if reason is not None:
        skip_db = pytest.mark.skip(reason=reason)
        for item in db_items:
            item.add_marker(skip_db)
