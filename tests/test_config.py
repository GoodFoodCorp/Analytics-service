"""Settings are read from the environment and validated."""

from __future__ import annotations

import pytest

from app.config import get_settings


@pytest.fixture(autouse=True)
def fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def set_required(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://u@h/db")
    monkeypatch.setenv("JWT_SECRET", "s3cret")
    monkeypatch.setenv("SERVICE_API_KEY", "key")


def test_defaults_apply_when_only_required_variables_are_set(monkeypatch):
    set_required(monkeypatch)
    for name in ("PORT", "LOG_LEVEL", "ORDER_SERVICE_URL", "FRANCHISE_SERVICE_URL", "CACHE_TTL_SECONDS"):
        monkeypatch.delenv(name, raising=False)

    settings = get_settings()

    assert settings.port == 8091
    assert settings.log_level == "info"
    assert settings.order_service_url == "http://localhost:8082"
    assert settings.franchise_service_url == "http://localhost:8089"
    assert settings.cache_ttl_seconds == 60
    assert settings.jwt_issuer == "goodfood-auth"
    assert settings.jwt_audience == "goodfood-api"


def test_overrides_are_read_from_the_environment(monkeypatch):
    set_required(monkeypatch)
    monkeypatch.setenv("PORT", "9000")
    monkeypatch.setenv("CACHE_TTL_SECONDS", "5")
    monkeypatch.setenv("JWT_ISSUER", "iss")
    monkeypatch.setenv("JWT_AUDIENCE", "aud")

    settings = get_settings()

    assert (settings.port, settings.cache_ttl_seconds) == (9000, 5)
    assert (settings.jwt_issuer, settings.jwt_audience) == ("iss", "aud")
    assert settings.database_url == "postgres://u@h/db"


@pytest.mark.parametrize("missing", ["DATABASE_URL", "JWT_SECRET", "SERVICE_API_KEY"])
def test_a_missing_required_variable_fails_fast(monkeypatch, missing):
    set_required(monkeypatch)
    monkeypatch.delenv(missing)

    with pytest.raises(RuntimeError, match=missing):
        get_settings()
