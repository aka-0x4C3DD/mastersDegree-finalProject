# SPDX-License-Identifier: Apache-2.0
"""SSRF-safe outbound HTTPS client with strict allowlist, IP pinning, and caps."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TypedDict, Unpack
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit

import httpx

from clinicalgpt.config.defaults import DEFAULT_ALLOWED_EGRESS_HOSTS
from clinicalgpt.security.logging import get_logger
from clinicalgpt.security.rate_limit import BoundedRateLimiter

logger = get_logger("security.egress")

_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")  # NOSONAR
_IPV4_ZERO_NETWORK = ipaddress.ip_network("0.0.0.0/8")
_IPV4_BENCHMARK = ipaddress.ip_network("198.18.0.0/15")  # NOSONAR
_IPV6_ULA = ipaddress.ip_network("fc00::/7")
_IPV6_LINK_LOCAL = ipaddress.ip_network("fe80::/10")
_IPV6_DOCS = ipaddress.ip_network("2001:db8::/32")

ResolverFn = Callable[[str, int], list[str]]


class EgressError(RuntimeError):
    """Raised when an outbound request violates SSRF, timeout, size, or circuit policy."""


def _is_non_global_address(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if addr is non-global or falls in private/loopback/reserved classes."""
    return any(
        (
            addr.is_private,
            addr.is_loopback,
            addr.is_link_local,
            addr.is_multicast,
            addr.is_reserved,
            addr.is_unspecified,
            not addr.is_global,
        )
    )


def _is_forbidden_ip(ip_str: str) -> bool:
    """Return True for loopback, private, link-local, CGNAT, multicast, reserved, or mapped IPv4."""
    try:
        addr = ipaddress.ip_address(ip_str.strip("[]"))
    except ValueError:
        return True

    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return _is_forbidden_ip(str(addr.ipv4_mapped))
        return any(
            addr in net for net in (_IPV6_ULA, _IPV6_LINK_LOCAL, _IPV6_DOCS)
        ) or _is_non_global_address(addr)
    return any(
        addr in net for net in (_CGNAT_NETWORK, _IPV4_ZERO_NETWORK, _IPV4_BENCHMARK)
    ) or _is_non_global_address(addr)


def _is_ip_literal(hostname: str) -> bool:
    """Return True if hostname parses directly as an IPv4 or IPv6 literal."""
    try:
        ipaddress.ip_address(hostname.strip("[]"))
        return True
    except ValueError:
        return False


def _host_matches_entry(host: str, raw_entry: str) -> bool:
    """Return True when host matches one allowlist entry (exact or .suffix)."""
    entry = raw_entry.strip().lower().rstrip(".")
    if not entry:
        return False
    if entry.startswith("."):
        suffix = entry[1:]
        return host == suffix or host.endswith(f".{suffix}")
    return host == entry


def _matches_allowlist(hostname: str, allowed_hosts: Sequence[str]) -> bool:
    """Return True if hostname matches an exact or dot-prefixed allowlist entry."""
    host = hostname.lower().rstrip(".")
    return any(_host_matches_entry(host, entry) for entry in allowed_hosts)


def _split_egress_url(url: str) -> tuple[SplitResult, int | None]:
    """Reject control characters and split an outbound URL into parts and port."""
    if not url or any(ch in url for ch in ("\r", "\n", "\x00")):
        raise EgressError("Invalid outbound URL")
    try:
        parts = urlsplit(url)
        return parts, parts.port
    except ValueError as exc:
        raise EgressError("Invalid outbound URL") from exc


def _validate_url_authority(parts: SplitResult) -> tuple[str, str]:
    """Reject embedded userinfo or missing hostnames and return normalized scheme and host."""
    if parts.username is not None or parts.password is not None:
        raise EgressError("Outbound URLs with embedded userinfo are prohibited")
    if not parts.hostname:
        raise EgressError("Outbound URL missing hostname")
    return parts.scheme.lower(), parts.hostname.lower().rstrip(".")


