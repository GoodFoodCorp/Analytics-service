"""The real FastAPI app (lifespan, migrations, auth, use cases, clients) with
a real Postgres; order-service and franchise-service are a local fake."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import asyncpg
import jwt
import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import get_settings
from tests.integration.conftest import TEST_DATABASE_URL, schema_dsn

pytestmark = pytest.mark.integration

SECRET = "integration-secret-0123456789-abcdef"
SERVICE_KEY = "integration-service-key"


def order(order_id, restaurant_id, status, amount, placed_at, items=()):
    return {
        "id": order_id,
        "restaurant_id": restaurant_id,
        "status": status,
        "total_amount_cents": amount,
        "placed_at": placed_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": [
            {"menu_item_id": i, "menu_item_name": n, "quantity": q, "unit_price_cents": p} for i, n, q, p in items
        ],
    }


def bearer(token_type="access", **claims):
    payload = {
        "sub": "u1",
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        "typ": token_type,
        "iss": "goodfood-auth",
        "aud": "goodfood-api",
        **claims,
    }
    return {"Authorization": f"Bearer {jwt.encode(payload, SECRET, algorithm='HS256')}"}


ADMIN = {"sub": "admin-1", "role_slugs": ["admin"]}
MANAGER_R1 = {"sub": "mgr-1", "role_slugs": ["manager"], "tenant_id": "r1"}


@pytest.fixture
def client(schema_name, upstream, monkeypatch):
    midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    today = midnight + timedelta(seconds=1)
    yesterday = midnight - timedelta(hours=12)
    old = midnight - timedelta(days=20)
    upstream.restaurants = [{"id": "r1", "name": "Republique"}, {"id": "r2", "name": "Bastille"}]
    upstream.orders = {
        "r1": [
            order("o1", "r1", "DELIVERED", 1000, today, [("m1", "Burger", 2, 400), ("m2", "Fries", 1, 200)]),
            order("o2", "r1", "CANCELLED", 5000, today, [("m1", "Burger", 9, 400)]),
            order("o3", "r1", "DELIVERED", 2000, yesterday, [("m1", "Burger", 1, 400)]),
            order("o4", "r1", "DELIVERED", 7777, old),
            order("o5", "r1", "PREPARING", 500, today),
        ],
        "r2": [order("o6", "r2", "DELIVERED", 3000, today, [("m3", "Salad", 3, 1000)])],
    }
    for key, value in {
        "DATABASE_URL": schema_dsn(schema_name),
        "JWT_SECRET": SECRET,
        "SERVICE_API_KEY": SERVICE_KEY,
        "ORDER_SERVICE_URL": upstream.url,
        "FRANCHISE_SERVICE_URL": upstream.url,
        "CACHE_TTL_SECONDS": "60",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    root = logging.getLogger()
    saved = (list(root.handlers), root.level)
    try:
        with TestClient(main.create_app()) as test_client:
            yield test_client
    finally:
        root.handlers, root.level = saved
        get_settings.cache_clear()


def snapshot_scopes(schema: str) -> list[str]:
    async def read():
        conn = await asyncpg.connect(TEST_DATABASE_URL)
        try:
            return [r["scope_key"] for r in await conn.fetch(f'SELECT scope_key FROM "{schema}".metric_snapshots')]
        finally:
            await conn.close()

    return asyncio.run(read())


def test_readiness_checks_the_real_database(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").status_code == 200


def test_manager_gets_the_kpis_of_their_own_restaurant(client, upstream):
    response = client.get("/api/analytics/restaurant?days=7", headers=bearer(**MANAGER_R1))

    assert response.status_code == 200
    body = response.json()
    # o1 + o3 + o5 count; the cancelled o2 and the 20-day-old o4 never earn revenue.
    assert body["restaurant_id"] == "r1"
    assert body["restaurant_name"] == "Republique"
    assert body["revenue_cents"] == 3500
    assert body["orders_count"] == 4
    assert body["cancelled_count"] == 1
    assert body["orders_by_status"] == {"DELIVERED": 2, "CANCELLED": 1, "PREPARING": 1}
    assert len(body["revenue_by_day"]) == 7
    assert sum(point["revenue_cents"] for point in body["revenue_by_day"]) == 3500
    assert body["top_dishes"][0]["name"] == "Burger"
    assert body["top_dishes"][0]["quantity"] == 3


def test_every_order_page_is_fetched_with_the_service_key(client, upstream):
    client.get("/api/analytics/restaurant", headers=bearer(**MANAGER_R1))

    calls = upstream.order_calls()
    assert [c["query"]["offset"] for c in calls] == [["0"], ["2"], ["4"]]  # 5 orders, 2 per page
    assert all(c["headers"]["X-Service-Key"] == SERVICE_KEY for c in calls)
    franchise = [r for r in upstream.requests if r["path"] == "/api/restaurants"]
    assert franchise[0]["headers"]["Authorization"].startswith("Bearer ")


def test_admin_network_view_aggregates_every_restaurant(client):
    response = client.get("/api/analytics/network?days=7", headers=bearer(**ADMIN))

    assert response.status_code == 200
    body = response.json()
    assert body["revenue_cents"] == 6500
    assert [(r["name"], r["revenue_cents"]) for r in body["top_restaurants"]] == [
        ("Republique", 3500),
        ("Bastille", 3000),
    ]


def test_second_request_is_served_from_the_postgres_snapshot(client, upstream, schema_name):
    first = client.get("/api/analytics/restaurant", headers=bearer(**MANAGER_R1))
    calls_after_first = len(upstream.order_calls())
    second = client.get("/api/analytics/restaurant", headers=bearer(**MANAGER_R1))

    assert snapshot_scopes(schema_name) == ["restaurant:r1:30"]
    assert second.json() == first.json()
    assert len(upstream.order_calls()) == calls_after_first


def test_admin_must_name_a_restaurant_and_may_read_any(client):
    assert client.get("/api/analytics/restaurant", headers=bearer(**ADMIN)).status_code == 400
    response = client.get("/api/analytics/restaurant?restaurantId=r2", headers=bearer(**ADMIN))
    assert response.status_code == 200
    assert response.json()["revenue_cents"] == 3000


def test_a_manager_cannot_read_another_restaurant_or_the_network(client, upstream):
    assert client.get("/api/analytics/restaurant?restaurantId=r2", headers=bearer(**MANAGER_R1)).status_code == 403
    assert client.get("/api/analytics/network", headers=bearer(**MANAGER_R1)).status_code == 403
    assert upstream.order_calls() == []


def test_only_access_tokens_are_accepted(client):
    assert client.get("/api/analytics/network").status_code == 401
    assert client.get("/api/analytics/network", headers=bearer(token_type="refresh", **ADMIN)).status_code == 401


def test_an_order_service_failure_is_a_bad_gateway_and_nothing_is_cached(client, upstream, schema_name):
    upstream.order_status = 500

    response = client.get("/api/analytics/restaurant", headers=bearer(**MANAGER_R1))

    assert response.status_code == 502
    assert snapshot_scopes(schema_name) == []
