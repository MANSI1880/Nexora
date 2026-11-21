"""Persistent rate limiting and AI quotas.

Fixed-window counters live in Postgres (rate_limit_counters), so limits hold across API workers,
replicas and restarts. Each hit is a single atomic INSERT ... ON CONFLICT DO UPDATE ... RETURNING.

Limits are configured per rule as "<limit>/<window seconds>", e.g. RATE_LIMIT_LOGIN_IP=20/600.
RATE_LIMIT_BACKEND selects the store: "postgres" (default, required outside tests) or "memory"
(single-process, only accepted in a test process).
"""
import asyncio
import hashlib
import math
import os
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError

from app.models.rate_limit import RateLimitCounter
from app.runtime import is_test_process

@dataclass(frozen=True)
class RateLimitRule:
    name: str
    limit: int
    window_seconds: int
    code: str = "RATE_LIMITED"
    message: str = "Too many requests. Please wait and try again."

# name -> (limit, window seconds, response code, message)
DEFAULT_RULES = {
    "login_ip": (20, 600, "RATE_LIMITED", "Too many sign-in attempts. Please wait and try again."),
    "login_username": (10, 600, "RATE_LIMITED", "Too many sign-in attempts. Please wait and try again."),
    "register_ip": (5, 3600, "RATE_LIMITED", "Too many registration attempts. Please wait and try again."),
    "chat_user": (20, 60, "RATE_LIMITED", "You're sending messages too quickly. Please wait and try again."),
    "ai_daily_quota": (200, 86400, "AI_QUOTA_EXCEEDED", "You've reached today's AI assistant limit. Please try again tomorrow or create a ticket."),
    "ticket_create_user": (20, 3600, "RATE_LIMITED", "Too many tickets created recently. Please wait and try again."),
}

def get_rule(name: str) -> RateLimitRule:
    limit, window, code, message = DEFAULT_RULES[name]
    override = os.getenv(f"RATE_LIMIT_{name.upper()}")
    if override:
        try:
            limit_text, window_text = override.split("/", 1)
            limit, window = int(limit_text), int(window_text)
        except ValueError:
            raise ValueError(f"RATE_LIMIT_{name.upper()} must look like '<limit>/<window seconds>'") from None
        if limit < 1 or window < 1:
            raise ValueError(f"RATE_LIMIT_{name.upper()} must be positive")
    return RateLimitRule(name=name, limit=limit, window_seconds=window, code=code, message=message)

class RateLimitExceeded(Exception):
    def __init__(self, rule: RateLimitRule, retry_after: int):
        super().__init__(rule.name)
        self.rule = rule
        self.retry_after = retry_after

    def response_detail(self) -> dict:
        return {
            "code": self.rule.code,
            "limit": self.rule.name,
            "message": self.rule.message,
            "retry_after_seconds": self.retry_after,
        }

class RateLimiterUnavailable(Exception):
    """The counter store could not be reached. Requests fail closed rather than going unlimited."""

@dataclass(frozen=True)
class HitResult:
    count: int
    retry_after: int

class RateLimiter(Protocol):
    async def hit(self, key: str, window_seconds: int) -> HitResult: ...

def _window(window_seconds: int) -> tuple[datetime, datetime, int]:
    now = datetime.now(timezone.utc)
    start = int(now.timestamp()) // window_seconds * window_seconds
    window_start = datetime.fromtimestamp(start, timezone.utc)
    expires_at = window_start + timedelta(seconds=window_seconds)
    return window_start, expires_at, max(1, math.ceil((expires_at - now).total_seconds()))

class PostgresRateLimiter:
    CLEANUP_PROBABILITY = 0.02

    def __init__(self, sessionmaker):
        self._sessionmaker = sessionmaker

    async def hit(self, key: str, window_seconds: int) -> HitResult:
        window_start, expires_at, retry_after = _window(window_seconds)
        table = RateLimitCounter.__table__
        stmt = (
            pg_insert(table)
            .values(key=key, window_start=window_start, count=1, expires_at=expires_at)
            .on_conflict_do_update(index_elements=[table.c.key, table.c.window_start], set_={"count": table.c.count + 1})
            .returning(table.c.count)
        )
        try:
            # Its own short transaction: a hit counts even if the request it guards later fails.
            async with self._sessionmaker() as session, session.begin():
                count = (await session.execute(stmt)).scalar_one()
                if random.random() < self.CLEANUP_PROBABILITY:
                    await session.execute(delete(table).where(table.c.expires_at < datetime.now(timezone.utc)))
        except (SQLAlchemyError, OSError) as exc:
            # OSError covers connection-level failures (refused, timeout) that asyncpg raises
            # before SQLAlchemy can wrap them.
            raise RateLimiterUnavailable(type(exc).__name__) from exc
        return HitResult(count=count, retry_after=retry_after)

class MemoryRateLimiter:
    """Single-process store for the test suite only; it cannot enforce limits across workers."""

    def __init__(self):
        self._counts: dict[tuple[str, datetime], int] = {}
        self._lock = asyncio.Lock()

    async def hit(self, key: str, window_seconds: int) -> HitResult:
        window_start, _, retry_after = _window(window_seconds)
        async with self._lock:
            count = self._counts.get((key, window_start), 0) + 1
            self._counts[(key, window_start)] = count
        return HitResult(count=count, retry_after=retry_after)

    def reset(self) -> None:
        self._counts.clear()

def rate_limit_backend() -> str:
    return os.getenv("RATE_LIMIT_BACKEND", "postgres").strip().lower()

def build_rate_limiter() -> RateLimiter:
    backend = rate_limit_backend()
    if backend == "postgres":
        from app.database.connection import AsyncSessionLocal
        return PostgresRateLimiter(AsyncSessionLocal)
    if backend == "memory":
        if not is_test_process():
            raise RuntimeError("RATE_LIMIT_BACKEND=memory is only allowed in tests; use postgres.")
        return MemoryRateLimiter()
    raise RuntimeError(f"Unsupported RATE_LIMIT_BACKEND; expected 'postgres' or 'memory' (tests only).")

_limiter: RateLimiter | None = None

def get_rate_limiter() -> RateLimiter:
    """FastAPI dependency; tests may override it."""
    global _limiter
    if _limiter is None:
        _limiter = build_rate_limiter()
    return _limiter

def validate_rate_limit_config() -> None:
    """Startup check: a valid backend and well-formed rule overrides."""
    get_rate_limiter()
    for name in DEFAULT_RULES:
        get_rule(name)

def subject_key(rule_name: str, subject: str) -> str:
    digest = hashlib.sha256(f"{rule_name}\x00{subject}".encode("utf-8")).hexdigest()
    return f"{rule_name}:{digest[:64]}"

async def enforce(limiter: RateLimiter, rule_name: str, subject: str) -> None:
    """Counts one request for subject under the rule; raises RateLimitExceeded once over the limit."""
    rule = get_rule(rule_name)
    result = await limiter.hit(subject_key(rule.name, subject), rule.window_seconds)
    if result.count > rule.limit:
        raise RateLimitExceeded(rule, result.retry_after)
