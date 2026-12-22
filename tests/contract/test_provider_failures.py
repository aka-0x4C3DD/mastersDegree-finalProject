# SPDX-License-Identifier: Apache-2.0
"""Provider contracts for interrupted streams, retries, ownership and optional profiles."""

import base64
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import httpx2
import pytest
from huggingface_hub import AsyncInferenceClient

from clinicalgpt.config import ExecutionMode, Settings, load_models_manifest
from clinicalgpt.providers.base import ProviderNotReadyError
from clinicalgpt.providers.hf_router import (
    HFRouterBioNERProvider,
    HFRouterEmbeddingProvider,
    HFRouterLLMProvider,
    HFRouterRerankerProvider,
    HFRouterVisionProvider,
    build_openai_client,
    validate_service_base_url,
)
from clinicalgpt.providers.hf_router.client import HFRouterClients, retry_async
from clinicalgpt.providers.local_openai import LocalOpenAIVisionProvider
from clinicalgpt.providers.registry import build_mock_registry, build_provider_registry
from clinicalgpt.schemas.chat import ChatMessage


@pytest.mark.parametrize(("status", "attempts"), [(400, 1), (429, 2), (503, 2)])
async def test_retries_bound_transient_errors_but_reject_bad_requests(
    status: int,
    attempts: int,
) -> None:
    response = httpx.Response(status, request=httpx.Request("GET", "https://example.org"))
    with pytest.raises(httpx.HTTPStatusError) as failure:
        response.raise_for_status()
    operation = AsyncMock(side_effect=failure.value)
    with pytest.raises(httpx.HTTPStatusError) as raised:
        await retry_async(operation, max_attempts=2, base_delay_s=0)
    assert raised.value is failure.value
    assert operation.await_count == attempts


async def test_retry_recovers_from_connection_reset_and_validates_budget() -> None:
    with pytest.raises(ValueError, match="scheme"):
        validate_service_base_url("ftp://example.org", require_https=False)
    operation = AsyncMock(side_effect=[httpx.ConnectError("reset"), "ok"])
    with pytest.raises(ValueError, match="max_attempts"):
        await retry_async(operation, max_attempts=0)
    operation.assert_not_awaited()
    assert await retry_async(operation, base_delay_s=0) == "ok"
    assert operation.await_count == 2


