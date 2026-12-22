# SPDX-License-Identifier: Apache-2.0
"""Regression tests for core-only installs (no [local-torch]) and upload/API edge cases."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Sequence

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from clinicalgpt.config.defaults import load_models_manifest
from clinicalgpt.config.settings import (
    AuthMode,
    ExecutionMode,
    SecurityConfig,
    Settings,
    UploadConfig,
)
from clinicalgpt.main import create_app
from clinicalgpt.providers.local_transformers import (
    LocalBioNERProvider,
    LocalDocumentOCRProvider,
    LocalEmbeddingProvider,
    LocalMedicalVisionProvider,
)
from clinicalgpt.providers.mocks import MockLLMProvider
from clinicalgpt.providers.registry import ProviderRegistry
from clinicalgpt.schemas.chat import ChatMessage
from clinicalgpt.security.stores import SQLiteEncryptedChatStore, SQLiteEncryptedSessionStore
from conftest import make_test_pdf_bytes


def _make_core_only_registry() -> ProviderRegistry:
    manifest = load_models_manifest("models.toml")
    profile = manifest.get_profile("local_8_16gb_haidef")
    models = profile.models
    return ProviderRegistry(
        llm=MockLLMProvider(ready=True),
        ocr=LocalDocumentOCRProvider(entry=models["ocr"]),
        vision=LocalMedicalVisionProvider(entry=models["vision"]),
        bioner=LocalBioNERProvider(entries=[models["ner_disease"]]),
        embedding=LocalEmbeddingProvider(entry=models["embedding"]),
        reranker=None,
        phi_safe_local=True,
    )


def _make_blank_pdf_bytes() -> bytes:
    """Create a valid 1-page PDF containing zero text (simulates scanned/blank page)."""
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>\nendobj\n",
    ]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        buf.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return buf.getvalue()


def _make_encrypted_like_pdf_bytes() -> bytes:
    return b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Encrypt 99 0 R >>\n%%EOF\n"


def _make_core_only_client() -> TestClient:
    settings = Settings(
        _env_file=None,
        execution_mode=ExecutionMode.MOCK,
        auth_mode=AuthMode.LOCAL_LOOPBACK,
        upload=UploadConfig(max_bytes=1024 * 1024),
        security=SecurityConfig(
            host="127.0.0.1",
            port=8000,
            allowed_hosts=("127.0.0.1", "localhost"),
            allowed_origins=("http://127.0.0.1:8000",),
            rate_limit_rpm=600,
        ),
    )
    app = create_app(settings, providers=_make_core_only_registry())
    return TestClient(app, base_url="http://127.0.0.1:8000")


def test_core_only_chat_and_docs_succeed_with_honest_warnings() -> None:
    with _make_core_only_client() as client:
        # JSON chat succeeds with BioNER unavailable warning (no 503!)
        chat_resp = client.post("/api/v1/chat", json={"query": "Explain hypertension briefly."})
        assert chat_resp.status_code == 200
        body = chat_resp.json()
        assert body["medical_terms"] == []
        assert any("[local-torch]" in w for w in body["capability_warnings"])

        # Streaming chat also succeeds
        stream_resp = client.post(
            "/api/v1/chat",
            json={"query": "Explain anemia.", "stream": True},
        )
        assert stream_resp.status_code == 200
        assert "event: done" in stream_resp.text

        # TXT, CSV, JSON succeed with optional BioNER warning
        for name, content, mime in (
            ("note.txt", b"Patient reports mild headache.", "text/plain"),
            ("labs.csv", b"test,value\nHbA1c,5.7\n", "text/csv"),
            ("labs.json", b'{"HbA1c": 5.7}', "application/json"),
        ):
            resp = client.post("/api/v1/documents", files={"file": (name, content, mime)})
            assert resp.status_code == 200, name
            data = resp.json()
            assert data["medical_terms"] == []
            assert any("[local-torch]" in w for w in data["metadata"]["warnings"])

        # Born-digital text-layer PDF succeeds in core-only install via pypdfium2
        pdf_resp = client.post(
            "/api/v1/documents",
            files={"file": ("digital.pdf", make_test_pdf_bytes(), "application/pdf")},
        )
        assert pdf_resp.status_code == 200
        pdf_data = pdf_resp.json()
        assert "HbA1c" in pdf_data["extracted_text"]
        assert "5.7" in pdf_data["extracted_text"]
        assert pdf_data["metadata"]["ocr_used"] is False
        assert any("[local-torch]" in w for w in pdf_data["metadata"]["warnings"])

        # Blank/scanned PDF warns honestly (no fabricated OCR output)
        blank_resp = client.post(
            "/api/v1/documents",
            files={"file": ("scanned.pdf", _make_blank_pdf_bytes(), "application/pdf")},
        )
        assert blank_resp.status_code == 200
        assert any(
            "requires optional [local-torch]" in w
            for w in blank_resp.json()["metadata"]["warnings"]
        )

        # Explicit /api/v1/terms endpoint MUST still return 503 when BioNER unavailable
        terms_resp = client.post("/api/v1/terms", json={"text": "hypertension"})
        assert terms_resp.status_code == 503

        # Image OCR requires VLM backend and fails cleanly with 503 (never fake output!)
        png_buf = io.BytesIO()
        Image.new("RGB", (8, 8), color=(100, 100, 100)).save(png_buf, format="PNG")
        img_resp = client.post(
            "/api/v1/documents",
            files={"file": ("scan.png", png_buf.getvalue(), "image/png")},
        )
        assert img_resp.status_code == 503


def test_corrupt_and_password_pdf_plus_unicode_and_length_boundaries() -> None:
    with _make_core_only_client() as client:
        # Corrupt / malformed PDF rejected cleanly with 400 (no raw pdfium error)
        bad_pdf = client.post(
            "/api/v1/documents",
            files={"file": ("corrupt.pdf", b"%PDF-1.4\ngarbage-not-valid", "application/pdf")},
        )
        assert bad_pdf.status_code == 400
        assert "PDF could not be opened" in bad_pdf.json()["message"]

        enc_pdf = client.post(
            "/api/v1/documents",
            files={
                "file": ("locked.pdf", _make_encrypted_like_pdf_bytes(), "application/pdf"),
            },
        )
        assert enc_pdf.status_code in (200, 400)

        # Query length boundaries: empty, exact 4000, 4001
        assert client.post("/api/v1/chat", json={"query": ""}).status_code == 422
        assert client.post("/api/v1/chat", json={"query": "a" * 3999}).status_code == 200
        assert client.post("/api/v1/chat", json={"query": "a" * 4000}).status_code == 200
        assert client.post("/api/v1/chat", json={"query": "a" * 4001}).status_code == 422

        # Unicode / mixed-language query accepted cleanly
        uni = client.post(
            "/api/v1/chat",
            json={"query": "What is 高血压 (hypertension) / उच्च रक्तचाप?"},
        )
        assert uni.status_code == 200

        # Unsupported .docx without [office] extra rejected cleanly with 400
        docx_resp = client.post(
            "/api/v1/documents",
            files={
                "file": (
                    "notes.docx",
                    b"PK\x03\x04fake",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert docx_resp.status_code == 400


def test_hf_token_env_alias_and_ncbi_env_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLINICALGPT_HF_TOKEN", raising=False)
    monkeypatch.setenv("HF_TOKEN", "hf_test_alias_token_123456")
    monkeypatch.setenv("NCBI_API_KEY", "ncbi_test_key_99")

    s_from_hf = Settings(_env_file=None)
    assert s_from_hf.hf_token is not None
    assert s_from_hf.hf_token.get_secret_value() == "hf_test_alias_token_123456"
    assert s_from_hf.retrieval.ncbi_api_key is not None
    assert s_from_hf.retrieval.ncbi_api_key.get_secret_value() == "ncbi_test_key_99"

    monkeypatch.setenv("CLINICALGPT_HF_TOKEN", "hf_pref_clinicalgpt_token")
    s_pref = Settings(_env_file=None)
    assert s_pref.hf_token is not None
    assert s_pref.hf_token.get_secret_value() == "hf_pref_clinicalgpt_token"


def test_concurrent_two_user_isolation_and_mid_upload_expiry(
    oidc_env: tuple[TestClient, SQLiteEncryptedSessionStore, SQLiteEncryptedChatStore, str, str],
) -> None:
    client, session_store, _chat_store, reader_sid, uploader_sid = oidc_env
    alice = session_store.get(reader_sid)
    bob = session_store.get(uploader_sid)
    assert alice is not None and bob is not None

    # Alice saves a conversation; Bob saves a distinct conversation
    client.cookies.clear()
    client.cookies.set("clinicalgpt_session", reader_sid)
    client.cookies.set("clinicalgpt_csrf", alice.csrf_token)
    r1 = client.post(
        "/api/v1/chat",
        json={"query": "Alice-only note alpha", "persist": True},
        headers={"X-CSRF-Token": alice.csrf_token, "Origin": "http://127.0.0.1:8000"},
    )
    assert r1.status_code == 200
    alice_cid = r1.json()["conversation_id"]

    client.cookies.clear()
    client.cookies.set("clinicalgpt_session", uploader_sid)
    client.cookies.set("clinicalgpt_csrf", bob.csrf_token)
    r2 = client.post(
        "/api/v1/chat",
        json={"query": "Bob-only note beta", "persist": True},
        headers={"X-CSRF-Token": bob.csrf_token, "Origin": "http://127.0.0.1:8000"},
    )
    assert r2.status_code == 200
    bob_cid = r2.json()["conversation_id"]

    # Bob sees only Bob's conversation and cannot fetch Alice's
    bob_list = client.get("/api/v1/conversations").json()
    assert [c["conversation_id"] for c in bob_list] == [bob_cid]
    assert client.get(f"/api/v1/conversations/{alice_cid}").status_code == 404

    # Expire Bob's session right before upload -> 401
    session_store.delete(uploader_sid)
    expired_upload = client.post(
        "/api/v1/documents",
        files={"file": ("note.txt", b"hello", "text/plain")},
        headers={"X-CSRF-Token": bob.csrf_token, "Origin": "http://127.0.0.1:8000"},
    )
    assert expired_upload.status_code == 401
    client.cookies.clear()


async def test_cancellation_propagates_cleanly_without_hanging() -> None:
    from clinicalgpt.services.chat_service import ChatService

    class _SlowLLM(MockLLMProvider):
        async def generate(
            self,
            messages: Sequence[ChatMessage],
            *,
            max_tokens: int = 1024,
            temperature: float = 0.2,
        ) -> str:
            await asyncio.sleep(5.0)
            return "never"

    from clinicalgpt.schemas.auth import UserPrincipal
    from clinicalgpt.schemas.chat import ChatRequest

    svc = ChatService(llm=_SlowLLM(ready=True))
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            svc.handle_chat(
                ChatRequest(query="Slow query"),
                principal=UserPrincipal(user_id="test"),
            ),
            timeout=0.05,
        )
