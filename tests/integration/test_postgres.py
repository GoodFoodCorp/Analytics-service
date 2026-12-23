"""Persistence layer against a real Postgres: migrations and snapshot cache."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from app.adapter.postgres import db
from app.adapter.postgres.snapshot_repository import SnapshotRepository
from app.domain.metrics import DayPoint, Metrics, RestaurantBreakdown, TopDish

pytestmark = pytest.mark.integration

NOW = datetime(2026, 10, 10, 12, 0, tzinfo=UTC)


def sample(**overrides) -> Metrics:
    base = {
        "period_days": 30,
        "revenue_cents": 2500,
        "orders_count": 2,
        "cancelled_count": 1,
        "average_basket_cents": 1250,
        "orders_by_status": {"DELIVERED": 2, "CANCELLED": 1},
        "revenue_by_day": [DayPoint(day=date(2026, 10, 9), revenue_cents=2500, orders_count=2)],
        "top_dishes": [TopDish(menu_item_id="m1", name="Burger", quantity=3, revenue_cents=2100)],
        "top_restaurants": [
            RestaurantBreakdown(restaurant_id="r1", name="Republique", revenue_cents=2500, orders_count=2)
        ],
        "computed_at": datetime.now(UTC),
        "restaurant_id": "r1",
        "restaurant_name": "Republique",
    }
    return Metrics(**{**base, **overrides})


async def test_migrate_creates_the_schema_and_is_idempotent(pool):
    await db.migrate(pool)  # second run must be a no-op

    versions = [r["version"] for r in await pool.fetch("SELECT version FROM schema_migrations")]
    assert versions == ["0001_init.sql"]
    columns = {
        r["column_name"]: r["data_type"]
        for r in await pool.fetch(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'metric_snapshots'"
        )
    }
    assert columns == {"scope_key": "text", "payload": "jsonb", "computed_at": "timestamp with time zone"}


async def test_ping_succeeds_on_a_live_pool(pool):
    await db.ping(pool)


async def test_connect_reports_an_unreachable_database():
    with pytest.raises(RuntimeError, match="unreachable"):
        await db.connect("postgres://nobody@127.0.0.1:1/none", attempts=1)


async def test_a_saved_snapshot_round_trips_through_jsonb(pool):
    repo = SnapshotRepository(pool)
    original = sample()

    await repo.save("restaurant:r1", original)
    loaded = await repo.get_fresh("restaurant:r1", 60)

    assert loaded == original


async def test_unknown_scope_has_no_snapshot(pool):
    assert await SnapshotRepository(pool).get_fresh("network", 60) is None


async def test_saving_again_overwrites_the_same_scope(pool):
    repo = SnapshotRepository(pool)
    await repo.save("network", sample(revenue_cents=100))
    await repo.save("network", sample(revenue_cents=999))

    assert (await repo.get_fresh("network", 60)).revenue_cents == 999
    assert await pool.fetchval("SELECT count(*) FROM metric_snapshots") == 1


async def test_scopes_are_isolated(pool):
    repo = SnapshotRepository(pool)
    await repo.save("restaurant:r1", sample(revenue_cents=1))
    await repo.save("restaurant:r2", sample(revenue_cents=2))

    assert (await repo.get_fresh("restaurant:r1", 60)).revenue_cents == 1
    assert (await repo.get_fresh("restaurant:r2", 60)).revenue_cents == 2


async def test_a_stale_snapshot_is_ignored_but_a_longer_ttl_still_accepts_it(pool):
    repo = SnapshotRepository(pool)
    await repo.save("network", sample(computed_at=datetime.now(UTC) - timedelta(minutes=10)))

    assert await repo.get_fresh("network", 60) is None
    assert await repo.get_fresh("network", 3600) is not None


async def test_an_empty_metrics_object_round_trips(pool):
    repo = SnapshotRepository(pool)
    empty = sample(
        revenue_cents=0,
        orders_count=0,
        cancelled_count=0,
        average_basket_cents=0,
        orders_by_status={},
        revenue_by_day=[],
        top_dishes=[],
        top_restaurants=[],
        restaurant_id=None,
        restaurant_name=None,
    )
    await repo.save("network", empty)

    assert await repo.get_fresh("network", 60) == empty
