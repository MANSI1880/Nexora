import os
import socket
import sys
from dotenv import load_dotenv
from sqlalchemy import NullPool
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from app.database.config import resolve_database_url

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

# DATABASE_URL (or the local default); in a test process, a validated local TEST_DATABASE_URL instead.
DATABASE_URL = resolve_database_url()

parsed_url = make_url(DATABASE_URL)
connect_args = {}
if "timeout" in parsed_url.query:
    try:
        connect_args["timeout"] = float(parsed_url.query["timeout"])
    except ValueError:
        pass

engine = create_async_engine(DATABASE_URL, echo=False, poolclass=NullPool, connect_args=connect_args)
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
