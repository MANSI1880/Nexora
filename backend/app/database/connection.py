import os
import socket
import sys
from dotenv import load_dotenv
from sqlalchemy import NullPool
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from app.database.config import resolve_database_url
from app.runtime import is_test_process

# On Windows, prioritize IPv4 over unreachable IPv6 addresses in DNS lookups
if sys.platform == "win32":
    _orig_getaddrinfo = socket.getaddrinfo
    def _ipv4_first_getaddrinfo(*args, **kwargs):
        res = _orig_getaddrinfo(*args, **kwargs)
        return sorted(res, key=lambda x: 0 if x[0] == socket.AF_INET else 1)
    socket.getaddrinfo = _ipv4_first_getaddrinfo

env_path = os.path.join(os.path.dirname(__file__), "../../.env")
root_env_path = os.path.join(os.path.dirname(__file__), "../../../.env")
# Real environment variables take precedence over .env files (tests rely on this
# to pin DATABASE_URL); the root .env takes precedence over backend/.env.
load_dotenv(root_env_path)
load_dotenv(env_path)

def _normalize_database_url(raw_url: str) -> tuple[str, dict]:
    """Normalize PostgreSQL URLs to asyncpg and map SSL query options into connect_args."""
    url_str = (raw_url or "").strip()
    if url_str.startswith("postgres://"):
        url_str = "postgresql+asyncpg://" + url_str[len("postgres://"):]
    elif url_str.startswith("postgresql://"):
        url_str = "postgresql+asyncpg://" + url_str[len("postgresql://"):]

    parsed = make_url(url_str)
    connect_args: dict = {}
    query = dict(parsed.query)

    if "timeout" in query:
        try:
            connect_args["timeout"] = float(query["timeout"])
        except ValueError:
            pass

    sslmode = query.pop("sslmode", None)
    ssl_param = query.pop("ssl", None)
    query.pop("channel_binding", None)

    if sslmode and str(sslmode).lower() in ("require", "verify-ca", "verify-full"):
        connect_args["ssl"] = "require"
    elif ssl_param and str(ssl_param).lower() in ("require", "true", "1"):
        connect_args["ssl"] = "require"

    if parsed.get_backend_name() == "postgresql" and parsed.drivername != "postgresql+asyncpg":
        parsed = parsed.set(drivername="postgresql+asyncpg")

    clean_url = parsed.set(query=query).render_as_string(hide_password=False)
    return clean_url, connect_args


# DATABASE_URL (or the local default); in a test process, a validated local TEST_DATABASE_URL instead.
DATABASE_URL, connect_args = _normalize_database_url(resolve_database_url())
parsed_url = make_url(DATABASE_URL)

engine_kwargs: dict = {
    "echo": False,
    "connect_args": connect_args,
}
if is_test_process() or parsed_url.get_backend_name() == "sqlite":
    # Keep NullPool in pytest/SQLite so function-scoped event loops never share connections.
    engine_kwargs["poolclass"] = NullPool
else:
    engine_kwargs["pool_pre_ping"] = True
    engine_kwargs["pool_recycle"] = 300
    engine_kwargs["pool_size"] = 5
    engine_kwargs["max_overflow"] = 10

engine = create_async_engine(DATABASE_URL, **engine_kwargs)
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
