"""Consumer side of the analytics-service -> order-service contract.

tests/contracts/analytics-order.contract.json is a copy of
contracts/analytics-order/ at the root of the workspace; order-service replays
the same file against its real router and handlers
(internal/adapter/http/contract_test.go). Here order-service is played from the
contract: only the exact requests the contract lists get an answer (method,
path, query, headers), so a client that changes what it sends fails this test
instead of failing in production.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.adapter.clients import orders as orders_module
from app.adapter.clients.orders import OrderClient
from app.domain.errors import DomainError

SERVICE_KEY = "contract-service-key"
CONTRACT = json.loads((Path(__file__).parent / "contracts" / "analytics-order.contract.json").read_text("utf-8"))
INTERACTIONS = {i["name"]: i for i in CONTRACT["interactions"]}
RESTAURANT = CONTRACT["ids"]["restaurant"]


def _matches(interaction: dict, request: httpx.Request) -> bool:
    expected = interaction["request"]
    if request.method != expected["method"] or request.url.path != expected["path"]:
        return False
    if dict(request.url.params) != expected.get("query", {}):
        return False
    return all(
        request.headers.get(k) == v.replace("${SERVICE_KEY}", SERVICE_KEY)
        for k, v in expected.get("headers", {}).items()
    )


def _provider(monkeypatch, names: list[str]) -> list[httpx.Request]:
    """Order-service as the contract describes it, restricted to `names`."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        for name in names:
            interaction = INTERACTIONS[name]
            if _matches(interaction, request):
                response = interaction["response"]
                return httpx.Response(response["status"], json=response["body"], headers=response.get("headers", {}))
        pytest.fail(f"request not in the contract: {request.method} {request.url}")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        orders_module.httpx,
        "AsyncClient",
        lambda *a, **k: real_client(*a, transport=httpx.MockTransport(handler), **k),
    )
    return seen


@pytest.mark.asyncio
async def test_walks_the_pages_and_reads_the_sales(monkeypatch):
    seen = _provider(monkeypatch, ["first page of sales", "last page of sales"])

    orders = await OrderClient("http://order", SERVICE_KEY).list_by_restaurant(RESTAURANT)

    assert [r.url.params["offset"] for r in seen] == ["0", "200"]
    assert len(orders) == 2
    order = orders[0]
    assert order.restaurant_id == RESTAURANT
    assert order.status == "DELIVERED"
    assert order.total_amount_cents == 2598
    assert order.placed_at.year == 2026 and order.placed_at.utcoffset().total_seconds() == 0
    assert [(i.name, i.quantity, i.unit_price_cents) for i in order.items] == [("Burger", 2, 1299)]


@pytest.mark.asyncio
async def test_a_restaurant_without_orders_is_an_empty_list(monkeypatch):
    _provider(monkeypatch, ["sales of a restaurant without orders"])

    assert await OrderClient("http://order", SERVICE_KEY).list_by_restaurant(RESTAURANT) == []


@pytest.mark.asyncio
async def test_a_refused_service_key_is_an_upstream_failure(monkeypatch):
    _provider(monkeypatch, ["sales with a wrong service key"])

    with pytest.raises(DomainError) as err:
        await OrderClient("http://order", "wrong-key").list_by_restaurant(RESTAURANT)
    assert "401" in str(err.value)


def test_every_interaction_has_a_consumer_test():
    covered = {
        "first page of sales",
        "last page of sales",
        "sales of a restaurant without orders",
        "sales with a wrong service key",
    }
    assert set(INTERACTIONS) == covered, "contract and consumer tests have diverged"
