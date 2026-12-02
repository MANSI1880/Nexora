"""Applies the test isolation guard (see isolation_guard.py) before any test module imports the app."""
import os
import sys

_tests_dir = os.path.dirname(os.path.abspath(__file__))
# The guard imports the app's own test-database rules, so the backend package must be importable
# even without pytest.ini's `pythonpath` (e.g. a copy of backend/ on its own).
sys.path.insert(0, os.path.dirname(_tests_dir))
sys.path.insert(0, _tests_dir)

from isolation_guard import (  # noqa: E402,F401  (pytest hooks are discovered by name)
    pytest_collection_modifyitems,
    pytest_configure,
    pytest_unconfigure,
    reset_rate_limits,
)
