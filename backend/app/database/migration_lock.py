from sqlalchemy import text
from sqlalchemy.engine import Connection

# Arbitrary app-wide key for the Postgres advisory lock that serializes migration runs.
MIGRATION_ADVISORY_LOCK_KEY = 7_302_118_444

def acquire_migration_lock(connection: Connection) -> None:
    """Waits until no other migration run holds the lock. Released when the current transaction ends.

    If two migration jobs start at once, the second waits here and then finds the
    schema already at head. No-op on databases without advisory locks.
    """
    if connection.dialect.name != "postgresql":
        return
    connection.execute(
        text("SELECT pg_advisory_xact_lock(CAST(:key AS BIGINT))"), {"key": MIGRATION_ADVISORY_LOCK_KEY}
    )
