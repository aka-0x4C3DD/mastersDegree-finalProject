# SPDX-License-Identifier: Apache-2.0
"""Integration tests for /api/v1 endpoints, SSE streaming, and legacy route removal."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin

from fastapi.testclient import TestClient

from clinicalgpt.config.settings import Settings
from clinicalgpt.main import create_app
from clinicalgpt.providers.registry import ProviderRegistry


def test_legacy_api_query_returns_404(api_client: TestClient) -> None:
    assert api_client.post("/api/query", json={"query": "hi"}).status_code == 404
    assert api_client.get("/api/health").status_code == 404


def test_health_live_ready_and_capabilities(
    api_client: TestClient,
    loopback_settings: Settings,
    unready_providers: ProviderRegistry,
) -> None:
    live = api_client.get("/api/v1/health/live")
    assert live.status_code == 200
    assert live.json() == {"status": "ok"}

    ready = api_client.get("/api/v1/health/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"

    info = api_client.get("/api/v1/health/info")
    assert info.status_code == 200
    assert info.json()["search_web_default"] is False
    assert info.json()["persistence_enabled"] is False

    caps = api_client.get("/api/v1/health/capabilities")
    assert caps.status_code == 200
    assert "llm" in caps.json()["provider_status"]

    unready_app = create_app(loopback_settings, providers=unready_providers)
    with TestClient(unready_app, base_url="http://127.0.0.1:8000") as client:
        resp = client.get("/api/v1/health/ready")
        assert resp.status_code == 503
        assert resp.json()["status"] == "not_ready"


def test_chat_json_and_sse_streaming(api_client: TestClient) -> None:
    resp = api_client.post("/api/v1/chat", json={"query": "What is hypertension?"})
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    data = resp.json()
    assert data["persisted"] is False
    assert data["search_keywords"] == []
    assert data["safety"]["disclaimer"]

    stream_resp = api_client.post(
        "/api/v1/chat",
        json={"query": "Define anemia.", "stream": True},
    )
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.headers["content-type"]
    body = stream_resp.text
    for expected_event in (
        "event: meta",
        "event: safety",
        "event: delta",
        "event: citations",
        "event: done",
    ):
        assert expected_event in body


def test_documents_and_terms_endpoints(api_client: TestClient, sample_pdf_bytes: bytes) -> None:
    doc_resp = api_client.post(
        "/api/v1/documents",
        files={"file": ("report.pdf", sample_pdf_bytes, "application/pdf")},
    )
    assert doc_resp.status_code == 200
    assert doc_resp.json()["metadata"]["ocr_used"] is True
    assert doc_resp.json()["safety"]["requires_ocr_verification"] is True

    bad_resp = api_client.post(
        "/api/v1/documents",
        files={"file": ("fake.pdf", b"not a pdf", "application/pdf")},
    )
    assert bad_resp.status_code == 400

    terms_resp = api_client.post(
        "/api/v1/terms",
        json={"text": "Infliximab treats ulcerative Colitis."},
    )
    assert terms_resp.status_code == 200
    assert terms_resp.json()["entity_count"] >= 1


def test_conversations_empty_when_persistence_disabled(api_client: TestClient) -> None:
    assert api_client.get("/api/v1/conversations").json() == []
    assert api_client.get("/api/v1/conversations/missing").status_code == 404


def test_oversized_upload_returns_413_and_malformed_chat_returns_422(
    mock_providers: ProviderRegistry,
) -> None:
    from clinicalgpt.config.settings import AuthMode, ExecutionMode, SecurityConfig, UploadConfig

    tight_settings = Settings(
        execution_mode=ExecutionMode.MOCK,
        auth_mode=AuthMode.LOCAL_LOOPBACK,
        upload=UploadConfig(max_bytes=1024),
        security=SecurityConfig(
            host="127.0.0.1",
            port=8000,
            allowed_hosts=("127.0.0.1", "localhost"),
            allowed_origins=("http://127.0.0.1:8000",),
        ),
    )
    app = create_app(tight_settings, providers=mock_providers)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        too_big = client.post(
            "/api/v1/documents",
            files={"file": ("big.txt", b"a" * 2048, "text/plain")},
        )
        assert too_big.status_code == 413
        bad_payload = client.post("/api/v1/chat", json={"unknown_field": "x"})
        assert bad_payload.status_code == 422
        assert bad_payload.json()["code"] == "validation_error"


class _AssetLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.assets: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "link" and attr_map.get("href"):
            self.assets.append(attr_map["href"] or "")
        elif tag == "script" and attr_map.get("src"):
            self.assets.append(attr_map["src"] or "")


def test_index_and_all_vendored_assets_return_200(api_client: TestClient) -> None:
    index_resp = api_client.get("/")
    assert index_resp.status_code == 200
    parser = _AssetLinkParser()
    parser.feed(index_resp.text)
    local_assets = [
        ref for ref in parser.assets if ref and not ref.startswith(("http://", "https://", "data:"))
    ]
    assert len(local_assets) >= 7
    for asset_url in local_assets:
        resp = api_client.get(asset_url)
        assert resp.status_code == 200, f"Asset returned {resp.status_code}: {asset_url}"

    fa_css_url = "/static/vendor/fontawesome/css/all.min.css"
    fa_resp = api_client.get(fa_css_url)
    assert fa_resp.status_code == 200
    font_refs = re.findall(r"""url\((['"]?)([^'")]+)\1\)""", fa_resp.text)
    assert font_refs
    for _, raw_ref in font_refs:
        if raw_ref.startswith(("data:", "http://", "https://")):
            continue
        cleaned = raw_ref.split("#", 1)[0].split("?", 1)[0]
        resolved = urljoin(fa_css_url, cleaned)
        assert api_client.get(resolved).status_code == 200, f"Font missing: {resolved}"
