# SPDX-License-Identifier: Apache-2.0
"""OIDC/OAuth2 Authorization Code + PKCE (S256) + state + nonce + JWKS verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import httpx
from joserfc import jwk, jwt
from joserfc.errors import JoseError

from clinicalgpt.config.settings import OIDCConfig, is_loopback_host
from clinicalgpt.schemas.auth import Role
from clinicalgpt.security.egress import EgressError, SafeEgressClient
from clinicalgpt.security.stores import SessionRecord, SessionStore

_ALLOWED_JWT_ALGS: tuple[str, ...] = ("RS256", "RS384", "RS512", "ES256", "ES384")


class OIDCError(RuntimeError):
    """Raised when OIDC discovery, PKCE exchange, or ID token verification fails."""


@dataclass(frozen=True)
class OIDCDiscovery:
    """Validated subset of OpenID Provider metadata."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


@dataclass(frozen=True)
class PendingAuthState:
    """Short-lived server-side state binding PKCE verifier, state, and nonce."""

    state: str
    nonce: str
    code_verifier: str
    created_at: float
    expires_at: float


def generate_pkce_pair() -> tuple[str, str]:
    """Generate (code_verifier, S256 code_challenge) per RFC 7636."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _extract_issuer_parts(issuer_url: str) -> tuple[str, str]:
    """Extract normalized (scheme, host) from an issuer URL or raise OIDCError."""
    parts = urlsplit(issuer_url.strip())
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise OIDCError("Invalid OIDC issuer URL")
    return parts.scheme.lower(), parts.hostname.lower().rstrip(".")


def _is_loopback_dev_issuer(
    scheme: str,
    host: str,
    *,
    allow_insecure_loopback_http: bool,
) -> bool:
    """Return True when loopback http:// is explicitly permitted for local OIDC testing."""
    return allow_insecure_loopback_http and scheme == "http" and is_loopback_host(host)


def _validate_issuer_host(issuer_url: str, *, allow_insecure_loopback_http: bool) -> str:
    """Validate the OIDC issuer scheme and host and return the normalized hostname."""
    scheme, host = _extract_issuer_parts(issuer_url)
    if scheme == "https" or _is_loopback_dev_issuer(
        scheme, host, allow_insecure_loopback_http=allow_insecure_loopback_http
    ):
        return host
    raise OIDCError("OIDC issuer URL must use https:// (or loopback http:// in explicit dev mode)")


def _iter_role_tokens(raw_roles: object) -> list[str]:
    """Extract raw string role tokens from a list or delimited string claim value."""
    if isinstance(raw_roles, list):
        return [item for item in raw_roles if isinstance(item, str)]
    if isinstance(raw_roles, str):
        return raw_roles.replace(",", " ").split()
    return []


def _map_roles(claims: dict[str, object], config: OIDCConfig) -> frozenset[Role]:
    """Map configured ID token role claims onto valid application Role values."""
    valid_map = {r.value: r for r in Role}
    roles = {
        valid_map[token.lower()]
        for token in _iter_role_tokens(claims.get(config.roles_claim))
        if token.lower() in valid_map
    }
    if not roles:
        roles.add(Role(config.default_role))
    return frozenset(roles)


