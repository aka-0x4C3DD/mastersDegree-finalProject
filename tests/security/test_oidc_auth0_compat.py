# SPDX-License-Identifier: Apache-2.0
"""Security tests for Auth0-style trailing-slash OIDC issuer compatibility and checks."""

from __future__ import annotations

import time
from urllib.parse import parse_qs

import httpx
import pytest
from joserfc import jwk, jwt

from clinicalgpt.config.settings import OIDCConfig
from clinicalgpt.schemas.auth import Role
from clinicalgpt.security.oidc import OIDCClient, OIDCError
from clinicalgpt.security.stores import InMemorySessionStore

AUTH0_BASE = "https://demo.us.auth0.com"
CLIENT_ID = "auth0-showcase-client"
REDIRECT_URI = "https://space.hf.space/api/v1/auth/callback"


def _make_rsa_key_and_jwks(kid: str = "auth0-key-1") -> tuple[jwk.RSAKey, dict[str, object]]:
    key = jwk.RSAKey.generate_key(2048, parameters={"kid": kid, "use": "sig", "alg": "RS256"})
    return key, {"keys": [key.as_dict(private=False)]}


def _sign_auth0_token(
    key: jwk.RSAKey,
    *,
    iss: str,
    nonce: str | None,
    aud: str = CLIENT_ID,
    kid: str = "auth0-key-1",
) -> str:
    now = int(time.time())
    claims: dict[str, object] = {
        "iss": iss,
        "sub": "auth0|user-42",
        "aud": aud,
        "iat": now,
        "exp": now + 600,
        "name": "Showcase Tester",
    }
    if nonce is not None:
        claims["nonce"] = nonce
    return jwt.encode({"alg": "RS256", "kid": kid}, claims, key)


def _auth0_transport(
    key: jwk.RSAKey,
    jwks_doc: dict[str, object],
    *,
    discovered_issuer: str,
    token_issuer: str,
    captured: dict[str, str],
    include_nonce: bool = True,
    endpoint_host_override: str | None = None,
) -> httpx.MockTransport:
    ep_base = endpoint_host_override or AUTH0_BASE

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": discovered_issuer,
                    "authorization_endpoint": f"{ep_base}/authorize",
                    "token_endpoint": f"{ep_base}/oauth/token",
                    "jwks_uri": f"{ep_base}/.well-known/jwks.json",
                },
            )
        if req.url.path == "/.well-known/jwks.json":
            return httpx.Response(200, json=jwks_doc)
        if req.url.path == "/oauth/token":
            _ = parse_qs(req.content.decode("utf-8"))
            id_token = _sign_auth0_token(
                key,
                iss=token_issuer,
                nonce=captured.get("nonce") if include_nonce else None,
            )
            return httpx.Response(200, json={"id_token": id_token, "token_type": "Bearer"})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    ("configured_issuer", "discovered_issuer"),
    [
        (f"{AUTH0_BASE}/", f"{AUTH0_BASE}/"),
        (AUTH0_BASE, f"{AUTH0_BASE}/"),
        (f"{AUTH0_BASE}/", AUTH0_BASE),
        (AUTH0_BASE, AUTH0_BASE),
    ],
)
async def test_oidc_accepts_auth0_trailing_slash_and_non_trailing_slash_issuers(
    configured_issuer: str,
    discovered_issuer: str,
) -> None:
    key, jwks_doc = _make_rsa_key_and_jwks()
    captured: dict[str, str] = {}
    transport = _auth0_transport(
        key,
        jwks_doc,
        discovered_issuer=discovered_issuer,
        token_issuer=discovered_issuer,
        captured=captured,
    )
    cfg = OIDCConfig(issuer_url=configured_issuer, client_id=CLIENT_ID, redirect_uri=REDIRECT_URI)
    async with OIDCClient(cfg, transport=transport, pin_resolved_ip=False) as client:
        client._egress._resolver = lambda host, port: ["93.184.216.34"]

        discovery = await client.discover()
        assert discovery.issuer == discovered_issuer

        _, pending = await client.begin_authorization()
        captured["nonce"] = pending.nonce
        session = await client.complete_callback(
            code="auth0-code",
            state=pending.state,
            session_store=InMemorySessionStore(),
        )
        assert session.user_id == "auth0|user-42"
        assert session.roles == frozenset({Role.READER})

        # Direct verify_id_token also matches exact discovered issuer claim
        direct_token = _sign_auth0_token(key, iss=discovered_issuer, nonce="direct-nonce")
        claims = await client.verify_id_token(direct_token, expected_nonce="direct-nonce")
        assert claims["iss"] == discovered_issuer


