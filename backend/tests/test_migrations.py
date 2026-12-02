"""Regression tests for the migration strategy: schema changes run as a controlled
one-shot step (`alembic upgrade head`), never as a side effect of API startup."""
import asyncio
import inspect
import io
import os
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import asyncpg
import pytest
import yaml
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import make_url

import isolation_guard
import app.main
from app.database.migration_lock import MIGRATION_ADVISORY_LOCK_KEY, acquire_migration_lock

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_migrations_render_offline_without_a_database():
    """`alembic upgrade head --sql` exercises every migration script without connecting anywhere."""
    cfg = isolation_guard.alembic_config()
    buffer = io.StringIO()
    cfg.output_buffer = buffer
    command.upgrade(cfg, "head", sql=True)
    sql = buffer.getvalue()
    for table in ("users", "tickets", "audit_logs", "approvals", "alembic_version"):
        assert f"CREATE TABLE {table}" in sql


def test_api_startup_does_not_run_migrations():
    source = inspect.getsource(app.main)
    assert "alembic" not in source
    assert "create_all" not in source
    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    cmd_line = next(line for line in dockerfile.splitlines() if line.startswith("CMD"))
    assert "alembic" not in cmd_line


def test_compose_runs_migrations_once_before_api():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert services["migrate"]["command"] == ["alembic", "upgrade", "head"]
    assert services["migrate"]["restart"] == "no"
    assert services["backend"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert "command" not in services["backend"]


def test_compose_has_no_default_jwt_secret():
    """Regression: compose used to fall back to a public secret (`${JWT_SECRET:-dev-...}`)."""
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    entries = [e for e in compose["services"]["backend"]["environment"] if e.startswith("JWT_SECRET=")]
    assert entries == ["JWT_SECRET=${JWT_SECRET:?Set JWT_SECRET in the root .env - see .env.example}"]
    assert ":-" not in entries[0]


def test_env_example_placeholder_secret_is_rejected():
    from app.auth.jwt import validate_jwt_secret
    lines = (REPO_ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    [placeholder] = [line.split("=", 1)[1] for line in lines if line.startswith("JWT_SECRET=")]
    with pytest.raises(ValueError):
        validate_jwt_secret(placeholder)


def test_dev_compose_ports_are_local_only():
    """The dev stack runs with ENVIRONMENT=development and known secrets; it must not listen publicly."""
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    for name, service in compose["services"].items():
        for mapping in service.get("ports", []):
            assert str(mapping).startswith("127.0.0.1:"), f"{name} publishes {mapping} on all interfaces"


class FakeConnection:
    def __init__(self, dialect_name):
        self.dialect = SimpleNamespace(name=dialect_name)
        self.executed = []

    def execute(self, statement, params=None):
        self.executed.append((str(statement), params))


def test_migration_lock_uses_bigint_advisory_lock_on_postgres():
    conn = FakeConnection("postgresql")
    acquire_migration_lock(conn)
    [(sql, params)] = conn.executed
    assert sql == "SELECT pg_advisory_xact_lock(CAST(:key AS BIGINT))"
    assert params == {"key": MIGRATION_ADVISORY_LOCK_KEY}
    assert 0 < MIGRATION_ADVISORY_LOCK_KEY < 2**63


def test_migration_lock_is_a_noop_without_advisory_locks():
    conn = FakeConnection("sqlite")
    acquire_migration_lock(conn)
    assert conn.executed == []


def test_online_upgrade_takes_lock_before_migrating(tmp_path, monkeypatch):
    """Runs env.py's real online path (on SQLite) and checks the lock is taken before any migration runs.

    (SQLite has no transactional DDL, so the in-transaction behaviour is covered by the Postgres test.)
    """
    db_file = tmp_path / "migrate.db"
    # In a test process env.py migrates TEST_DATABASE_URL (validated: SQLite or a local test DB).
    monkeypatch.setenv("TEST_DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    calls = []

    def record(connection):
        calls.append({"schema_existed": sa_inspect(connection).has_table("alembic_version")})

    with patch("app.database.migration_lock.acquire_migration_lock", side_effect=record):
        command.upgrade(isolation_guard.alembic_config(), "head")

    assert calls == [{"schema_existed": False}]
    with sqlite3.connect(db_file) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"users", "tickets", "audit_logs", "approvals", "alembic_version"} <= tables


# Test-only driver: runs the real `alembic upgrade head`, reporting when the migration lock is
# held and optionally pausing there, so the test can observe a second migrator waiting on it.
LOCK_DRIVER = """
import os, pathlib, sys, time
backend = sys.argv[1]
sys.path.insert(0, backend)
import app.database.migration_lock as migration_lock
real_acquire = migration_lock.acquire_migration_lock

def acquire_and_report(connection):
    real_acquire(connection)
    print("LOCKED", flush=True)
    hold = os.environ.get("HOLD_UNTIL_FILE")
    deadline = time.monotonic() + 90
    while hold and not pathlib.Path(hold).exists() and time.monotonic() < deadline:
        time.sleep(0.05)

migration_lock.acquire_migration_lock = acquire_and_report  # env.py imports it after this
from alembic import command
from alembic.config import Config
cfg = Config(os.path.join(backend, "alembic.ini"))
cfg.attributes["configure_logger"] = False
command.upgrade(cfg, "head")
print("DONE", flush=True)
"""


class Migrator:
    """A migration subprocess whose stdout lines are collected in the background."""

    def __init__(self, driver, env):
        self.lines = []
        self.proc = subprocess.Popen(
            [sys.executable, str(driver), str(REPO_ROOT / "backend")],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.lines.append(line.rstrip())

    def saw(self, marker, within=0.0):
        deadline = time.monotonic() + within
        while marker not in self.lines:
            if time.monotonic() >= deadline or self.proc.poll() is not None:
                time.sleep(0.2)  # let the reader drain the last lines
                return marker in self.lines
            time.sleep(0.05)
        return True

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=30)


def asyncpg_dsn(sqlalchemy_url):
    return make_url(sqlalchemy_url).set(drivername="postgresql").render_as_string(hide_password=False)


async def pg_fetchval(dsn, query, *args):
    conn = await asyncpg.connect(dsn, timeout=5)
    try:
        return await conn.fetchval(query, *args)
    finally:
        await conn.close()


async def pg_execute(dsn, statement):
    conn = await asyncpg.connect(dsn, timeout=5)
    try:
        await conn.execute(statement)
    finally:
        await conn.close()


def advisory_lock_count(dsn, db_name, granted):
    """Holders (granted=True) or waiters (granted=False) of the migration lock in db_name."""
    return asyncio.run(pg_fetchval(
        dsn,
        "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
        "WHERE l.locktype = 'advisory' AND l.classid = $1 AND l.objid = $2 AND l.objsubid = 1 "
        "AND l.granted = $3 AND d.datname = $4",
        MIGRATION_ADVISORY_LOCK_KEY >> 32, MIGRATION_ADVISORY_LOCK_KEY & 0xFFFFFFFF, granted, db_name,
    ))


def wait_for(predicate, within):
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return predicate()


def has_alembic_version(dsn):
    return asyncio.run(pg_fetchval(dsn, "SELECT to_regclass('public.alembic_version')")) is not None


@pytest.mark.db
def test_advisory_lock_serializes_concurrent_migrations(tmp_path):
    """Two real `alembic upgrade head` processes on a fresh database: the second must wait on the
    advisory lock while the first holds it, then find the schema already migrated.

    Fails without the lock: the second process would report LOCKED immediately and no waiter
    would appear in pg_locks (and the two would race to create the same tables).
    """
    db_name = f"nexora_test_lock_{uuid.uuid4().hex[:10]}"
    fresh_url = make_url(isolation_guard.TEST_DATABASE_URL).set(database=db_name).render_as_string(hide_password=False)
    admin_dsn, fresh_dsn = asyncpg_dsn(isolation_guard.TEST_DATABASE_URL), asyncpg_dsn(fresh_url)
    asyncio.run(pg_execute(admin_dsn, f'CREATE DATABASE "{db_name}"'))
    migrators = []
    try:
        driver = tmp_path / "migrate_with_pause.py"
        driver.write_text(LOCK_DRIVER, encoding="utf-8")
        release_first = tmp_path / "release-first"
        env = {
            **os.environ, "NEXORA_TEST_MODE": "1", "TEST_DATABASE_URL": fresh_url,
            "DATABASE_URL": fresh_url, "PYTHONDONTWRITEBYTECODE": "1",
        }

        first = Migrator(driver, {**env, "HOLD_UNTIL_FILE": str(release_first)})
        migrators.append(first)
        assert first.saw("LOCKED", within=60), first.lines
        assert advisory_lock_count(fresh_dsn, db_name, granted=True) == 1
        assert not has_alembic_version(fresh_dsn)  # both start from the same pre-migration state

        second = Migrator(driver, env)
        migrators.append(second)
        assert wait_for(lambda: advisory_lock_count(fresh_dsn, db_name, granted=False) == 1, within=30), \
            "second migrator never waited on the advisory lock"
        assert not second.saw("LOCKED", within=2.0), "second migrator ran while the first held the lock"
        assert not has_alembic_version(fresh_dsn)

        release_first.touch()
        assert first.saw("DONE", within=60), first.lines
        assert second.saw("LOCKED", within=60) and second.saw("DONE", within=60), second.lines
        assert first.proc.wait(timeout=60) == 0, first.lines
        assert second.proc.wait(timeout=60) == 0, second.lines

        tables = asyncio.run(pg_fetchval(
            fresh_dsn, "SELECT string_agg(tablename, ',') FROM pg_tables WHERE schemaname = 'public'"
        )).split(",")
        assert {"users", "tickets", "audit_logs", "approvals", "alembic_version"} <= set(tables)
        head = ScriptDirectory.from_config(isolation_guard.alembic_config()).get_current_head()
        assert asyncio.run(pg_fetchval(fresh_dsn, "SELECT version_num FROM alembic_version")) == head
    finally:
        for migrator in migrators:
            migrator.stop()
        # Only the disposable database this test created.
        asyncio.run(pg_execute(admin_dsn, f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))


@pytest.mark.db
def test_migrations_upgrade_downgrade_upgrade_on_a_fresh_database():
    """Every migration (including rate_limit_counters) is reversible and re-appliable."""
    db_name = f"nexora_test_rev_{uuid.uuid4().hex[:10]}"
    fresh_url = make_url(isolation_guard.TEST_DATABASE_URL).set(database=db_name).render_as_string(hide_password=False)
    admin_dsn, fresh_dsn = asyncpg_dsn(isolation_guard.TEST_DATABASE_URL), asyncpg_dsn(fresh_url)
    asyncio.run(pg_execute(admin_dsn, f'CREATE DATABASE "{db_name}"'))
    env = {**os.environ, "NEXORA_TEST_MODE": "1", "TEST_DATABASE_URL": fresh_url, "PYTHONDONTWRITEBYTECODE": "1"}

    def alembic(*args):
        result = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=REPO_ROOT / "backend",
                                env=env, capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]

    def has_table(name):
        return asyncio.run(pg_fetchval(fresh_dsn, f"SELECT to_regclass('public.{name}')")) is not None

    try:
        alembic("upgrade", "head")
        assert has_table("rate_limit_counters") and has_table("tickets") and has_table("conversations")
        alembic("downgrade", "-1")
        assert not has_table("conversations") and has_table("rate_limit_counters") and has_table("tickets")
        alembic("downgrade", "-1")
        assert not has_table("rate_limit_counters") and has_table("tickets")
        alembic("upgrade", "head")
        assert has_table("rate_limit_counters") and has_table("conversations")
        head = ScriptDirectory.from_config(isolation_guard.alembic_config()).get_current_head()
        assert asyncio.run(pg_fetchval(fresh_dsn, "SELECT version_num FROM alembic_version")) == head
    finally:
        asyncio.run(pg_execute(admin_dsn, f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
