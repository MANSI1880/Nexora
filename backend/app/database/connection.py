import os
from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from app.database.config import resolve_database_url

env_path = os.path.join(os.path.dirname(__file__), "../../.env")
root_env_path = os.path.join(os.path.dirname(__file__), "../../../.env")
# Real environment variables take precedence over .env files (tests rely on this
# to pin DATABASE_URL); the root .env takes precedence over backend/.env.
load_dotenv(root_env_path)
load_dotenv(env_path)

# DATABASE_URL (or the local default); in a test process, a validated local TEST_DATABASE_URL instead.
DATABASE_URL = resolve_database_url()

from sqlalchemy import NullPool
engine = create_async_engine(DATABASE_URL, echo=False, poolclass=NullPool)
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