async def test_stream_skips_role_and_usage_chunks_and_rejects_null_completions() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("models"):
            return httpx2.Response(200, json={"data": []})
        if b'"stream":true' in request.content.replace(b" ", b""):
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text=(
                    'data: {"choices":[{"index":0,"delta":{"role":"assistant"}}]}\n\n'
                    'data: {"choices":[{"index":0,"delta":{"content":"hello"}}]}\n\n'
                    'data: {"choices":[],"usage":{"total_tokens":12}}\n\n'
                    "data: [DONE]\n\n"
                ),
            )
        return httpx2.Response(200, json={"choices": [{"message": {"content": None}}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        client = build_openai_client(
            base_url="https://example.org/v1", api_key=None, http_client=http
        )
        llm = HFRouterLLMProvider(client=client, model_id="test")
        messages = [ChatMessage(role="user", content="sample")]
        assert llm.backend_mode == "hf_router"
        assert (await llm.health()).model_id == llm.model_id == "test"
        with pytest.raises(ValueError, match="empty"):
            await llm.generate([])
        with pytest.raises(ProviderNotReadyError, match="non-text"):
            await llm.generate(messages)
        assert [text async for text in llm.stream(messages)] == ["hello"]
        await llm.aclose()
        assert http.is_closed


async def test_local_vision_preserves_original_bytes_and_hides_failure_details(
    sample_png_bytes: bytes,
) -> None:
    client = Mock()
    client.models.list = AsyncMock(side_effect=[[], OSError("private")])
    client.close = AsyncMock()
    content = SimpleNamespace(message=SimpleNamespace(content=" 5.7% "))
    create = AsyncMock(side_effect=[SimpleNamespace(choices=[content]), OSError("private")])
    client.chat.completions.create = create
    vision = LocalOpenAIVisionProvider(client=client, model_id="local-ocr", owns_client=True)
    assert (await vision.health()).model_id == vision.model_id == "local-ocr"
    assert (await vision.health()).detail == "OSError"
    page = await vision.ocr_image(sample_png_bytes, page_number=7)
    assert page.page_number == 7 and page.text == "5.7%" and page.warnings
    url = create.call_args.kwargs["messages"][1]["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == sample_png_bytes
    with pytest.raises(ProviderNotReadyError, match="OCR request failed"):
        await vision.ocr_image(sample_png_bytes)
    await vision.aclose()
    client.close.assert_awaited_once()
    await LocalOpenAIVisionProvider(client=client, model_id="shared").aclose()
    client.close.assert_awaited_once()


@pytest.mark.parametrize("owned", [True, False])
async def test_remote_specialists_empty_inputs_failures_and_client_ownership(owned: bool) -> None:
    hf = AsyncMock(spec=AsyncInferenceClient)
    hf.close = AsyncMock()
    api = Mock(close=AsyncMock())
    failure = RuntimeError("private details")
    api.embeddings.create = AsyncMock(side_effect=failure)
    hf.sentence_similarity.side_effect = failure
    hf.token_classification.side_effect = [[SimpleNamespace(word="")], failure]
    hf.zero_shot_image_classification.side_effect = [
        [SimpleNamespace(label="x-ray", score=1.1), SimpleNamespace(label="other", score=-1)],
        [],
        failure,
    ]
    emb = HFRouterEmbeddingProvider(client=api, model_id="embedding", owns_client=owned)
    rank = HFRouterRerankerProvider(client=hf, model_id="reranker", owns_client=owned)
    ner = HFRouterBioNERProvider(client=hf, model_id="ner", owns_client=owned)
    vision = HFRouterVisionProvider(client=hf, model_id="vision", owns_client=owned)
    providers_with_model: list[
        HFRouterEmbeddingProvider | HFRouterRerankerProvider | HFRouterVisionProvider
    ] = [emb, rank, vision]
    for provider in providers_with_model:
        assert (await provider.health()).model_id == provider.model_id
    assert (await ner.health()).provider_id == ner.provider_id
    assert await emb.embed([]) == []
    assert await rank.rerank("query", []) == []
    assert await ner.extract_entities("  ") == []
    hf.token_classification.assert_not_awaited()
    assert await ner.extract_entities("test") == []
    result = await vision.classify_modality(b"image", candidate_labels=["x-ray", "other"])
    assert result.alternatives == {"x-ray": 1.0, "other": 0.0} and result.supported
    with pytest.raises(ProviderNotReadyError, match="empty predictions"):
        await vision.classify_modality(b"image")
    calls: list[tuple[Callable[..., Awaitable[Any]], tuple[Any, ...]]] = [
        (rank.rerank, ("q", ["doc"])),
        (ner.extract_entities, ("text",)),
        (vision.classify_modality, (b"image",)),
        (emb.embed, (["text"],)),
    ]
    for method, args in calls:
        with pytest.raises(ProviderNotReadyError, match="provider request failed") as exc:
            await method(*args)
        assert exc.value.__cause__ is failure
    closables: list[
        HFRouterEmbeddingProvider
        | HFRouterBioNERProvider
        | HFRouterRerankerProvider
        | HFRouterVisionProvider
    ] = [emb, ner, rank, vision]
    for closable in closables:
        await closable.aclose()
    assert api.close.await_count == int(owned)
    assert hf.close.await_count == 3 * int(owned)
    if not owned:
        await HFRouterClients(api, hf).aclose()
        api.close.assert_awaited_once()
        hf.close.assert_awaited_once()


async def test_registry_releases_shared_clients_once_and_respects_missing_roles() -> None:
    registry = build_provider_registry(
        Settings(execution_mode=ExecutionMode.LOCAL_TRANSFORMERS, model_profile="local_cpu_4b")
    )
    assert registry.vision is None and registry.reranker is None
    assert set(await registry.probe_health()) == {"llm", "ocr", "embedding", "bioner"}
    closer = SimpleNamespace(close=Mock())
    registry._extra_closers.extend([closer, closer, object()])
    await registry.aclose()
    closer.close.assert_called_once()


@pytest.mark.parametrize(
    ("mode", "profile"),
    [
        (ExecutionMode.HF_ROUTER, "remote_hf_router"),
        (ExecutionMode.HF_ENDPOINT, "local_8_16gb_haidef"),
    ],
)
async def test_router_and_endpoint_do_not_advertise_local_privacy(
    mode: ExecutionMode,
    profile: str,
) -> None:
    registry = build_provider_registry(
        Settings(
            execution_mode=mode,
            model_profile=profile,
            hf_token="synthetic",
            hf_endpoint_url="https://inference.example.org/v1",
        )
    )
    try:
        assert not registry.phi_safe_local
        assert registry.llm.backend_mode == mode.value
        assert (registry.vision is None) == (profile == "remote_hf_router")
    finally:
        await registry.aclose()


def test_invalid_profile_or_missing_endpoint_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="CLINICALGPT_HF_ENDPOINT_URL"):
        build_provider_registry(
            Settings(execution_mode=ExecutionMode.HF_ENDPOINT, hf_endpoint_url="")
        )
    profile = load_models_manifest().get_profile()
    profile.models.pop("llm")
    monkeypatch.setattr("clinicalgpt.providers.registry._load_profile", lambda _: profile)
    with pytest.raises(ValueError, match="missing required"):
        build_provider_registry(Settings(execution_mode=ExecutionMode.LOCAL_OPENAI))


async def test_mock_registry_ids_and_deterministic_limits() -> None:
    registry = build_mock_registry()
    health = await registry.probe_health()
    for role in ["ocr", "vision", "embedding", "reranker"]:
        assert getattr(registry, role).model_id == health[role].model_id
    (vector,) = await registry.embedding.embed(["  "])
    assert vector[0] == 1 and sum(vector[1:]) == 0
    assert len(await registry.bioner.extract_entities("Colitis " * 40)) == 25
    await registry.aclose()
