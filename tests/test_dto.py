"""Domain -> wire mapping."""

from __future__ import annotations

from datetime import UTC, date, datetime

from app.adapter.http.dto import to_response
from app.domain.metrics import DayPoint, Metrics, RestaurantBreakdown, TopDish

NOW = datetime(2026, 10, 10, 12, 0, tzinfo=UTC)


def sample(**overrides) -> Metrics:
    base = {
        "period_days": 7,
        "revenue_cents": 3000,
        "orders_count": 3,
        "cancelled_count": 1,
        "average_basket_cents": 1500,
        "orders_by_status": {"DELIVERED": 2, "CANCELLED": 1},
        "revenue_by_day": [DayPoint(day=date(2026, 10, 10), revenue_cents=3000, orders_count=2)],
        "top_dishes": [TopDish(menu_item_id="m1", name="Burger", quantity=4, revenue_cents=2000)],
        "top_restaurants": [
            RestaurantBreakdown(restaurant_id="r1", name="Republique", revenue_cents=3000, orders_count=2)
        ],
        "computed_at": NOW,
    }
    return Metrics(**{**base, **overrides})


def test_every_field_is_mapped():
    body = to_response(sample(restaurant_id="r1", restaurant_name="Republique")).model_dump(mode="json")

    assert body["period_days"] == 7
    assert body["revenue_cents"] == 3000
    assert body["orders_by_status"] == {"DELIVERED": 2, "CANCELLED": 1}
    assert body["revenue_by_day"] == [{"day": "2026-10-10", "revenue_cents": 3000, "orders_count": 2}]
    assert body["top_dishes"][0] == {"menu_item_id": "m1", "name": "Burger", "quantity": 4, "revenue_cents": 2000}
    assert body["top_restaurants"][0]["restaurant_id"] == "r1"
    assert body["restaurant_id"] == "r1"
    assert body["restaurant_name"] == "Republique"


def test_network_scope_has_no_restaurant():
    body = to_response(sample()).model_dump()
    assert body["restaurant_id"] is None
    assert body["restaurant_name"] is None
