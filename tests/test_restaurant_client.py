"""franchise-service client: restaurant id -> name directory."""

from __future__ import annotations

import httpx
import pytest

from app.adapter.clients import restaurants as restaurants_module
from app.adapter.clients.restaurants import RestaurantClient
from app.domain.errors import DomainError, ErrorCode


def install(monkeypatch, handler) -> None:
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        restaurants_module.httpx,
        "AsyncClient",
        lambda *a, **k: real_client(*a, transport=httpx.MockTransport(handler), **k),
    )


@pytest.mark.asyncio
async def test_returns_the_directory_and_forwards_the_callers_token(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[{"id": "r1", "name": "Republique"}, {"id": "r2", "name": "Montparnasse"}])

    install(monkeypatch, handler)

    names = await RestaurantClient("http://franchise/", 3.0).list_restaurants("tok")

    assert names == {"r1": "Republique", "r2": "Montparnasse"}
    assert seen[0].url.path == "/api/restaurants"
    assert seen[0].headers["Authorization"] == "Bearer tok"


@pytest.mark.asyncio
async def test_an_error_status_is_an_upstream_failure(monkeypatch):
    install(monkeypatch, lambda r: httpx.Response(500))

    with pytest.raises(DomainError) as excinfo:
        await RestaurantClient("http://franchise").list_restaurants("tok")

    assert excinfo.value.code == ErrorCode.UPSTREAM
    assert "500" in excinfo.value.message


@pytest.mark.asyncio
async def test_a_network_error_is_an_upstream_failure(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    install(monkeypatch, handler)

    with pytest.raises(DomainError) as excinfo:
        await RestaurantClient("http://franchise").list_restaurants("tok")

    assert excinfo.value.code == ErrorCode.UPSTREAM
    assert "unreachable" in excinfo.value.message
