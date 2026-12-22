# SPDX-License-Identifier: Apache-2.0
"""Security tests for SSRF-safe outbound egress client."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from clinicalgpt.security.egress import EgressError, SafeEgressClient, validate_egress_url

ALLOWED = ("eutils.ncbi.nlm.nih.gov", "www.ebi.ac.uk")


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/?x=https://eutils.ncbi.nlm.nih.gov",
        "https://eutils.ncbi.nlm.nih.gov.evil.example/entrez",
        "https://user:pass@eutils.ncbi.nlm.nih.gov/entrez",
        "http://eutils.ncbi.nlm.nih.gov/entrez",
        "https://eutils.ncbi.nlm.nih.gov:8443/entrez",
        "https://127.0.0.1/entrez",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]/entrez",
        "https://[::ffff:127.0.0.1]/entrez",
        "ftp://eutils.ncbi.nlm.nih.gov/pub",
        "https://eutils.ncbi.nlm.nih.gov/\r\nX-Injected: 1",
    ],
)
def test_validate_egress_url_blocks_bypasses(url: str) -> None:
    with pytest.raises(EgressError):
        validate_egress_url(url, allowed_hosts=ALLOWED)


def test_validate_egress_url_accepts_allowlisted_https() -> None:
    host, port, scheme = validate_egress_url(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        allowed_hosts=ALLOWED,
    )
    assert (host, port, scheme) == ("eutils.ncbi.nlm.nih.gov", 443, "https")


@pytest.mark.parametrize(
    "bad_ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.5.4",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",  # noqa: S104
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
async def test_blocks_private_and_mapped_ipv6_dns_results(bad_ip: str) -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"ok"))
    async with SafeEgressClient(
        allowed_hosts=ALLOWED,
        transport=transport,
        resolver=lambda host, port: [bad_ip],
    ) as client:
        with pytest.raises(EgressError, match="prohibited range"):
            await client.get_bytes("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")


async def test_blocks_redirects_by_default() -> None:
    transport = httpx.MockTransport(
        lambda req: httpx.Response(302, headers={"Location": "https://evil.example/steal"})
    )
    async with SafeEgressClient(
        allowed_hosts=ALLOWED,
        transport=transport,
        resolver=lambda host, port: ["130.14.29.110"],
    ) as client:
        with pytest.raises(EgressError, match="redirect blocked"):
            await client.get_bytes("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")


async def test_enforces_response_size_cap() -> None:
    big_body = b"x" * 2048
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=big_body))
    async with SafeEgressClient(
        allowed_hosts=ALLOWED,
        max_response_bytes=512,
        transport=transport,
        resolver=lambda host, port: ["130.14.29.110"],
    ) as client:
        with pytest.raises(EgressError, match="Content-Length cap"):
            await client.get_bytes("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")

    # Also test streaming cap when Content-Length header is absent
    class _NoLenStream(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[no-untyped-def]
            yield b"x" * 300
            yield b"x" * 300

    stream_transport = httpx.MockTransport(lambda req: httpx.Response(200, stream=_NoLenStream()))
    async with SafeEgressClient(
        allowed_hosts=ALLOWED,
        max_response_bytes=512,
        transport=stream_transport,
        resolver=lambda host, port: ["130.14.29.110"],
    ) as client:
        with pytest.raises(EgressError, match="byte cap"):
            await client.get_bytes("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")


async def test_allows_valid_public_response_and_opens_circuit_breaker() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, content=b"<ok/>")
        return httpx.Response(500, content=b"err")

    async with SafeEgressClient(
        allowed_hosts=ALLOWED,
        circuit_breaker_failures=2,
        circuit_breaker_cooldown_s=60.0,
        transport=httpx.MockTransport(handler),
        resolver=lambda host, port: ["130.14.29.110"],
    ) as client:
        data = await client.get_bytes("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")
        assert data == b"<ok/>"

        for _ in range(2):
            with pytest.raises(EgressError):
                await client.get_bytes("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")
        # Next call trips fast due to open circuit breaker
        calls_before = calls
        with pytest.raises(EgressError, match="Circuit breaker"):
            await client.get_bytes("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")
        assert calls == calls_before


@pytest.mark.parametrize("url", ["https:///path", "https://example.org:invalid", "https://[bad"])
def test_malformed_destination_uses_the_standard_egress_error(url: str) -> None:
    with pytest.raises(EgressError):
        validate_egress_url(url)


def test_explicit_domain_suffix_requires_a_full_label() -> None:
    hosts = ("", ".example.org")
    for name in ["example.org", "api.example.org"]:
        assert validate_egress_url(f"https://{name}", allowed_hosts=hosts) == (name, 443, "https")
    with pytest.raises(EgressError, match="allowlist"):
        validate_egress_url("https://otherexample.org", allowed_hosts=hosts)


async def test_pinned_redirect_and_rate_limit_do_not_repeat_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    ip = "2606:4700:4700::1111"
    address = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, 443, 0, 0))

    def resolve(host: str, port: int, **kwargs: object) -> list[Any]:
        assert (host, port) == ("www.ebi.ac.uk", 443)
        return [address, address, (0, 0, 0, "", ())]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.host == ip
        assert request.headers["Host"] == "www.ebi.ac.uk"
        assert request.extensions["sni_hostname"] == "www.ebi.ac.uk"
        assert request.headers["Accept"] == "application/json"
        if len(seen) == 1:
            return httpx.Response(302, headers={"Location": "/result"})
        return httpx.Response(200, headers={"Content-Length": "unknown"}, content=b"ok")

    async with SafeEgressClient(transport=httpx.MockTransport(handler), per_host_rpm=2) as client:
        result = await client.get_bytes(
            "https://www.ebi.ac.uk/query",
            params={"q": "test"},
            headers={"Accept": "application/json"},
            max_redirects=1,
        )
        assert result == b"ok"
        assert seen[0].url.params["q"] == "test" and not seen[1].url.query
        with pytest.raises(EgressError, match="Rate limit"):
            await client.get_bytes("https://www.ebi.ac.uk/")
        assert len(seen) == 2


@pytest.mark.parametrize("ip", [None, "", "invalid-address"])
async def test_dns_failure_never_contacts_the_provider(ip: str | None) -> None:
    def resolver(host: str, port: int) -> list[str]:
        if ip is None:
            raise OSError("offline")
        return [ip] if ip else []

    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("no request should reach the provider")

    async with SafeEgressClient(
        transport=httpx.MockTransport(handler), resolver=resolver
    ) as client:
        with pytest.raises(EgressError, match=r"resolution|prohibited"):
            await client.get_bytes("https://www.ebi.ac.uk/")


async def test_missing_redirect_location_timeout_and_redirect_budget() -> None:
    url = "https://www.ebi.ac.uk/"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout("sensitive")
        return httpx.Response(302)

    async with SafeEgressClient(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"]
    ) as client:
        with pytest.raises(EgressError, match="Location"):
            await client.get_bytes(url, max_redirects=1)
        with pytest.raises(EgressError, match="request failed") as caught:
            await client.get_bytes(url + "timeout")
        assert "sensitive" not in str(caught.value)
        with pytest.raises(EgressError, match="redirect"):
            await client.get_bytes(url, max_redirects=-1)
