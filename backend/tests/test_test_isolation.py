"""Regression tests for the test-session safety net in isolation_guard.py."""
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import isolation_guard
from app.database.connection import DATABASE_URL

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("url", [
    "postgresql+asyncpg://user:pw@ep-example-123.us-east-2.aws.neon.tech/neondb?sslmode=require",
    "postgresql+asyncpg://user:pw@db.internal.example.com:5432/nexora_test",
    "postgresql+asyncpg://user:pw@127.0.0.1:5432/nexora_db",
])
def test_unsafe_database_urls_are_refused(url):
    with pytest.raises(pytest.UsageError) as exc:
        isolation_guard.validate_test_database_url(url)
    assert "pw" not in str(exc.value)


def test_local_test_database_url_is_accepted():
    url = "postgresql+asyncpg://nexora_test:nexora_test@localhost:5433/nexora_test"
    assert isolation_guard.validate_test_database_url(url) == url


def test_app_is_bound_to_the_test_database():
    """The app's engine URL must be the pinned test URL, not whatever .env contains."""
    assert DATABASE_URL == isolation_guard.TEST_DATABASE_URL
    assert os.environ["ENVIRONMENT"] == "test"


@pytest.mark.skipif(isolation_guard.LIVE_LLM, reason="network guard is disabled for live LLM runs")
@pytest.mark.parametrize("host", ["generativelanguage.googleapis.com", "ep-example.us-east-2.aws.neon.tech"])
def test_outbound_resolution_is_blocked(host):
    with pytest.raises(OSError, match="blocked during tests"):
        socket.getaddrinfo(host, 443)


@pytest.mark.skipif(isolation_guard.LIVE_LLM, reason="key is kept for live LLM runs")
def test_gemini_key_is_blank_by_default():
    assert os.environ.get("GEMINI_API_KEY") == ""


@pytest.mark.skipif(isolation_guard.LIVE_LLM, reason="network guard is disabled for live LLM runs")
def test_guard_applies_without_repo_root_files(tmp_path):
    """Regression: the guard used to live only in the repo-root conftest, so running the
    backend tests any other way (e.g. inside the backend image) used the real .env/env vars.

    A copy of backend/ (no .env, no repo-root pytest.ini or conftest) is run with a decoy
    remote DATABASE_URL and Gemini key in the environment; the guard must still win.
    """
    copy = tmp_path / "backend"
    shutil.copytree(
        BACKEND_DIR, copy,
        ignore=shutil.ignore_patterns(".env", "__pycache__", "chroma_db", ".pytest_cache"),
    )
    env = {k: v for k, v in os.environ.items() if k not in {"ENVIRONMENT", "JWT_SECRET", "TEST_DATABASE_URL"}}
    env.update({
        # .invalid never resolves, so nothing real is contacted even if the guard failed
        "DATABASE_URL": "postgresql+asyncpg://user:pw@ep-decoy.neon.invalid/neondb",
        "GEMINI_API_KEY": "decoy-key-not-real",
        "PYTHONPATH": str(copy),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", f"--rootdir={copy}",
         "tests/test_test_isolation.py", "-k", "not without_repo_root_files and not excluded_from_backend_image"],
        cwd=copy, env=env, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert "passed" in result.stdout


def test_tests_are_excluded_from_backend_image():
    dockerignore = (BACKEND_DIR.parent / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "backend/tests/" in dockerignore
