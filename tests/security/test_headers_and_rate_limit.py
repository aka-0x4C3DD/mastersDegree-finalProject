# SPDX-License-Identifier: Apache-2.0
"""Security tests for strict CSP/security headers and bounded rate limiter."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from clinicalgpt.security.headers import SecurityHeadersMiddleware, build_csp_header
from clinicalgpt.security.rate_limit import BoundedRateLimiter


def test_security_headers_and_no_store_on_api() -> None:
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware, enable_hsts=True)

    @app.get("/")
    def index() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/v1/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    client = TestClient(app, base_url="https://app.example.org")
    r_index = client.get("/")
    csp = r_index.headers["content-security-policy"]
    assert csp == build_csp_header()
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp
    assert "unsafe-eval" not in csp
    assert r_index.headers["x-content-type-options"] == "nosniff"
    assert r_index.headers["x-frame-options"] == "DENY"
    assert r_index.headers["referrer-policy"] == "no-referrer"
    assert "max-age=63072000" in r_index.headers["strict-transport-security"]

    r_api = client.get("/api/v1/health/live")
    assert r_api.headers["cache-control"] == "no-store"
    assert r_api.headers["pragma"] == "no-cache"


def test_bounded_rate_limiter_enforces_limit_and_evicts() -> None:
    limiter = BoundedRateLimiter(max_requests=2, window_seconds=10.0, max_clients=2)
    assert limiter.allow("c1", now=0.0)[0] is True
    assert limiter.allow("c1", now=1.0)[0] is True
    allowed, retry = limiter.allow("c1", now=2.0)
    assert allowed is False
    assert retry == 8.0
    assert limiter.allow("c1", now=11.0)[0] is True

    # Eviction caps tracked clients
    limiter.allow("c2", now=12.0)
    limiter.allow("c3", now=13.0)
    assert len(limiter._buckets) == 2


def test_invalid_limits_and_window_reset() -> None:
    import pytest

    for name in ("max_requests", "max_clients", "window_seconds"):
        with pytest.raises(ValueError, match=name):
            BoundedRateLimiter(**{name: 0})
    limiter = BoundedRateLimiter(max_requests=1, window_seconds=5)
    assert limiter.allow("a", now=1) == (True, 0)
    assert limiter.allow("a", now=5) == (False, 1)
    assert limiter.allow("a", now=6) == (True, 0)
    limiter.reset()
    assert limiter.allow("a", now=6) == (True, 0)
