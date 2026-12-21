# SPDX-License-Identifier: Apache-2.0
"""Security tests for SSRF-safe outbound egress client."""

from __future__ import annotations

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