class OIDCClient:
    """Standards-compliant OIDC relying party supporting PKCE S256 and JWKS caching."""

    def __init__(
        self,
        config: OIDCConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        jwks_cache_ttl_s: float = 3600.0,
        pending_ttl_s: float = 300.0,
        max_pending: int = 4096,
        pin_resolved_ip: bool = True,
    ) -> None:
        """Initialize the OIDC client with egress pinning, token client, and caches."""
        self._config = config
        self._issuer_host = _validate_issuer_host(
            config.issuer_url,
            allow_insecure_loopback_http=config.allow_insecure_loopback_http,
        )
        self._egress = SafeEgressClient(
            allowed_hosts=(self._issuer_host,),
            allow_insecure_loopback_http=config.allow_insecure_loopback_http,
            transport=transport,
            pin_resolved_ip=pin_resolved_ip,
        )
        self._token_client = httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0),
            transport=transport,
            trust_env=False,
        )
        self._jwks_cache_ttl_s = jwks_cache_ttl_s
        self._pending_ttl_s = pending_ttl_s
        self._max_pending = max(1, max_pending)
        self._discovery: OIDCDiscovery | None = None
        self._discovery_expires_at: float = 0.0
        self._key_set: jwk.KeySet | None = None
        self._jwks_expires_at: float = 0.0
        self._pending: dict[str, PendingAuthState] = {}
        self._lock = threading.Lock()

    async def aclose(self) -> None:
        """Close the token HTTP client and SSRF-safe egress client."""
        await self._token_client.aclose()
        await self._egress.aclose()

    async def __aenter__(self) -> OIDCClient:
        """Enter the async context manager and return this client."""
        return self

    async def __aexit__(self, *_: object) -> None:
        """Exit the async context manager and close underlying clients."""
        await self.aclose()

    def _validate_endpoint_host(self, endpoint: str) -> str:
        """Ensure a discovered OIDC endpoint matches the configured issuer host."""
        host = _validate_issuer_host(
            endpoint,
            allow_insecure_loopback_http=self._config.allow_insecure_loopback_http,
        )
        if host != self._issuer_host:
            raise OIDCError("OIDC discovery endpoint host does not match configured issuer host")
        return endpoint

    async def discover(self, *, force_refresh: bool = False) -> OIDCDiscovery:
        """Fetch, validate, and cache OpenID Provider discovery metadata."""
        now = time.monotonic()
        if self._discovery is not None and now < self._discovery_expires_at and not force_refresh:
            return self._discovery

        issuer = self._config.issuer_url.rstrip("/")
        url = f"{issuer}/.well-known/openid-configuration"
        try:
            raw = await self._egress.get_bytes(url)
            doc = json.loads(raw.decode("utf-8"))
        except EgressError as exc:
            raise OIDCError("OIDC discovery unavailable") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OIDCError("OIDC discovery document is invalid JSON") from exc
        if not isinstance(doc, dict):
            raise OIDCError("OIDC discovery document must be an object")

        raw_reported_issuer = str(doc.get("issuer", ""))
        if raw_reported_issuer.rstrip("/") != issuer:
            raise OIDCError("OIDC discovery issuer mismatch")

        auth_ep = self._validate_endpoint_host(str(doc.get("authorization_endpoint", "")))
        token_ep = self._validate_endpoint_host(str(doc.get("token_endpoint", "")))
        jwks_uri = self._validate_endpoint_host(str(doc.get("jwks_uri", "")))

        discovery = OIDCDiscovery(
            issuer=raw_reported_issuer,
            authorization_endpoint=auth_ep,
            token_endpoint=token_ep,
            jwks_uri=jwks_uri,
        )
        self._discovery = discovery
        self._discovery_expires_at = now + self._jwks_cache_ttl_s
        return discovery

    async def fetch_jwks(self, *, force_refresh: bool = False) -> jwk.KeySet:
        """Fetch, parse, and cache the issuer's JSON Web Key Set."""
        now = time.monotonic()
        if self._key_set is not None and now < self._jwks_expires_at and not force_refresh:
            return self._key_set

        discovery = await self.discover()
        try:
            raw = await self._egress.get_bytes(discovery.jwks_uri)
            jwks_doc = json.loads(raw.decode("utf-8"))
            key_set = jwk.KeySet.import_key_set(jwks_doc)
        except Exception as exc:
            raise OIDCError("Failed to parse OIDC JWKS document") from exc

        self._key_set = key_set
        self._jwks_expires_at = now + self._jwks_cache_ttl_s
        return key_set

    async def begin_authorization(self) -> tuple[str, PendingAuthState]:
        """Build authorization URL with PKCE S256, state, and nonce."""
        discovery = await self.discover()
        verifier, challenge = generate_pkce_pair()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        now = time.time()
        pending = PendingAuthState(
            state=state,
            nonce=nonce,
            code_verifier=verifier,
            created_at=now,
            expires_at=now + self._pending_ttl_s,
        )
        with self._lock:
            self._prune_pending_locked(now)
            if len(self._pending) >= self._max_pending:
                self._pending.pop(next(iter(self._pending)))
            self._pending[state] = pending

        params = {
            "response_type": "code",
            "client_id": self._config.client_id,
            "redirect_uri": self._config.redirect_uri,
            "scope": " ".join(self._config.scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return f"{discovery.authorization_endpoint}?{urlencode(params)}", pending

    def _prune_pending_locked(self, now: float) -> None:
        """Remove expired pending authorization states while holding self._lock."""
        expired = [k for k, v in self._pending.items() if now >= v.expires_at]
        for key in expired:
            self._pending.pop(key, None)

    def consume_pending_state(self, state: str) -> PendingAuthState:
        """Consume and validate a one-time OAuth2 state token."""
        now = time.time()
        with self._lock:
            self._prune_pending_locked(now)
            matched_key: str | None = None
            for candidate in list(self._pending):
                if state.isascii() and hmac.compare_digest(candidate, state):
                    matched_key = candidate
                    break
            if matched_key is None:
                raise OIDCError("Invalid or expired OAuth2 state")
            return self._pending.pop(matched_key)

    def _build_token_form_data(self, *, code: str, code_verifier: str) -> dict[str, str]:
        """Build OAuth2 authorization_code form payload including optional client_secret."""
        form_data: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._config.redirect_uri,
            "client_id": self._config.client_id,
            "code_verifier": code_verifier,
        }
        if self._config.client_secret is not None:
            secret = self._config.client_secret.get_secret_value()
            if secret:
                form_data["client_secret"] = secret
        return form_data

    async def _post_token_request(
        self,
        token_endpoint: str,
        form_data: dict[str, str],
    ) -> httpx.Response:
        """Validate token endpoint egress pinning and execute the HTTP POST exchange."""
        self._validate_endpoint_host(token_endpoint)
        try:
            _, target_url, pin_headers, extensions = await self._egress.prepare_target(
                token_endpoint
            )
        except EgressError as exc:
            raise OIDCError("Token endpoint blocked by egress policy") from exc
        try:
            resp = await self._token_client.post(
                target_url,
                data=form_data,
                headers={**pin_headers, "Accept": "application/json"},
                extensions=extensions,
            )
        except httpx.HTTPError as exc:
            raise OIDCError(f"Token endpoint request failed: {type(exc).__name__}") from exc
        if not resp.is_success:
            raise OIDCError(f"Token endpoint returned HTTP {resp.status_code}")
        return resp

    async def exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
    ) -> dict[str, object]:
        """Exchange authorization code + PKCE verifier at token endpoint."""
        discovery = await self.discover()
        form_data = self._build_token_form_data(code=code, code_verifier=code_verifier)
        resp = await self._post_token_request(discovery.token_endpoint, form_data)
        try:
            payload = resp.json()
        except ValueError as exc:
            raise OIDCError("Token endpoint returned invalid JSON") from exc
        if not isinstance(payload, dict) or "id_token" not in payload:
            raise OIDCError("Token response missing id_token")
        return payload

    async def verify_id_token(
        self,
        id_token: str,
        *,
        expected_nonce: str,
        now: int | None = None,
    ) -> dict[str, object]:
        """Verify JWT signature (JWKS), iss, aud, exp, iat, and nonce."""
        discovery = await self.discover()
        key_set = await self.fetch_jwks()

        try:
            token = jwt.decode(id_token, key_set, algorithms=list(_ALLOWED_JWT_ALGS))
        except JoseError as exc:
            raise OIDCError("ID token signature verification failed") from exc

        claims = dict(token.claims)
        actual_nonce = claims.get("nonce")
        if not isinstance(actual_nonce, str) or not hmac.compare_digest(
            actual_nonce.encode(), expected_nonce.encode()
        ):
            raise OIDCError("ID token nonce mismatch")
        claims_registry = jwt.JWTClaimsRegistry(
            now=now,
            leeway=30,
            iss={"essential": True, "value": discovery.issuer},
            aud={"essential": True, "value": self._config.client_id},
            sub={"essential": True},
            exp={"essential": True},
            iat={"essential": True},
            nonce={"essential": True, "value": expected_nonce},
        )
        try:
            claims_registry.validate(claims)
        except JoseError as exc:
            raise OIDCError(f"ID token claims validation failed: {type(exc).__name__}") from exc

        return claims

    async def complete_callback(
        self,
        *,
        code: str,
        state: str,
        session_store: SessionStore,
        now: int | None = None,
    ) -> SessionRecord:
        """Complete OIDC callback: validate state, exchange code, verify JWT, create session."""
        pending = self.consume_pending_state(state)
        token_payload = await self.exchange_code(code=code, code_verifier=pending.code_verifier)
        id_token = str(token_payload["id_token"])
        claims = await self.verify_id_token(id_token, expected_nonce=pending.nonce, now=now)

        user_id = str(claims["sub"])
        roles = _map_roles(claims, self._config)
        display_name = str(claims["name"]) if isinstance(claims.get("name"), str) else None
        email = str(claims["email"]) if isinstance(claims.get("email"), str) else None

        return session_store.create(
            user_id=user_id,
            roles=roles,
            ttl_seconds=self._config.session_ttl_seconds,
            display_name=display_name,
            email=email,
            persistence_opt_in=False,
        )

    def logout(self, session_store: SessionStore, session_id: str) -> None:
        """Revoke server-side session immediately."""
        session_store.delete(session_id)
