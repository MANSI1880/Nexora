from datetime import datetime, timezone
from typing import Annotated

from pydantic import AfterValidator


def ensure_utc(dt: datetime) -> datetime:
    """Attach UTC tzinfo to naive PostgreSQL datetimes so JSON emits explicit 'Z'."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


UtcDatetime = Annotated[datetime, AfterValidator(ensure_utc)]
