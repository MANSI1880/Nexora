from sqlalchemy import Column, DateTime, Index, Integer, PrimaryKeyConstraint, String
from app.database.base import Base

class RateLimitCounter(Base):
    """One fixed-window request counter. Shared by every API worker through Postgres."""
    __tablename__ = "rate_limit_counters"

    # "<rule>:<sha256 of the subject>" - raw usernames and IPs are never stored here
    key = Column(String(128), nullable=False)
    window_start = Column(DateTime(timezone=True), nullable=False)
    count = Column(Integer, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("key", "window_start", name="pk_rate_limit_counters"),
        Index("ix_rate_limit_counters_expires_at", "expires_at"),
    )
