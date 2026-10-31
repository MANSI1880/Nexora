"""Regression tests: the app itself refuses non-local databases and hides the Gemini key in tests.

Before this, protection lived only in conftest files, so `pytest --noconftest` bound the app to
the real (Neon) DATABASE_URL from .env and kept the Gemini key. Decoy values below use the
.invalid TLD or documentation IP ranges, so nothing real can be contacted even on failure.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.agents import gemini
from app.database import config as db_config
from app.runtime import is_test_process

REPO_ROOT = Path(__file__).resolve().parents[2]
PROBE = "backend/tests/safety_probe.py"
DECOY_DATABASE_URL = "postgresql+asyncpg://user:pw@ep-decoy-123.us-east-2.aws.neon.invalid/neondb"
DECOY_GEMINI_KEY = "decoy-gemini-key-not-real"


# --- In-process -------------------------------------------------------------

def test_pytest_process_is_detected():
    assert is_test_process()


def test_remote_database_url_is_ignored_in_tests(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DECOY_DATABASE_URL)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    assert db_config.resolve_database_url() == db_config.DEFAULT_TEST_DATABASE_URL


@pytest.mark.parametrize("url", [
    DECOY_DATABASE_URL,
    "postgresql+asyncpg://user:pw@192.0.2.10:5432/nexora_test",      # external IP (TEST-NET-1)
    "postgresql+asyncpg://user:pw@203.0.113.7:5432/nexora_test",     # external IP (TEST-NET-3)
    "postgresql+asyncpg://user:pw@db.example.invalid:5432/nexora_test",
    "postgresql+asyncpg://user:pw@127.0.0.1:5432/nexora_db",         # local but not a test database
    "postgresql+asyncpg://user:pw@/nexora_test",                      # no host
])
def test_unsafe_test_database_urls_rejected(monkeypatch, url):
    monkeypatch.setenv("TEST_DATABASE_URL", url)
    with pytest.raises(db_config.UnsafeTestDatabaseError) as exc:
        db_config.resolve_database_url()
    assert "pw" not in str(exc.value)


@pytest.mark.parametrize("url", [
    "postgresql+asyncpg://nexora_test:x@127.0.0.1:5433/nexora_test",
    "postgresql+asyncpg://nexora_test:x@localhost:5433/nexora_test",
    "postgresql+asyncpg://nexora_test:x@[::1]:5433/nexora_test",
    "postgresql+asyncpg://nexora_test:x@127.0.0.2:5433/my_test_db",
    "sqlite+aiosqlite:///tmp/nexora_test.db",
])
def test_local_disposable_test_databases_accepted(monkeypatch, url):
    monkeypatch.setenv("TEST_DATABASE_URL", url)
    assert db_config.resolve_database_url() == url


def test_normal_processes_still_use_database_url(monkeypatch):
    """Production/development behaviour is unchanged outside tests."""
    monkeypatch.setattr(db_config, "is_test_process", lambda: False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db.example.invalid/prod")
    assert db_config.resolve_database_url() == "postgresql+asyncpg://u:p@db.example.invalid/prod"


def test_fake_gemini_key_is_hidden_from_tests(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", DECOY_GEMINI_KEY)
    monkeypatch.delenv("RUN_LIVE_LLM_TESTS", raising=False)
    assert gemini.get_gemini_api_key() is None


def test_gemini_key_requires_explicit_live_authorization(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", DECOY_GEMINI_KEY)
    monkeypatch.setenv("RUN_LIVE_LLM_TESTS", "1")
    assert gemini.get_gemini_api_key() == DECOY_GEMINI_KEY


def test_gemini_key_available_outside_tests(monkeypatch):
    monkeypatch.setattr(gemini, "is_test_process", lambda: False)
    monkeypatch.setenv("GEMINI_API_KEY", DECOY_GEMINI_KEY)
    assert gemini.get_gemini_api_key() == DECOY_GEMINI_KEY


# --- Subprocess: real pytest invocation modes -------------------------------

def run_pytest(*args, extra_env=None):
    """Runs pytest from the repo root with decoy credentials and none of the guard's env pins."""
    env = {
        k: v for k, v in os.environ.items()
        if k not in {"NEXORA_TEST_MODE", "TEST_DATABASE_URL", "ENVIRONMENT", "RUN_LIVE_LLM_TESTS", "JWT_SECRET"}
    }
    env.update({
        "DATABASE_URL": DECOY_DATABASE_URL,
        "DATABASE_URL_DECOY": DECOY_DATABASE_URL,
        "GEMINI_API_KEY": DECOY_GEMINI_KEY,
        "PYTHONDONTWRITEBYTECODE": "1",
        **(extra_env or {}),
    })
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-s", *args],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=300,
    )


def assert_ok(result):
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]


def test_probe_with_normal_conftest_loading():
    result = run_pytest(PROBE)
    assert_ok(result)
    assert "PROBE collection ok" in result.stdout


def test_probe_with_noconftest():
    """The previously unsafe mode: no conftest, no network guard, .env/real env available."""
    result = run_pytest("--noconftest", PROBE)
    assert_ok(result)
    assert "PROBE collection ok" in result.stdout
    assert "2 passed" in result.stdout


def test_collection_alone_is_safe_with_noconftest():
    """The binding is decided at import, i.e. during collection, before any test executes."""
    result = run_pytest("--noconftest", "--collect-only", PROBE)
    assert_ok(result)
    assert "PROBE collection ok" in result.stdout


def test_explicit_existing_test_file_with_noconftest_binds_locally():
    """An explicitly named real test file, collected without conftest, alongside the probe."""
    result = run_pytest("--noconftest", "--collect-only", "backend/tests/test_tickets.py", PROBE)
    assert_ok(result)
    assert "PROBE collection ok" in result.stdout


def test_remote_test_database_url_fails_closed_with_noconftest():
    result = run_pytest(
        "--noconftest", "--collect-only", PROBE,
        extra_env={"TEST_DATABASE_URL": "postgresql+asyncpg://user:pw@ep-decoy.neon.invalid/nexora_test"},
    )
    assert result.returncode != 0
    assert "UnsafeTestDatabaseError" in result.stdout + result.stderr
    assert "PROBE collection ok" not in result.stdout
