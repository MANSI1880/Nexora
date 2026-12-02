import ipaddress
import os

from sqlalchemy.engine import make_url

from app.runtime import is_test_process

DEFAULT_DATABASE_URL = "postgresql+asyncpg://user:password@localhost:5432/nexora_db"
# Disposable database from docker-compose.test.yml
DEFAULT_TEST_DATABASE_URL = "postgresql+asyncpg://nexora_test:nexora_test@127.0.0.1:5433/nexora_test"


class UnsafeTestDatabaseError(RuntimeError):
    pass


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_test_database_url(url: str) -> str:
    """Return url if tests may write to it: SQLite, or a loopback database whose name contains "test".

    Never includes the URL (or its credentials) in the error.
    """
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite":
        return url
    if not _is_loopback(parsed.host) or "test" not in (parsed.database or ""):
        raise UnsafeTestDatabaseError(
            "Refusing to use this database from a test process: TEST_DATABASE_URL must point at a "
            "loopback database whose name contains 'test' (or SQLite). DATABASE_URL is ignored in tests."
        )
    return url


def resolve_database_url() -> str:
    """The database URL this process may use.

    In a test process only TEST_DATABASE_URL (validated) is used, so a real DATABASE_URL from the
    environment or .env can never be bound by tests. Other processes use DATABASE_URL as before.
    """
    if is_test_process():
        return validate_test_database_url(os.getenv("TEST_DATABASE_URL") or DEFAULT_TEST_DATABASE_URL)
    raw_url = os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)
    from app.database.tunnel import ensure_tunnel_if_needed
    return ensure_tunnel_if_needed(raw_url)
