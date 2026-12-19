"""Snapshot cache: SQL parameters and payload round trip, with a fake pool."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest

from app.adapter.postgres import snapshot_repository as repo_module
from app.adapter.postgres.snapshot_repository import SnapshotRepository
from app.domain.metrics import DayPoint, Metrics, RestaurantBreakdown, TopDish

NOW = datetime(2026, 10, 10, 12, 0, tzinfo=UTC)


def sample(**overrides) -> Metrics:
    base = {
        "period_days": 30,
        "revenue_cents": 2500,
        "orders_count": 2,
        "cancelled_count": 0,
        "average_basket_cents": 1250,
        "orders_by_status": {"DELIVERED": 2},
        "revenue_by_day": [DayPoint(day=date(2026, 10, 9), revenue_cents=2500, orders_count=2)],
        "top_dishes": [TopDish(menu_item_id="m1", name="Burger", quantity=3, revenue_cents=2100)],
        "top_restaurants": [
            RestaurantBreakdown(restaurant_id="r1", name="Republique", revenue_cents=2500, orders_count=2)
        ],
        "computed_at": NOW,
        "restaurant_id": "r1",
        "restaurant_name": "Republique",
    }
    return Metrics(**{**base, **overrides})


class FakePool:
    def __init__(self, row=None) -> None:
        self.row = row
        self.fetchrow_args: tuple = ()
        self.execute_args: tuple = ()

    async def fetchrow(self, *args):
        self.fetchrow_args = args
        return self.row

    async def execute(self, *args):
        self.execute_args = args


@pytest.mark.asyncio
async def test_a_stored_snapshot_round_trips():
    metrics = sample()
    pool = FakePool()
    repo = SnapshotRepository(pool)

    await repo.save("restaurant:r1", metrics)
    scope, payload, computed_at = pool.execute_args[1:]
    assert scope == "restaurant:r1"
    assert computed_at == NOW

    pool.row = {"payload": payload, "computed_at": NOW}
    restored = await repo.get_fresh("restaurant:r1", 60)

    assert restored == metrics
    assert pool.fetchrow_args[1:] == ("restaurant:r1", 60)


@pytest.mark.asyncio
async def test_no_fresh_snapshot_returns_none():
    assert await SnapshotRepository(FakePool(row=None)).get_fresh("network", 60) is None


@pytest.mark.asyncio
async def test_network_snapshot_keeps_optional_fields_empty():
    pool = FakePool()
    repo = SnapshotRepository(pool)
    await repo.save("network", sample(restaurant_id=None, restaurant_name=None))
    pool.row = {"payload": pool.execute_args[2], "computed_at": NOW}

    restored = await repo.get_fresh("network", 60)

    assert restored.restaurant_id is None
    assert restored.restaurant_name is None


def test_naive_timestamps_are_read_as_utc():
    parsed = repo_module._parse_datetime("2026-10-10T12:00:00")
    assert parsed == NOW


@pytest.mark.asyncio
async def test_payload_is_plain_json():
    pool = FakePool()
    await SnapshotRepository(pool).save("network", sample())
    decoded = json.loads(pool.execute_args[2])
    assert decoded["revenue_by_day"][0]["day"] == "2026-10-09"
    assert decoded["computed_at"] == NOW.isoformat()
