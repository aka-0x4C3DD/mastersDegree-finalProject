# SPDX-License-Identifier: Apache-2.0
"""Exercise local adapters through their public APIs, substituting only the model runtimes."""

from __future__ import annotations

import io
import sys
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from importlib.machinery import ModuleSpec
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from PIL import Image

from clinicalgpt.config.defaults import ModelEntry, load_models_manifest
from clinicalgpt.providers.base import ProviderNotReadyError
from clinicalgpt.providers.local_transformers import (
    LocalBioNERProvider,
    LocalDocumentOCRProvider,
    LocalEmbeddingProvider,
    LocalMedicalVisionProvider,
    LocalRerankerProvider,
    LocalTransformersLLMProvider,
    detect_device,
    render_pdf_page_png,
    validate_model_entry,
)
from clinicalgpt.providers.local_transformers.runtime import resolve_dtype_kwarg
from clinicalgpt.schemas.chat import ChatMessage


@pytest.fixture
def models() -> dict[str, ModelEntry]:
    return load_models_manifest().get_profile().models


@pytest.fixture(params=["cpu", "mps"])
def runtime(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Tiny in-memory stand-ins give deterministic SDK responses without downloading weights."""
    device = request.param
    torch = SimpleNamespace(
        __spec__=ModuleSpec("torch", loader=None),
        cuda=SimpleNamespace(is_available=lambda: False),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: device == "mps")),
        float32="fp32",
        float16="fp16",
        inference_mode=nullcontext,
        softmax=Mock(),
        clamp=Mock(),
        nn=SimpleNamespace(functional=SimpleNamespace(normalize=Mock())),
    )
    tokenizer = MagicMock(pad_token_id=0, eos_token_id=99)
    tokenizer.apply_chat_template.return_value = "formatted"
    tokenizer.return_value = {"input_ids": MagicMock(shape=(1, 2)), "attention_mask": MagicMock()}
    for tensor in tokenizer.return_value.values():
        tensor.to.return_value = tensor
    model = MagicMock()
    model.to.return_value = model
    model.parameters.side_effect = lambda: iter([SimpleNamespace(device=device)])
    loader = Mock()
    loader.from_pretrained.return_value = model
    preprocessor = Mock()
    preprocessor.from_pretrained.return_value = tokenizer
    sdk = SimpleNamespace(
        __spec__=ModuleSpec("transformers", loader=None),
        AutoModel=loader,
        AutoModelForCausalLM=loader,
        AutoModelForTokenClassification=loader,
        AutoModelForImageTextToText=loader,
        AutoModelForSequenceClassification=loader,
        AutoTokenizer=preprocessor,
        AutoProcessor=preprocessor,
        pipeline=Mock(),
    )
    for key, obj in {
        "torch": torch,
        "torch.nn": torch.nn,
        "torch.nn.functional": torch.nn.functional,
        "transformers": sdk,
    }.items():
        monkeypatch.setitem(sys.modules, key, obj)
    return SimpleNamespace(
        torch=torch,
        sdk=sdk,
        loader=loader.from_pretrained,
        processor=tokenizer,
        model=model,
        device=device,
    )


def test_optional_dependencies_and_cuda_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "torch", None)
    assert detect_device().device == "cpu"
    cuda = SimpleNamespace(is_available=lambda: True)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    assert detect_device().torch_dtype_name == "float16"
    cuda.is_bf16_supported = lambda: True
    assert detect_device().torch_dtype_name == "bfloat16"
    assert detect_device().device_map == "auto"
    assert resolve_dtype_kwarg(SimpleNamespace(from_pretrained=object()), "fp32") == {
        "dtype": "fp32"
    }


def test_untrusted_entries_are_rechecked_after_copy(models: dict[str, ModelEntry]) -> None:
    updates: list[tuple[dict[str, Any], str]] = [
        ({"safetensors": False}, "pickle"),
        ({"revision": "main"}, "unpinned"),
    ]
    for update, reason in updates:
        with pytest.raises(ValueError, match=reason):
            validate_model_entry(models["llm"].model_copy(update=update))
    with pytest.raises(
        ValueError,
        match="At least one",
    ):
        LocalBioNERProvider(entries=[])


async def test_local_generation_never_decodes_prompt_and_respects_zero_pad_id(
    models: dict[str, ModelEntry],
    runtime: SimpleNamespace,
) -> None:
    entry = models["llm"]
    llm = LocalTransformersLLMProvider(entry=entry, hf_token=" synthetic ")
    assert llm.model_id == entry.repo_id and llm.backend_mode == "local_transformers"
    assert (await llm.health()).ready
    with pytest.raises(ValueError, match="must not be empty"):
        await llm.generate([])
    runtime.model.generate.return_value = [[10, 11, 12, 13]]
    runtime.processor.decode.return_value = "  sample output  "
    prompt = [ChatMessage(role="user", content="synthetic input")]
    assert await llm.generate(prompt, max_tokens=2, temperature=0) == "sample output"
    runtime.processor.decode.assert_called_once_with([12, 13], skip_special_tokens=True)
    args = runtime.model.generate.call_args.kwargs
    assert args["max_new_tokens"] == 2 and "temperature" not in args and not args["do_sample"]
    assert args["pad_token_id"] == 0
    del runtime.processor.apply_chat_template
    runtime.processor.pad_token_id = None
    assert [part async for part in llm.stream(prompt)] == ["sample ", "output"]
    assert runtime.processor.call_args.args[0] == "user: synthetic input"
    assert runtime.model.generate.call_args.kwargs["temperature"] == 0.2
    assert runtime.model.generate.call_args.kwargs["pad_token_id"] == 99
    runtime.processor.decode.return_value = " "
    assert [part async for part in llm.stream(prompt)] == []
    runtime.loader.assert_called_once()
    opts = runtime.loader.call_args.kwargs
    assert opts["revision"] == entry.revision and opts["use_safetensors"]
    assert opts["trust_remote_code"] is False and opts["token"] == "synthetic"
    await llm.aclose()
    await llm.generate(prompt)
    assert runtime.loader.call_count == 2


async def test_ner_skips_invalid_spans_and_retries_a_partial_load(
    models: dict[str, ModelEntry],
    runtime: SimpleNamespace,
) -> None:
    entries = [models["ner_disease"], models["ner_pharma"]]
    ner = LocalBioNERProvider(entries=entries)
    assert (await ner.health()).provider_id == ner.provider_id
    assert await ner.extract_entities("  ") == []
    runtime.sdk.pipeline.return_value.return_value = [
        {"word": " A ", "entity": "TEST", "score": 1.2},
        {"word": "invalid", "start": 4, "end": 1},
        {"word": ""},
    ]
    runtime.loader.side_effect = [runtime.model, OSError("interrupted")]
    with pytest.raises(ProviderNotReadyError, match="BioNER"):
        await ner.extract_entities("A")
    runtime.loader.side_effect = None
    for _ in range(2):
        entities = await ner.extract_entities("A")
        assert [e.source for e in entities] == [e.repo_id for e in entries]
        assert all(e.text == "A" and e.score == 1 and e.label == "TEST" for e in entities)
    assert runtime.loader.call_count == 4
    await ner.aclose()


async def test_query_and_article_embeddings_cache_per_revision(
    models: dict[str, ModelEntry],
    runtime: SimpleNamespace,
) -> None:
    query = models["embedding"]
    article = query.model_copy(update={"revision": "b" * 40})
    provider = LocalEmbeddingProvider(entry=query, article_entry=article)
    assert provider.model_id == query.repo_id and (await provider.health()).ready
    assert await provider.embed([]) == []
    normalize = runtime.torch.nn.functional.normalize
    normalize.return_value.cpu.return_value.tolist.return_value = [[0, 1]]
    for is_query in [True, False, True]:
        assert await provider.embed(["test"], is_query=is_query) == [[0.0, 1.0]]
    assert normalize.call_args.kwargs == {"p": 2, "dim": -1}
    assert [c.kwargs["revision"] for c in runtime.loader.call_args_list] == [
        query.revision,
        article.revision,
    ]
    await provider.aclose()


async def test_reranker_stable_ties_and_single_passage(
    models: dict[str, ModelEntry],
    runtime: SimpleNamespace,
) -> None:
    rerank = LocalRerankerProvider(entry=models["reranker"])
    assert (await rerank.health()).model_id == rerank.model_id
    assert await rerank.rerank("query", []) == []
    scores = runtime.model.return_value.logits.squeeze.return_value.cpu.return_value.tolist
    scores.side_effect = [[0.5, 0.1, 0.5], 0.4]
    assert await rerank.rerank("query", ["a", "b", "c"], top_k=2) == [(0, 0.5), (2, 0.5)]
    assert await rerank.rerank("query", ["one"]) == [(0, 0.4)]
    assert runtime.processor.call_args.args[0] == [["query", "one"]]
    runtime.loader.assert_called_once()
    await rerank.aclose()


async def test_classification_and_uncertain_modality(
    models: dict[str, ModelEntry],
    runtime: SimpleNamespace,
    sample_png_bytes: bytes,
) -> None:
    vision = LocalMedicalVisionProvider(entry=models["vision"])
    assert (await vision.health()).model_id == vision.model_id
    scores = runtime.torch.softmax.return_value.cpu.return_value.tolist
    scores.side_effect = [[0.1, 0.9], [0.2] * 5]
    result = await vision.classify_modality(sample_png_bytes, candidate_labels=["a", "b"])
    assert result.label == "b" and result.supported and result.confidence == 0.9
    assert runtime.processor.call_args.kwargs["images"].mode == "RGB"
    assert not (
        await vision.classify_modality(sample_png_bytes, candidate_labels=list("abcde"))
    ).supported
    runtime.loader.assert_called_once()
    await vision.aclose()


async def test_rendered_pdf_ocr_uses_capped_dpi_and_preserves_decimals(
    models: dict[str, ModelEntry],
    runtime: SimpleNamespace,
    sample_pdf_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if runtime.device == "cpu":
        runtime.sdk.AutoModelForVision2Seq = runtime.sdk.AutoModelForImageTextToText
        del runtime.sdk.AutoModelForImageTextToText
    png = render_pdf_page_png(sample_pdf_bytes, 1, dpi=300, max_dpi=72)
    with Image.open(io.BytesIO(png)) as img:
        assert img.size == (612, 792)
    provider = LocalDocumentOCRProvider(entry=models["ocr"], min_text_chars=100)
    assert provider.model_id == (await provider.health()).model_id
    runtime.processor.batch_decode.return_value = [" A1c 5.7 "]
    first = await provider.extract_pdf(sample_pdf_bytes, dpi=72)
    assert first[0].text == "A1c 5.7" and first[0].ocr_used
    assert "Verify" in first[0].warnings[0]
    runtime.model.generate.return_value.__getitem__.assert_called_with(
        (slice(None), slice(2, None))
    )
    monkeypatch.setattr(
        "clinicalgpt.providers.local_transformers.ocr_vlm.extract_pdf_text_fast_path",
        lambda data, *, max_pages: ([(1, "")], 2),
    )
    truncated = await provider.extract_pdf(sample_pdf_bytes, max_pages=1, dpi=72)
    assert any("truncated" in w for w in truncated[0].warnings)
    runtime.loader.assert_called_once()
    await provider.aclose()
    monkeypatch.setitem(sys.modules, "torch", None)
    fallback = await provider.extract_pdf(sample_pdf_bytes, max_pages=1)
    assert not fallback[0].ocr_used and len(fallback[0].warnings) == 2


@pytest.mark.parametrize("not_ready", [False, True])
async def test_runtime_failures_are_sanitized_and_readiness_errors_preserved(
    models: dict[str, ModelEntry],
    runtime: SimpleNamespace,
    not_ready: bool,
) -> None:
    error = ProviderNotReadyError("offline") if not_ready else RuntimeError("private details")
    runtime.loader.side_effect = error
    llm = LocalTransformersLLMProvider(entry=models["llm"])
    calls: list[tuple[Callable[..., Awaitable[Any]], tuple[Any, ...]]] = [
        (llm.generate, ([ChatMessage(role="user", content="hello")],)),
        (LocalEmbeddingProvider(entry=models["embedding"]).embed, (["sample"],)),
        (LocalRerankerProvider(entry=models["reranker"]).rerank, ("q", ["doc"])),
        (LocalMedicalVisionProvider(entry=models["vision"]).classify_modality, (b"png",)),
        (LocalDocumentOCRProvider(entry=models["ocr"]).ocr_image, (b"png",)),
        (LocalBioNERProvider(entries=[models["ner_disease"]]).extract_entities, ("test",)),
    ]
    for method, args in calls:
        with pytest.raises(ProviderNotReadyError) as caught:
            await method(*args)
        assert "private details" not in str(caught.value)
        if not_ready:
            assert caught.value is error