async def test_oidc_rejects_mismatched_discovery_issuer_and_token_iss_drift() -> None:
    key, jwks_doc = _make_rsa_key_and_jwks()

    # 1. Discovery reports a different tenant issuer -> rejected
    bad_discovery_transport = _auth0_transport(
        key,
        jwks_doc,
        discovered_issuer="https://other.us.auth0.com/",
        token_issuer="https://other.us.auth0.com/",
        captured={},
    )
    cfg = OIDCConfig(issuer_url=f"{AUTH0_BASE}/", client_id=CLIENT_ID, redirect_uri=REDIRECT_URI)
    async with OIDCClient(cfg, transport=bad_discovery_transport, pin_resolved_ip=False) as client:
        client._egress._resolver = lambda host, port: ["93.184.216.34"]
        with pytest.raises(OIDCError, match="issuer mismatch"):
            await client.discover()

    # 2. Discovery has trailing slash but token iss omits trailing slash -> claims validation fails
    drift_transport = _auth0_transport(
        key,
        jwks_doc,
        discovered_issuer=f"{AUTH0_BASE}/",
        token_issuer=AUTH0_BASE,
        captured={},
    )
    async with OIDCClient(cfg, transport=drift_transport, pin_resolved_ip=False) as client:
        client._egress._resolver = lambda host, port: ["93.184.216.34"]
        drifted_token = _sign_auth0_token(key, iss=AUTH0_BASE, nonce="n1")
        with pytest.raises(OIDCError, match="claims validation failed"):
            await client.verify_id_token(drifted_token, expected_nonce="n1")


async def test_oidc_rejects_missing_nonce_bad_signature_and_disallowed_hosts() -> None:
    key, jwks_doc = _make_rsa_key_and_jwks()
    wrong_key, _ = _make_rsa_key_and_jwks(kid="auth0-key-1")
    captured: dict[str, str] = {}
    transport = _auth0_transport(
        key,
        jwks_doc,
        discovered_issuer=f"{AUTH0_BASE}/",
        token_issuer=f"{AUTH0_BASE}/",
        captured=captured,
        include_nonce=False,
    )
    cfg = OIDCConfig(issuer_url=f"{AUTH0_BASE}/", client_id=CLIENT_ID, redirect_uri=REDIRECT_URI)
    async with OIDCClient(cfg, transport=transport, pin_resolved_ip=False) as client:
        client._egress._resolver = lambda host, port: ["93.184.216.34"]

        # Missing nonce in ID token
        _, pending = await client.begin_authorization()
        with pytest.raises(OIDCError, match="nonce mismatch"):
            await client.complete_callback(
                code="auth0-code",
                state=pending.state,
                session_store=InMemorySessionStore(),
            )

        # Bad signature (signed with wrong RSA key)
        forged_token = _sign_auth0_token(wrong_key, iss=f"{AUTH0_BASE}/", nonce="n1")
        with pytest.raises(OIDCError, match="signature verification failed"):
            await client.verify_id_token(forged_token, expected_nonce="n1")

    # Cross-host discovery endpoints rejected
    cross_host_transport = _auth0_transport(
        key,
        jwks_doc,
        discovered_issuer=f"{AUTH0_BASE}/",
        token_issuer=f"{AUTH0_BASE}/",
        captured={},
        endpoint_host_override="https://evil.example.org",
    )
    async with OIDCClient(cfg, transport=cross_host_transport, pin_resolved_ip=False) as client:
        client._egress._resolver = lambda host, port: ["93.184.216.34"]
        with pytest.raises(OIDCError, match="host does not match"):
            await client.discover()

    # Disallowed / non-HTTPS issuer or embedded credentials rejected on init
    for bad_issuer in (
        "http://demo.us.auth0.com/",
        "https://user:secret@demo.us.auth0.com/",
    ):
        with pytest.raises(OIDCError):
            OIDCClient(OIDCConfig(issuer_url=bad_issuer, client_id=CLIENT_ID))
