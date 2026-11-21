from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_log import AuditLog

def record_audit(db: AsyncSession, action: str, user_id: int | None = None, details: str | None = None) -> AuditLog:
    """Adds an audit entry to the current transaction. It is written by the caller's commit,
    so it succeeds or rolls back together with the change it describes."""
    log = AuditLog(user_id=user_id, action=action, details=details, timestamp=datetime.now(timezone.utc).replace(tzinfo=None))
    db.add(log)
    return log

def safe_for_log(value: str, limit: int = 64) -> str:
    """User-supplied text for audit details: truncated, control characters escaped."""
    clipped = value[:limit]
    return clipped.encode("unicode_escape").decode("ascii") + ("..." if len(value) > limit else "")
