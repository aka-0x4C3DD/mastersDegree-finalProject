# SPDX-License-Identifier: Apache-2.0
"""Security tests for OIDC PKCE (RS256 JWT), RBAC, CSRF/Origin checks, Host allowlist, logout."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import Depends, FastAPI, Response
from fastapi.testclient import TestClient
from joserfc import jwk, jwt

from clinicalgpt.config.settings import AuthMode, OIDCConfig, SecurityConfig, Settings
from clinicalgpt.schemas.auth import Role, UserPrincipal
from clinicalgpt.security.auth import (
    CSRF_COOKIE_BASE,
    CSRF_HEADER_NAME,
    HostAllowlistMiddleware,
    clear_session_cookies,
    get_current_principal,
    require_role,
    set_session_cookies,
    verify_csrf_and_origin,
)
from clinicalgpt.security.oidc import OIDCClient, OIDCError
from clinicalgpt.security.stores import InMemorySessionStore

ISSUER = "https://idp.example.org"
CLIENT_ID = "clinicalgpt-web"
REDIRECT_URI = "https://app.example.org/api/v1/auth/callback"


def _make_rsa_key_and_jwks() -> tuple[jwk.RSAKey, dict[str, object]]:
    key = jwk.RSAKey.generate_key(
        2048, parameters={"kid": "test-rsa-1", "use": "sig", "alg": "RS256"}
    )
    pub_dict = key.as_dict(private=False)
    return key, {"keys": [pub_dict]}


def _sign_id_token(
    key: jwk.RSAKey,
    *,
    nonce: str,
    sub: str = "user-123",
    aud: str = CLIENT_ID,
    iss: str = ISSUER,
    roles: list[str] | None = None,
    exp_offset: int = 600,
) -> str:
    now = int(time.time())
    claims: dict[str, object] = {
        "iss": iss,
        "sub": sub,
        "aud": aud,
        "iat": now,
        "exp": now + exp_offset,
        "nonce": nonce,
        "name": "Dr Test",
        "email": "dr@example.org",
    }
    if roles is not None:
        claims["roles"] = roles
    return jwt.encode({"alg": "RS256", "kid": "test-rsa-1"}, claims, key)


def _mock_idp_transport(
    key: jwk.RSAKey,
    jwks_doc: dict[str, object],
    *,
    captured: dict[str, str],
    roles: list[str],
    exp_offset: int = 600,
    token_nonce_override: str | None = None,
    token_aud: str = CLIENT_ID,
    token_iss: str = ISSUER,
) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "jwks_uri": f"{ISSUER}/jwks",
                },
            )
        if path == "/jwks":
            return httpx.Response(200, json=jwks_doc)
        if path == "/token":
            body = parse_qs(req.content.decode("utf-8"))
            captured["code_verifier"] = body["code_verifier"][0]
            nonce = token_nonce_override if token_nonce_override is not None else captured["nonce"]
            id_token = _sign_id_token(
                key,
                nonce=nonce,
                roles=roles,
                exp_offset=exp_offset,
                aud=token_aud,
                iss=token_iss,
            )
            return httpx.Response(200, json={"id_token": id_token, "token_type": "Bearer"})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def test_oidc_pkce_s256_rs256_flow_and_logout() -> None:
    key, jwks_doc = _make_rsa_key_and_jwks()
    captured: dict[str, str] = {}
    transport = _mock_idp_transport(key, jwks_doc, captured=captured, roles=["uploader"])
    cfg = OIDCConfig(
        issuer_url=ISSUER,
        client_id=CLIENT_ID,
        redirect_uri=REDIRECT_URI,
    )
    client = OIDCClient(cfg, transport=transport, pin_resolved_ip=False)
    # Bypass live DNS for synthetic issuer hostname
    client._egress._resolver = lambda host, port: ["93.184.216.34"]

    auth_url, pending = await client.begin_authorization()
    qs = parse_qs(urlsplit(auth_url).query)
    assert qs["code_challenge_method"] == ["S256"]
    expected_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(pending.code_verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert qs["code_challenge"] == [expected_challenge]
    captured["nonce"] = pending.nonce

    store = InMemorySessionStore()
    session = await client.complete_callback(
        code="auth-code-xyz",
        state=pending.state,
        session_store=store,
    )
    assert captured["code_verifier"] == pending.code_verifier
    assert session.user_id == "user-123"
    assert session.roles == frozenset({Role.UPLOADER})
    assert store.get(session.session_id) is not None

    client.logout(store, session.session_id)
    assert store.get(session.session_id) is None
    await client.aclose()


async def test_oidc_rejects_state_nonce_expired_and_audience_mismatch() -> None:
    key, jwks_doc = _make_rsa_key_and_jwks()
    cfg = OIDCConfig(issuer_url=ISSUER, client_id=CLIENT_ID, redirect_uri=REDIRECT_URI)
    store = InMemorySessionStore()

    # State mismatch
    c1 = OIDCClient(
        cfg,
        transport=_mock_idp_transport(key, jwks_doc, captured={"nonce": "n"}, roles=["reader"]),
        pin_resolved_ip=False,
    )
    c1._egress._resolver = lambda host, port: ["93.184.216.34"]
    await c1.begin_authorization()
    with pytest.raises(OIDCError, match="state"):
        await c1.complete_callback(code="c", state="wrong-state", session_store=store)
    await c1.aclose()

    # Nonce mismatch
    cap2: dict[str, str] = {}
    c2 = OIDCClient(
        cfg,
        transport=_mock_idp_transport(
            key, jwks_doc, captured=cap2, roles=["reader"], token_nonce_override="bad-nonce"
        ),
        pin_resolved_ip=False,
    )
    c2._egress._resolver = lambda host, port: ["93.184.216.34"]
    _, p2 = await c2.begin_authorization()
    cap2["nonce"] = p2.nonce
    with pytest.raises(OIDCError, match=r"claims|nonce"):
        await c2.complete_callback(code="c", state=p2.state, session_store=store)
    await c2.aclose()

    # Expired token
    cap3: dict[str, str] = {}
    c3 = OIDCClient(
        cfg,
        transport=_mock_idp_transport(
            key, jwks_doc, captured=cap3, roles=["reader"], exp_offset=-120
        ),
        pin_resolved_ip=False,
    )
    c3._egress._resolver = lambda host, port: ["93.184.216.34"]
    _, p3 = await c3.begin_authorization()
    cap3["nonce"] = p3.nonce
    with pytest.raises(OIDCError, match="claims"):
        await c3.complete_callback(code="c", state=p3.state, session_store=store)
    await c3.aclose()

    # Audience mismatch
    cap4: dict[str, str] = {}
    c4 = OIDCClient(
        cfg,
        transport=_mock_idp_transport(
            key, jwks_doc, captured=cap4, roles=["reader"], token_aud="other-client"
        ),
        pin_resolved_ip=False,
    )
    c4._egress._resolver = lambda host, port: ["93.184.216.34"]
    _, p4 = await c4.begin_authorization()
    cap4["nonce"] = p4.nonce
    with pytest.raises(OIDCError, match="claims"):
        await c4.complete_callback(code="c", state=p4.state, session_store=store)
    await c4.aclose()


def _build_test_oidc_app() -> tuple[FastAPI, InMemorySessionStore]:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        auth_mode=AuthMode.OIDC,
        oidc=OIDCConfig(
            issuer_url=ISSUER,
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            cookie_secure=True,
        ),
        security=SecurityConfig(
            host="127.0.0.1",
            allowed_hosts=("app.example.org", "testserver"),
            allowed_origins=("https://app.example.org",),
        ),
    )
    store = InMemorySessionStore()
    app = FastAPI()
    app.state.settings = settings
    app.state.session_store = store
    app.add_middleware(HostAllowlistMiddleware, allowed_hosts=settings.security.allowed_hosts)

    @app.get("/reader")
    def reader_route(p: UserPrincipal = Depends(require_role(Role.READER))) -> dict[str, str]:  # noqa: B008
        return {"user": p.user_id}

    @app.post("/upload", dependencies=[Depends(verify_csrf_and_origin)])
    def upload_route(p: UserPrincipal = Depends(require_role(Role.UPLOADER))) -> dict[str, str]:  # noqa: B008
        return {"user": p.user_id}

    @app.post("/admin", dependencies=[Depends(verify_csrf_and_origin)])
    def admin_route(p: UserPrincipal = Depends(require_role(Role.ADMIN))) -> dict[str, str]:  # noqa: B008
        return {"user": p.user_id}

    @app.post("/logout", dependencies=[Depends(verify_csrf_and_origin)])
    def logout_route(
        response: Response,
        p: UserPrincipal = Depends(get_current_principal),  # noqa: B008
    ) -> dict[str, bool]:
        if p.session_id:
            store.delete(p.session_id)
        clear_session_cookies(response, secure=True)
        return {"ok": True}

    @app.get("/test-login/{role}")
    def test_login(role: str, response: Response) -> dict[str, str]:
        rec = store.create(user_id="alice", roles=frozenset({Role(role)}), ttl_seconds=3600)
        set_session_cookies(response, rec, secure=True, max_age_seconds=3600)
        return {"csrf": rec.csrf_token}

    return app, store


def test_rbac_csrf_origin_host_and_logout_enforcement() -> None:
    app, _ = _build_test_oidc_app()
    client = TestClient(app, base_url="https://app.example.org")

    # Bad Host header blocked (DNS rebinding guard)
    bad_host = client.get("/reader", headers={"Host": "evil.example"})
    assert bad_host.status_code == 400
    assert json.loads(bad_host.text)["code"] == "invalid_host"

    # Unauthenticated blocked
    assert client.get("/reader").status_code == 401

    # Login as reader
    login = client.get("/test-login/reader")
    assert login.status_code == 200
    csrf = login.json()["csrf"]
    assert f"__Host-{CSRF_COOKIE_BASE}" in client.cookies

    # Reader can read
    assert client.get("/reader").status_code == 200

    # Missing CSRF blocked
    assert client.post("/upload", headers={"Origin": "https://app.example.org"}).status_code == 403

    # Bad Origin blocked
    assert (
        client.post(
            "/upload",
            headers={"Origin": "https://evil.example", CSRF_HEADER_NAME: csrf},
        ).status_code
        == 403
    )

    # Reader denied uploader route even with valid CSRF + Origin
    assert (
        client.post(
            "/upload",
            headers={"Origin": "https://app.example.org", CSRF_HEADER_NAME: csrf},
        ).status_code
        == 403
    )

    # Upgrade to uploader -> can upload, cannot admin
    csrf_up = client.get("/test-login/uploader").json()["csrf"]
    assert (
        client.post(
            "/upload",
            headers={"Origin": "https://app.example.org", CSRF_HEADER_NAME: csrf_up},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/admin",
            headers={"Origin": "https://app.example.org", CSRF_HEADER_NAME: csrf_up},
        ).status_code
        == 403
    )

    # Logout wipes session -> subsequent requests 401
    logout = client.post(
        "/logout",
        headers={"Origin": "https://app.example.org", CSRF_HEADER_NAME: csrf_up},
    )
    assert logout.status_code == 200
    assert client.get("/reader").status_code == 401


def test_set_session_cookies_emits_strict_security_attributes() -> None:
    app, _ = _build_test_oidc_app()
    client = TestClient(app, base_url="https://app.example.org")
    resp = client.get("/test-login/reader")
    set_cookies = resp.headers.get_list("set-cookie")
    session_hdr = next(h for h in set_cookies if h.startswith("__Host-clinicalgpt_session="))
    csrf_hdr = next(h for h in set_cookies if h.startswith("__Host-clinicalgpt_csrf="))
    assert "HttpOnly" in session_hdr
    assert "Secure" in session_hdr
    assert "SameSite=strict" in session_hdr
    assert "Path=/" in session_hdr
    assert "Secure" in csrf_hdr
    assert "SameSite=strict" in csrf_hdr
    assert "HttpOnly" not in csrf_hdr


async def test_oidc_rejects_cross_host_discovery_endpoint() -> None:
    key, jwks_doc = _make_rsa_key_and_jwks()

    def bad_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": "https://evil.example/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "jwks_uri": f"{ISSUER}/jwks",
                },
            )
        return httpx.Response(200, json=jwks_doc)

    cfg = OIDCConfig(issuer_url=ISSUER, client_id=CLIENT_ID, redirect_uri=REDIRECT_URI)
    async with OIDCClient(
        cfg, transport=httpx.MockTransport(bad_handler), pin_resolved_ip=False
    ) as client:
        client._egress._resolver = lambda host, port: ["93.184.216.34"]
        with pytest.raises(OIDCError, match="host does not match"):
            await client.discover()
    _ = key
