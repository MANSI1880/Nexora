"""Probe run by test_app_test_mode.py in a subprocess (not collected on its own: no test_ prefix).

The checks run at import, i.e. during collection, before any test executes, so they show
what the app binds to however pytest was started (including --noconftest).
"""
import os

from sqlalchemy.engine import make_url

from app.agents.gemini import get_gemini_api_key
from app.database import connection

_bound = make_url(connection.DATABASE_URL)
if _bound.host and _bound.host.endswith(".invalid"):
    raise RuntimeError("PROBE: app bound to the remote decoy DATABASE_URL at collection time")
if get_gemini_api_key() is not None:
    raise RuntimeError("PROBE: Gemini key available to tests at collection time")
print(f"PROBE collection ok: host={_bound.host} db={_bound.database}")


def test_bound_to_local_test_database():
    assert _bound.host in {"127.0.0.1", "localhost", "::1"}
    assert "test" in (_bound.database or "")
    assert connection.DATABASE_URL != os.environ.get("DATABASE_URL_DECOY")


def test_gemini_key_hidden_from_tests():
    assert get_gemini_api_key() is None