def _is_permitted_loopback_http(
    scheme: str,
    hostname: str,
    *,
    allow_insecure_loopback_http: bool,
) -> bool:
    """Return True when explicit dev loopback http:// egress is permitted."""
    return (
        allow_insecure_loopback_http
        and scheme == "http"
        and hostname in {"127.0.0.1", "localhost", "::1"}
    )


def _validate_https_target(
    scheme: str,
    hostname: str,
    port: int | None,
    allowed_hosts: Sequence[str],
) -> None:
    """Enforce HTTPS scheme, TCP port 443, non-IP hostname, and allowlist membership."""
    if scheme != "https":
        raise EgressError(f"Only https:// egress is permitted, got scheme {scheme!r}")
    if port not in (None, 443):
        raise EgressError(f"Only TCP port 443 is permitted for egress, got {port!r}")
    if _is_ip_literal(hostname):
        raise EgressError("Direct IP-literal egress URLs are prohibited")
    if not _matches_allowlist(hostname, allowed_hosts):
        raise EgressError(f"Hostname {hostname!r} is not in the egress allowlist")


def validate_egress_url(
    url: str,
    *,
    allowed_hosts: Sequence[str] = DEFAULT_ALLOWED_EGRESS_HOSTS,
    allow_insecure_loopback_http: bool = False,
) -> tuple[str, int, str]:
    """Validate URL scheme, port, userinfo, IP literals, and hostname allowlist.

    Returns (normalized_hostname, port, scheme).
    """
    parts, port = _split_egress_url(url)
    scheme, hostname_lower = _validate_url_authority(parts)
    if _is_permitted_loopback_http(
        scheme, hostname_lower, allow_insecure_loopback_http=allow_insecure_loopback_http
    ):
        return hostname_lower, port or 80, scheme
    _validate_https_target(scheme, hostname_lower, port, allowed_hosts)
    return hostname_lower, 443, scheme


def _default_resolver(hostname: str, port: int) -> list[str]:
    """Resolve hostname via getaddrinfo into deduplicated IP address strings."""
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and isinstance(sockaddr[0], str) and sockaddr[0] not in ips:
            ips.append(sockaddr[0])
    return ips


def _resolve_redirect_url(
    response: httpx.Response,
    current_url: str,
    *,
    hop: int,
    max_redirects: int,
) -> str | None:
    """Return the next redirect URL when permitted, or None for non-redirect responses."""
    if response.status_code not in {301, 302, 303, 307, 308}:
        return None
    if hop >= max_redirects:
        raise EgressError("HTTP redirect blocked by egress policy")
    location = response.headers.get("location")
    if not location:
        raise EgressError("Redirect missing Location header")
    return urljoin(current_url, location)


def _check_content_length_header(response: httpx.Response, max_response_bytes: int) -> None:
    """Reject responses whose numeric Content-Length header exceeds max_response_bytes."""
    content_length = response.headers.get("content-length")
    if content_length is None:
        return
    try:
        declared = int(content_length)
    except ValueError:
        return
    if declared > max_response_bytes:
        raise EgressError("Outbound response exceeded Content-Length cap")


