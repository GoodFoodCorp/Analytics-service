"""Connection retry, migration runner and ping, with fake asyncpg objects."""

from __future__ import annotations

import asyncpg
import pytest

from app.adapter.postgres import db


class FakeTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, applied: list[str]) -> None:
        self.applied = applied
        self.executed: list[tuple] = []

    async def execute(self, sql, *args):
        self.executed.append((sql, *args))

    async def fetch(self, sql):
        return [{"version": v} for v in self.applied]

    def transaction(self):
        return FakeTransaction()


class FakeAcquire:
    def __init__(self, conn) -> None:
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


class FakePool:
    def __init__(self, conn) -> None:
        self.conn = conn

    def acquire(self):
        return FakeAcquire(self.conn)


async def no_sleep(_):
    return None


@pytest.mark.asyncio
async def test_connect_retries_until_the_database_is_ready(monkeypatch):
    attempts = []

    async def create_pool(**kwargs):
        attempts.append(kwargs)
        if len(attempts) < 3:
            raise OSError("not yet")
        return "pool"

    monkeypatch.setattr(db.asyncpg, "create_pool", create_pool)
    monkeypatch.setattr(db.asyncio, "sleep", no_sleep)

    assert await db.connect("postgres://x") == "pool"
    assert len(attempts) == 3
    assert attempts[0]["dsn"] == "postgres://x"


@pytest.mark.asyncio
async def test_connect_gives_up_after_the_last_attempt(monkeypatch):
    calls = []

    async def create_pool(**kwargs):
        calls.append(1)
        raise asyncpg.PostgresError("down")

    monkeypatch.setattr(db.asyncpg, "create_pool", create_pool)
    monkeypatch.setattr(db.asyncio, "sleep", no_sleep)

    with pytest.raises(RuntimeError, match="unreachable after 2 attempts"):
        await db.connect("postgres://x", attempts=2)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_migrate_applies_only_pending_files_in_order(monkeypatch, tmp_path):
    (tmp_path / "0001_a.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "0002_b.sql").write_text("SELECT 2;", encoding="utf-8")
    (tmp_path / "0003_c.sql").write_text("SELECT 3;", encoding="utf-8")
    monkeypatch.setattr(db, "MIGRATIONS_DIR", tmp_path)
    conn = FakeConn(applied=["0001_a.sql"])

    await db.migrate(FakePool(conn))

    assert [e[0] for e in conn.executed if e[0].startswith("SELECT")] == ["SELECT 2;", "SELECT 3;"]
    recorded = [e[1] for e in conn.executed if e[0].startswith("INSERT INTO schema_migrations")]
    assert recorded == ["0002_b.sql", "0003_c.sql"]


@pytest.mark.asyncio
async def test_the_real_migrations_directory_is_not_empty():
    assert list(db.MIGRATIONS_DIR.glob("*.sql"))


@pytest.mark.asyncio
async def test_ping_runs_a_trivial_query():
    conn = FakeConn(applied=[])
    await db.ping(FakePool(conn))
    assert conn.executed == [("SELECT 1",)]
