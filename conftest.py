"""Repo-root conftest: extends the backend test isolation guard to every test directory.

The guard itself lives in backend/tests/isolation_guard.py so it also applies when
the backend tests run without this file (e.g. with a different rootdir).
"""
import os
import sys

_backend_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend")
sys.path.insert(0, _backend_dir)
sys.path.insert(0, os.path.join(_backend_dir, "tests"))

from isolation_guard import (  # noqa: E402,F401  (pytest hooks are discovered by name)
    pytest_collection_modifyitems,
    pytest_configure,
    pytest_unconfigure,
    reset_rate_limits,
)

# Diagnostic scripts in the repo root connect to the configured database on import.
collect_ignore = ["test_neon_db.py", "check_db.py", "verify_fastapi.py"]