async def _read_bounded_body(response: httpx.Response, max_response_bytes: int) -> bytes:
    """Stream response chunks while enforcing max_response_bytes."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > max_response_bytes:
            raise EgressError("Outbound response body exceeded maximum byte cap")
        chunks.append(chunk)
    return b"".join(chunks)


@dataclass
class _CircuitState:
    """Tracks consecutive failure counts and cooldown expiry for one host."""

    failures: int = 0
    open_until: float = 0.0


@dataclass(frozen=True)
class _HopContext:
    """Immutable per-request parameters shared across outbound redirect hops."""

    method: str
    headers: dict[str, str] | None
    max_redirects: int


class SafeEgressOptions(TypedDict, total=False):
    """Typed keyword options for configuring SafeEgressClient."""

    allowed_hosts: Sequence[str]
    connect_timeout_s: float
    read_timeout_s: float
    max_response_bytes: int
    per_host_rpm: int
    circuit_breaker_failures: int
    circuit_breaker_cooldown_s: float
    user_agent: str
    transport: httpx.AsyncBaseTransport | None
    resolver: ResolverFn | None
    allow_insecure_loopback_http: bool
    pin_resolved_ip: bool


class SafeEgressClient:
    """SSRF-safe async HTTP client with DNS IP verification, caps, and circuit breaker."""

    def __init__(self, **options: Unpack[SafeEgressOptions]) -> None:
        """Initialize the SSRF-safe HTTP client with allowlist, caps, and breaker settings."""
        allowed_hosts = options.get("allowed_hosts", DEFAULT_ALLOWED_EGRESS_HOSTS)
        connect_timeout_s = options.get("connect_timeout_s", 5.0)
        read_timeout_s = options.get("read_timeout_s", 15.0)
        per_host_rpm = options.get("per_host_rpm", 120)
        self._allowed_hosts = tuple(allowed_hosts)
        self._max_response_bytes = options.get("max_response_bytes", 1_048_576)
        self._user_agent = options.get(
            "user_agent",
            "ClinicalGPT/2.0 (+https://github.com/aka-0x4C3DD/mastersDegree-finalProject)",
        )
        self._resolver = options.get("resolver") or _default_resolver
        self._allow_insecure_loopback_http = options.get("allow_insecure_loopback_http", False)
        self._pin_resolved_ip = options.get("pin_resolved_ip", True)
        self._rate_limiter = BoundedRateLimiter(max_requests=per_host_rpm, window_seconds=60.0)
        self._cb_failures = options.get("circuit_breaker_failures", 5)
        self._cb_cooldown_s = options.get("circuit_breaker_cooldown_s", 30.0)
        self._circuits: dict[str, _CircuitState] = {}
        self._timeout = httpx.Timeout(
            connect=connect_timeout_s,
            read=read_timeout_s,
            write=read_timeout_s,
            pool=connect_timeout_s,
        )
        self._client = httpx.AsyncClient(
            follow_redirects=False,
            timeout=self._timeout,
            transport=options.get("transport"),
            headers={"User-Agent": self._user_agent},
            trust_env=False,
        )

    async def aclose(self) -> None:
        """Close the underlying httpx.AsyncClient."""
        await self._client.aclose()

    async def __aenter__(self) -> SafeEgressClient:
        """Enter the async context manager and return this client."""
        return self

    async def __aexit__(self, *_: object) -> None:
        """Exit the async context manager and close the underlying client."""
        await self.aclose()

    def _check_circuit(self, host: str) -> None:
        """Raise EgressError if the circuit breaker is currently open for host."""
        state = self._circuits.get(host)
        if state and state.open_until > time.monotonic():
            raise EgressError(f"Circuit breaker open for host {host!r}")

    def _record_success(self, host: str) -> None:
        """Clear any accumulated circuit-breaker failure state for host."""
        self._circuits.pop(host, None)

    def _record_failure(self, host: str) -> None:
        """Increment failure count for host and open the circuit once threshold is hit."""
        state = self._circuits.setdefault(host, _CircuitState())
        state.failures += 1
        if state.failures >= self._cb_failures:
            state.open_until = time.monotonic() + self._cb_cooldown_s

    async def _resolve_host_ips(self, hostname: str, port: int) -> list[str]:
        """Resolve hostname via threadpool and ensure at least one address is returned."""
        try:
            ips = await asyncio.to_thread(self._resolver, hostname, port)
        except OSError as exc:
            raise EgressError(f"DNS resolution failed for {hostname!r}") from exc
        if not ips:
            raise EgressError(f"DNS resolution returned no addresses for {hostname!r}")
        return ips

    async def _resolve_and_verify(self, hostname: str, port: int, scheme: str) -> str:
        """Resolve hostname asynchronously and reject forbidden or empty IP results."""
        if _is_permitted_loopback_http(
            scheme, hostname, allow_insecure_loopback_http=self._allow_insecure_loopback_http
        ):
            return "127.0.0.1" if hostname == "localhost" else hostname

        ips = await self._resolve_host_ips(hostname, port)
        for ip in ips:
            if _is_forbidden_ip(ip):
                raise EgressError(f"Resolved address for {hostname!r} is in a prohibited range")
        return ips[0]

    def _build_pinned_url(self, url: str, resolved_ip: str, port: int) -> str:
        """Rewrite a validated URL to connect directly to its verified IP address."""
        parts = urlsplit(url)
        host_literal = f"[{resolved_ip}]" if ":" in resolved_ip else resolved_ip
        netloc = host_literal if port in (80, 443) else f"{host_literal}:{port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))

    async def prepare_target(
        self,
        url: str,
    ) -> tuple[str, str, dict[str, str], dict[str, object]]:
        """Validate URL, resolve and verify DNS IPs, and return target request metadata."""
        hostname, port, scheme = validate_egress_url(
            url,
            allowed_hosts=self._allowed_hosts,
            allow_insecure_loopback_http=self._allow_insecure_loopback_http,
        )
        self._check_circuit(hostname)
        allowed, retry_after = self._rate_limiter.allow(hostname)
        if not allowed:
            raise EgressError(
                f"Rate limit exceeded for host {hostname!r} (retry in {retry_after:.1f}s)"
            )
        resolved_ip = await self._resolve_and_verify(hostname, port, scheme)
        target_url = url
        req_headers = {"User-Agent": self._user_agent}
        extensions: dict[str, object] = {}
        if self._pin_resolved_ip:
            target_url = self._build_pinned_url(url, resolved_ip, port)
            req_headers["Host"] = hostname
            if scheme == "https":
                extensions["sni_hostname"] = hostname
        return hostname, target_url, req_headers, extensions

    def _record_http_outcome(self, hostname: str, status_code: int) -> None:
        """Update circuit-breaker state based on HTTP response status code."""
        if status_code >= 500:
            self._record_failure(hostname)
        else:
            self._record_success(hostname)

    async def _execute_hop(
        self,
        ctx: _HopContext,
        current_url: str,
        params: dict[str, str | int] | None,
        hop: int,
    ) -> str | tuple[int, dict[str, str], bytes]:
        """Execute one validated HTTP hop, returning a redirect URL or response tuple."""
        hostname, target_url, req_headers, extensions = await self.prepare_target(current_url)
        if ctx.headers:
            req_headers.update(ctx.headers)
        try:
            async with self._client.stream(
                ctx.method, target_url, params=params, headers=req_headers, extensions=extensions
            ) as response:
                redirect_url = _resolve_redirect_url(
                    response, current_url, hop=hop, max_redirects=ctx.max_redirects
                )
                if redirect_url is not None:
                    return redirect_url
                _check_content_length_header(response, self._max_response_bytes)
                body = await _read_bounded_body(response, self._max_response_bytes)
                self._record_http_outcome(hostname, response.status_code)
                resp_headers = {k.lower(): v for k, v in response.headers.items()}
                return response.status_code, resp_headers, body
        except EgressError:
            self._record_failure(hostname)
            raise
        except httpx.HTTPError as exc:
            self._record_failure(hostname)
            logger.warning(
                "egress_request_failed",
                extra={"host": hostname, "error_type": type(exc).__name__},
            )
            raise EgressError(f"Outbound HTTP request failed for {hostname!r}") from exc

    async def request_bytes(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str | int] | None = None,
        headers: dict[str, str] | None = None,
        max_redirects: int = 0,
    ) -> tuple[int, dict[str, str], bytes]:
        """Perform an SSRF-checked request with strict redirect and response-size enforcement."""
        current_url = url
        current_params = params
        ctx = _HopContext(method=method, headers=headers, max_redirects=max_redirects)

        for hop in range(max_redirects + 1):
            outcome = await self._execute_hop(ctx, current_url, current_params, hop)
            if not isinstance(outcome, str):
                return outcome
            current_url = outcome
            current_params = None

        raise EgressError("Maximum redirect hops exceeded")

    async def get_bytes(
        self,
        url: str,
        *,
        params: dict[str, str | int] | None = None,
        headers: dict[str, str] | None = None,
        max_redirects: int = 0,
    ) -> bytes:
        """Fetch response bytes via GET and raise EgressError on HTTP error status."""
        status, _, body = await self.request_bytes(
            "GET", url, params=params, headers=headers, max_redirects=max_redirects
        )
        if status >= 400:
            raise EgressError(f"Outbound API returned HTTP {status}")
        return body
