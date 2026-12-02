import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically. Callers embedding Alembic (e.g. tests) can opt out.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
import os
import sys
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
load_dotenv()

from app.models import Base
from app.database.config import resolve_database_url
from app.database.migration_lock import acquire_migration_lock
from sqlalchemy.engine import make_url

target_metadata = Base.metadata
# Same rules as the app: DATABASE_URL normally, a validated local TEST_DATABASE_URL in tests.
config.set_main_option("sqlalchemy.url", resolve_database_url())

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        acquire_migration_lock(connection)
        context.run_migrations()


async def run_async_migrations() -> None:
    """In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    if sys.platform == "win32":
        import socket
        loop = asyncio.get_running_loop()
        orig_getaddrinfo = loop.getaddrinfo

        async def ipv4_first_getaddrinfo(host, port, *args, **kwargs):
            res = await orig_getaddrinfo(host, port, *args, **kwargs)
            return sorted(res, key=lambda x: 0 if x[0] == socket.AF_INET else 1)

        loop.getaddrinfo = ipv4_first_getaddrinfo

    url_str = config.get_main_option("sqlalchemy.url")
    connect_args = {}
    if url_str:
        parsed_url = make_url(url_str)
        if "timeout" in parsed_url.query:
            try:
                connect_args["timeout"] = float(parsed_url.query["timeout"])
            except ValueError:
                pass

    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""

    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
