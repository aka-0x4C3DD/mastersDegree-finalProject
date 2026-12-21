# SPDX-License-Identifier: Apache-2.0
"""Contract tests for provider Protocols, HF Router, Local OpenAI, and Transformers invariants."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from huggingface_hub import AsyncInferenceClient

from clinicalgpt.config.defaults import ModelEntry, load_models_manifest
from clinicalgpt.providers.base import (
    BioNERProvider,
    DocumentOCRProvider,
    EmbeddingProvider,
    LLMProvider,
    MedicalVisionProvider,
    RerankerProvider,
)
from clinicalgpt.providers.hf_router import (
    HFRouterBioNERProvider,
    HFRouterEmbeddingProvider,
    HFRouterLLMProvider,
    HFRouterRerankerProvider,
    build_hf_inference_client,
    build_openai_client,
    validate_service_base_url,
)
from clinicalgpt.providers.local_openai import LocalOpenAILLMProvider, build_local_openai_client
from clinicalgpt.providers.local_transformers.runtime import (
    build_safe_load_kwargs,
    build_tokenizer_kwargs,
    validate_model_entry,
)
from clinicalgpt.providers.mocks import (
    MockBioNERProvider,
    MockDocumentOCRProvider,
    MockEmbeddingProvider,
    MockLLMProvider,
    MockMedicalVisionProvider,
    MockRerankerProvider,
)
from clinicalgpt.schemas.chat import ChatMessage


def test_mock_providers_satisfy_all_protocols() -> None:
    assert isinstance(MockLLMProvider(), LLMProvider)
    assert isinstance(MockDocumentOCRProvider(), DocumentOCRProvider)
    assert isinstance(MockMedicalVisionProvider(), MedicalVisionProvider)
    assert isinstance(MockBioNERProvider(), BioNERProvider)
    assert isinstance(MockEmbeddingProvider(), EmbeddingProvider)
    assert isinstance(MockRerankerProvider(), RerankerProvider)


@pytest.mark.asyncio
async def test_mock_providers_round_trip(sample_pdf_bytes: bytes, sample_png_bytes: bytes) -> None:
    llm = MockLLMProvider()
    messages = [
        ChatMessage(role="system", content="Guard."),
        ChatMessage(role="user", content="Explain anemia."),
    ]
    reply = await llm.generate(messages)
    assert "Explain anemia." not in reply
    assert "mock provider" in reply.lower()

    chunks = [chunk async for chunk in llm.stream(messages)]
    assert "".join(chunks) == reply

    ocr = MockDocumentOCRProvider()
    pages = await ocr.extract_pdf(sample_pdf_bytes)
    assert len(pages) == 1 and pages[0].ocr_used is True

    vision = MockMedicalVisionProvider()
    pred = await vision.classify_modality(sample_png_bytes)
    assert 0.0 <= pred.confidence <= 1.0

    bioner = MockBioNERProvider()
    entities = await bioner.extract_entities("Patient started Infliximab for Colitis.")
    assert any(e.text == "Infliximab" and e.label == "DRUG" for e in entities)

    emb = MockEmbeddingProvider(dimensions=16)
    vecs = await emb.embed(["hypertension", "diabetes"], is_query=True)
    assert len(vecs) == 2 and len(vecs[0]) == 16

    reranker = MockRerankerProvider()
    ranked = await reranker.rerank(
        "metformin diabetes",
        ["unrelated topic", "metformin therapy for type 2 diabetes"],
        top_k=1,
    )
    assert ranked[0][0] == 1


@pytest.mark.asyncio
async def test_hf_router_llm_auth_retry_and_zero_prompt_echo() -> None:
    seen_requests: list[httpx2.Request] = []
    attempts = {"count": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_requests.append(request)
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx2.Response(503, json={"error": "temporarily unavailable"})
        payload = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1700000000,
            "model": "Qwen/Qwen3.5-9B:deepinfra",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Concise grounded response."},
                    "finish_reason": "stop",
                }
            ],
        }
        return httpx2.Response(200, json=payload)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http_client:
        openai_client = build_openai_client(
            base_url="https://router.huggingface.co/v1",
            api_key="hf_test_secret_token",
            http_client=http_client,
        )
        provider = HFRouterLLMProvider(
            client=openai_client,
            model_id="Qwen/Qwen3.5-9B:deepinfra",
            owns_client=False,
        )
        result = await provider.generate(
            [
                ChatMessage(role="system", content="System guard."),
                ChatMessage(role="user", content="What is HbA1c?"),
            ],
            max_tokens=128,
            temperature=0.0,
        )
    assert result == "Concise grounded response."
    assert "What is HbA1c?" not in result
    assert attempts["count"] == 2
    assert seen_requests[0].headers["authorization"] == "Bearer hf_test_secret_token"
    sent_body = json.loads(seen_requests[1].content.decode("utf-8"))
    assert "messages" in sent_body and "prompt" not in sent_body
    assert sent_body["messages"][0]["role"] == "system"
    assert sent_body["messages"][1]["role"] == "user"


def test_validate_service_base_url_rejects_insecure_remote() -> None:
    with pytest.raises(ValueError, match="https://"):
        validate_service_base_url("http://router.huggingface.co/v1", require_https=True)
    with pytest.raises(ValueError, match="Invalid provider"):
        validate_service_base_url("https://user:pass@router.huggingface.co/v1", require_https=True)


@pytest.mark.asyncio
async def test_local_openai_llm_allows_loopback_http() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == "http://127.0.0.1:8080/v1/chat/completions"
        return httpx2.Response(
            200,
            json={
                "id": "local-1",
                "object": "chat.completion",
                "created": 1700000000,
                "model": "google/medgemma-2-E4B-it",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Local model reply."},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http_client:
        client = build_local_openai_client(
            base_url="http://127.0.0.1:8080/v1",
            http_client=http_client,
        )
        llm = LocalOpenAILLMProvider(
            client=client,
            model_id="google/medgemma-2-E4B-it",
            owns_client=False,
        )
        text = await llm.generate([ChatMessage(role="user", content="Define sepsis.")])
    assert text == "Local model reply."


def test_build_hf_inference_client_never_accepts_bool_token() -> None:
    client = build_hf_inference_client(token=None)
    assert isinstance(client, AsyncInferenceClient)
    assert client.token is None


@pytest.mark.asyncio
async def test_hf_router_embedding_reranker_and_bioner_adapters() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path.endswith("/embeddings")
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "model": "Qwen/Qwen3-Embedding-0.6B:deepinfra",
                "data": [
                    {"object": "embedding", "index": 1, "embedding": [0.0, 1.0]},
                    {"object": "embedding", "index": 0, "embedding": [1.0, 0.0]},
                ],
            },
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http_client:
        oai = build_openai_client(
            base_url="https://router.huggingface.co/v1",
            api_key="hf_abc",
            http_client=http_client,
        )
        emb = HFRouterEmbeddingProvider(client=oai, model_id="Qwen/Qwen3-Embedding-0.6B:deepinfra")
        vectors = await emb.embed(["a", "b"])
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]

    class _FakeEntity:
        word = "Metformin"
        entity_group = "CHEMICAL"
        start = 0
        end = 9
        score = 0.99

    class _FakeInference:
        async def token_classification(self, *args: Any, **kwargs: Any) -> list[Any]:
            return [_FakeEntity()]

        async def sentence_similarity(self, *args: Any, **kwargs: Any) -> list[float]:
            return [0.2, 0.9]

        async def close(self) -> None:
            return None

    fake_client: Any = _FakeInference()
    bioner = HFRouterBioNERProvider(client=fake_client, model_id="OpenMed/test")
    ents = await bioner.extract_entities("Metformin is used for T2DM.")
    assert len(ents) == 1 and ents[0].text == "Metformin"

    reranker = HFRouterRerankerProvider(client=fake_client, model_id="BAAI/bge-reranker-v2-m3")
    ranked = await reranker.rerank("q", ["d0", "d1"], top_k=2)
    assert ranked[0][0] == 1


def test_models_toml_and_safe_load_kwargs_enforce_invariants() -> None:
    manifest = load_models_manifest(Path("models.toml"))
    for profile_name, profile in manifest.profiles.items():
        for model_key, entry in profile.models.items():
            assert entry.trust_remote_code is False, f"{profile_name}.{model_key}"
            assert entry.safetensors is True, f"{profile_name}.{model_key}"
            assert len(entry.revision) == 40
            kwargs = build_safe_load_kwargs(entry, hf_token="hf_tok", device_map="auto")
            assert kwargs["trust_remote_code"] is False
            assert kwargs["use_safetensors"] is True
            assert kwargs["revision"] == entry.revision
            tok_kwargs = build_tokenizer_kwargs(entry, hf_token="hf_tok")
            assert tok_kwargs["trust_remote_code"] is False
            assert tok_kwargs["revision"] == entry.revision

    bad_entry = ModelEntry.model_construct(
        repo_id="org/bad",
        revision="main",
        license="apache-2.0",
        gated=False,
        safetensors=False,
        trust_remote_code=True,
        role="llm",
        mode="local_transformers",
        provider="local",
    )
    with pytest.raises(ValueError, match="trust_remote_code"):
        validate_model_entry(bad_entry)


def test_resolve_dtype_kwarg_supports_transformers_v4_and_v5() -> None:
    from clinicalgpt.providers.local_transformers.runtime import resolve_dtype_kwarg

    class _V5Model:
        @classmethod
        def from_pretrained(cls, repo_id: str, *, dtype: object = None) -> None:
            return None

    class _V4Model:
        @classmethod
        def from_pretrained(cls, repo_id: str, *, torch_dtype: object = None) -> None:
            return None

    assert resolve_dtype_kwarg(_V5Model, "bf16") == {"dtype": "bf16"}
    assert resolve_dtype_kwarg(_V4Model, "bf16") == {"torch_dtype": "bf16"}


@pytest.mark.asyncio
async def test_hf_router_llm_timeout_empty_response_and_cancellation() -> None:
    import asyncio

    from clinicalgpt.providers.base import ProviderNotReadyError

    def empty_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"choices": []})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(empty_handler)) as http_client:
        oai = build_openai_client(
            base_url="https://router.huggingface.co/v1",
            api_key="hf_tok",
            http_client=http_client,
        )
        llm = HFRouterLLMProvider(client=oai, model_id="Qwen/test", max_attempts=1)
        with pytest.raises(ProviderNotReadyError, match="empty completion"):
            await llm.generate([ChatMessage(role="user", content="Hi")])

    def timeout_handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=request)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(timeout_handler)) as http_client:
        oai = build_openai_client(
            base_url="https://router.huggingface.co/v1",
            api_key="hf_tok",
            http_client=http_client,
        )
        llm = HFRouterLLMProvider(client=oai, model_id="Qwen/test", max_attempts=1)
        with pytest.raises(ProviderNotReadyError, match="LLM provider request failed"):
            await llm.generate([ChatMessage(role="user", content="Hi")])

    def cancel_handler(_request: httpx2.Request) -> httpx2.Response:
        raise asyncio.CancelledError()

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(cancel_handler)) as http_client:
        oai = build_openai_client(
            base_url="https://router.huggingface.co/v1",
            api_key="hf_tok",
            http_client=http_client,
        )
        llm = HFRouterLLMProvider(client=oai, model_id="Qwen/test", max_attempts=1)
        with pytest.raises(asyncio.CancelledError):
            await llm.generate([ChatMessage(role="user", content="Hi")])


@pytest.mark.asyncio
async def test_hf_router_llm_stream_error_and_offline_local_health() -> None:
    from clinicalgpt.providers.base import ProviderNotReadyError

    def boom_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(502, json={"error": "bad gateway"})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(boom_handler)) as http_client:
        oai = build_openai_client(
            base_url="http://127.0.0.1:8080/v1",
            api_key=None,
            require_https=False,
            http_client=http_client,
        )
        llm = LocalOpenAILLMProvider(client=oai, model_id="local/model", max_attempts=1)
        health = await llm.health()
        assert health.ready is False
        with pytest.raises(ProviderNotReadyError):
            _ = [chunk async for chunk in llm.stream([ChatMessage(role="user", content="Hi")])]
