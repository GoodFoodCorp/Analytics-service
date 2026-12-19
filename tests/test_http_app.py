"""HTTP layer through the real FastAPI app: routes, middleware, error mapping."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import main
from app.adapter.http import middleware
from app.adapter.http.router import build_health_router, build_router
from app.config import Settings
from app.domain.errors import DomainError, ErrorCode
from app.domain.metrics import Metrics

SECRET = "test-secret"
NOW = datetime(2026, 10, 10, 12, 0, tzinfo=UTC)

settings = Settings(
    port=8091,
    log_level="info",
    database_url="postgres://x/y",
    jwt_secret=SECRET,
    order_service_url="http://order",
    franchise_service_url="http://franchise",
    service_api_key="svc",
    cache_ttl_seconds=60,
)


def token(**claims) -> str:
    payload = {
        "sub": "u1",
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        "typ": "access",
        "iss": "goodfood-auth",
        "aud": "goodfood-api",
        **claims,
    }
    return jwt.encode(payload, SECRET, algorithm="HS256")


def metrics(restaurant_id: str | None = None) -> Metrics:
    return Metrics(
        period_days=30,
        revenue_cents=100,
        orders_count=1,
        cancelled_count=0,
        average_basket_cents=100,
        orders_by_status={"DELIVERED": 1},
        revenue_by_day=[],
        top_dishes=[],
        top_restaurants=[],
        computed_at=NOW,
        restaurant_id=restaurant_id,
    )


class FakeUseCases:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.error: DomainError | None = None

    async def network_overview(self, actor, days):
        self.calls.append(("network", actor.user_id, days))
        if self.error:
            raise self.error
        return metrics()

    async def restaurant_overview(self, actor, days, restaurant_id):
        self.calls.append(("restaurant", actor.user_id, days, restaurant_id))
        return metrics(restaurant_id)


@pytest.fixture
def use_cases():
    return FakeUseCases()


@pytest.fixture
def client(use_cases, monkeypatch):
    monkeypatch.setattr(middleware, "get_settings", lambda: settings)
    app = FastAPI()
    app.dependency_overrides[middleware.get_settings] = lambda: settings
    app.add_middleware(middleware.RequestContextMiddleware)
    app.add_exception_handler(DomainError, _handler)
    app.include_router(build_router(lambda: use_cases))
    return TestClient(app)


async def _handler(request, exc):
    # Reuse the production handler through the real app factory.
    real = main.create_app()
    return await real.exception_handlers[DomainError](request, exc)


def bearer(**claims) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(**claims)}"}


def test_network_route_delegates_with_the_default_period(client, use_cases):
    response = client.get("/api/analytics/network", headers=bearer(sub="adm"))

    assert response.status_code == 200
    assert response.json()["revenue_cents"] == 100
    assert use_cases.calls == [("network", "adm", 30)]


def test_restaurant_route_forwards_days_and_restaurant_id(client, use_cases):
    response = client.get("/api/analytics/restaurant?days=7&restaurantId=r9", headers=bearer())

    assert response.status_code == 200
    assert response.json()["restaurant_id"] == "r9"
    assert use_cases.calls == [("restaurant", "u1", 7, "r9")]


@pytest.mark.parametrize("days", ["0", "366", "abc"])
def test_out_of_range_period_is_rejected_before_the_use_case(client, use_cases, days):
    assert client.get(f"/api/analytics/network?days={days}", headers=bearer()).status_code == 422
    assert use_cases.calls == []


def test_a_request_without_token_is_unauthorized(client):
    assert client.get("/api/analytics/network").status_code == 401


def test_the_session_cookie_is_accepted(client, use_cases):
    client.cookies.set("auth_token", token(sub="web"))
    assert client.get("/api/analytics/network").status_code == 200
    assert use_cases.calls[0][1] == "web"


@pytest.mark.parametrize(
    ("code", "status"),
    [(ErrorCode.VALIDATION, 400), (ErrorCode.FORBIDDEN, 403), (ErrorCode.UPSTREAM, 502)],
)
def test_domain_errors_map_to_http_statuses(client, use_cases, code, status):
    use_cases.error = DomainError(code, "nope")

    response = client.get("/api/analytics/network", headers={**bearer(), "X-Request-ID": "rid-1"})

    assert response.status_code == status
    assert response.json() == {"error": "nope", "request_id": "rid-1"}


def test_the_request_id_is_echoed_or_generated(client):
    echoed = client.get("/api/analytics/network", headers={**bearer(), "X-Request-ID": "abc"})
    generated = client.get("/api/analytics/network", headers=bearer())

    assert echoed.headers["X-Request-ID"] == "abc"
    assert len(generated.headers["X-Request-ID"]) == 36


def test_each_request_emits_a_structured_log_line(client, caplog):
    with caplog.at_level(logging.INFO, logger="analytics"):
        client.get("/api/analytics/network", headers={**bearer(), "X-Request-ID": "log-1"})

    record = next(r for r in caplog.records if r.message == "http_request")
    assert (record.request_id, record.method, record.path, record.status) == (
        "log-1",
        "GET",
        "/api/analytics/network",
        200,
    )


def test_liveness_is_always_ok():
    app = FastAPI()
    app.include_router(build_health_router(_ping_ok))
    assert TestClient(app).get("/healthz").json() == {"status": "ok"}


def test_readiness_follows_the_database():
    async def down():
        raise ConnectionError("db down")

    ok_app, ko_app = FastAPI(), FastAPI()
    ok_app.include_router(build_health_router(_ping_ok))
    ko_app.include_router(build_health_router(down))

    assert TestClient(ok_app).get("/readyz").json() == {"status": "ready"}
    ko = TestClient(ko_app).get("/readyz")
    assert ko.status_code == 503
    assert ko.json() == {"status": "db unavailable"}


async def _ping_ok() -> None:
    return None


def test_json_log_formatter_emits_one_json_object():
    record = logging.LogRecord("analytics", logging.WARNING, __file__, 1, "hello %s", ("you",), None)
    record.request_id = "r1"
    record.status = 200

    payload = json.loads(main.JsonLogFormatter().format(record))

    assert payload == {
        "level": "warning",
        "service": "analytics-service",
        "message": "hello you",
        "request_id": "r1",
        "status": 200,
    }


def test_configure_logging_installs_a_single_json_handler():
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers, root.level
    try:
        main.configure_logging("debug")
        assert len(root.handlers) == 1
        assert isinstance(root.handlers[0].formatter, main.JsonLogFormatter)
        assert root.level == logging.DEBUG

        main.configure_logging("not-a-level")
        assert root.level == logging.INFO
    finally:
        root.handlers = saved_handlers
        root.setLevel(saved_level)


def test_lifespan_wires_the_app_and_closes_the_pool(monkeypatch):
    events: list[str] = []

    class Pool:
        async def close(self):
            events.append("closed")

    async def connect(url):
        events.append(f"connect:{url}")
        return Pool()

    async def migrate(pool):
        events.append("migrate")

    async def ping(pool):
        events.append("ping")

    monkeypatch.setattr(main.db, "connect", connect)
    monkeypatch.setattr(main.db, "migrate", migrate)
    monkeypatch.setattr(main.db, "ping", ping)

    app = main.create_app()
    with TestClient(app) as running:
        assert running.get("/readyz").json() == {"status": "ready"}
        assert running.get("/healthz").status_code == 200
        assert running.get("/docs/openapi.json").status_code == 200

    assert events[:2] == [f"connect:{main.get_settings().database_url}", "migrate"]
    assert "ping" in events
    assert events[-1] == "closed"
