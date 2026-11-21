"""Classify database errors by PostgreSQL SQLSTATE code rather than by message text."""
from sqlalchemy.exc import DBAPIError

LOCK_NOT_AVAILABLE = "55P03"  # e.g. SELECT ... FOR UPDATE NOWAIT on a row another transaction holds

def sqlstate(exc: BaseException) -> str | None:
    # SQLAlchemy's asyncpg adapter copies the driver's code onto exc.orig (.sqlstate/.pgcode);
    # the original asyncpg exception is chained as its __cause__.
    orig = getattr(exc, "orig", None)
    for candidate in (orig, getattr(orig, "__cause__", None), exc):
        code = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if code:
            return code
    return None

def is_lock_not_available(exc: BaseException) -> bool:
    return isinstance(exc, DBAPIError) and sqlstate(exc) == LOCK_NOT_AVAILABLE
