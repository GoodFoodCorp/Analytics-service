"""Integration fixtures: a real Postgres, one disposable schema per test.

Skipped as a whole when TEST_DATABASE_URL is absent, so a plain `pytest` on a
laptop (or the unit-test CI job) never needs a database. Downstream services
are never called: order-service and franchise-service are faked locally.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import asyncpg
import pytest

from app.adapter.postgres import db

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "")


def pytest_collection_modifyitems(config, items):
    here = os.path.dirname(__file__)
    skip = pytest.mark.skip(reason="TEST_DATABASE_URL is not set")
    for item in items:
        if str(item.fspath).startswith(here):
            item.add_marker(pytest.mark.integration)
            if not TEST_DATABASE_URL:
                item.add_marker(skip)


def schema_dsn(schema: str) -> str:
    """The test DSN pinned to a schema (asyncpg turns unknown DSN query
    parameters into server settings, so `search_path` applies to every pooled
    connection)."""
    separator = "&" if "?" in TEST_DATABASE_URL else "?"
    return f"{TEST_DATABASE_URL}{separator}search_path={schema}"


async def _admin(sql: str) -> None:
    conn = await asyncpg.connect(TEST_DATABASE_URL)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


@pytest.fixture
def schema_name():
    """A unique schema created before and dropped after each test."""
    name = f"it_{uuid.uuid4().hex[:12]}"
    asyncio.run(_admin(f'CREATE SCHEMA "{name}"'))
    try:
        yield name
    finally:
        asyncio.run(_admin(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))


@pytest.fixture
async def pool(schema_name):
    created = await db.connect(schema_dsn(schema_name), attempts=1)
    await db.migrate(created)
    try:
        yield created
    finally:
        await created.close()


class FakeUpstream:
    """Local HTTP server standing in for order-service and franchise-service."""

    def __init__(self) -> None:
        self.orders: dict[str, list[dict]] = {}
        self.restaurants: list[dict] = []
        self.order_status = 200
        self.page_size = 2
        self.requests: list[dict] = []
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> None:
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - http.server API
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                upstream.requests.append({"path": parsed.path, "query": query, "headers": dict(self.headers)})
                if parsed.path == "/internal/orders/sales":
                    self._orders(query)
                elif parsed.path == "/api/restaurants":
                    self._send(200, upstream.restaurants)
                else:
                    self._send(404, {})

            def _orders(self, query):
                if upstream.order_status != 200:
                    self._send(upstream.order_status, {})
                    return
                everything = upstream.orders.get(query["restaurantId"][0], [])
                offset = int(query["offset"][0])
                page = everything[offset : offset + upstream.page_size]
                more = offset + upstream.page_size < len(everything)
                extra = {"X-Next-Offset": str(offset + upstream.page_size)} if more else {}
                self._send(200, page, extra)

            def _send(self, status, body, headers=None):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    def order_calls(self) -> list[dict]:
        return [r for r in self.requests if r["path"] == "/internal/orders/sales"]


@pytest.fixture
def upstream():
    fake = FakeUpstream()
    fake.start()
    try:
        yield fake
    finally:
        fake.stop()
