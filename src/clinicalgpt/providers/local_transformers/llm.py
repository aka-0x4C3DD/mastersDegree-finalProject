# SPDX-License-Identifier: Apache-2.0
"""Lazy local Transformers causal LLM provider (max_new_tokens only, zero prompt echo)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

from clinicalgpt.config.defaults import ModelEntry
from clinicalgpt.providers.base import ProviderHealth, ProviderNotReadyError
from clinicalgpt.providers.local_transformers.device import detect_device, resolve_torch_dtype
from clinicalgpt.providers.local_transformers.runtime import (
    build_safe_load_kwargs,
    build_tokenizer_kwargs,
    is_local_torch_installed,
    require_local_torch,
    resolve_dtype_kwarg,
    validate_model_entry,
)
from clinicalgpt.schemas.chat import ChatMessage


class LocalTransformersLLMProvider:
    """Lazy-loading local AutoModelForCausalLM provider using safe pinned safetensors."""

    def __init__(self, *, entry: ModelEntry, hf_token: str | None = None) -> None:
        """Initialize the lazy local causal LLM provider with a validated model entry."""
        self._entry = validate_model_entry(entry)
        self._hf_token = hf_token
        self._model: Any = None
        self._tokenizer: Any = None
        self._device_info = detect_device()

    @property
    def model_id(self) -> str:
        """Return the configured Hugging Face repository identifier."""
        return self._entry.repo_id

    @property
    def backend_mode(self) -> str:
        """Return the backend mode identifier for local Transformers."""
        return "local_transformers"

    def _ensure_loaded(self) -> tuple[Any, Any]:
        """Lazily load and cache the causal LM model and tokenizer."""
        require_local_torch()
        if self._model is not None and self._tokenizer is not None:
            return self._model, self._tokenizer

        from transformers import AutoModelForCausalLM, AutoTokenizer

        tok_kwargs = build_tokenizer_kwargs(self._entry, hf_token=self._hf_token)
        tok_kwargs.pop("revision", None)
        tok_kwargs.pop("trust_remote_code", None)
        model_kwargs = build_safe_load_kwargs(
            self._entry,
            hf_token=self._hf_token,
            device_map=self._device_info.device_map,
            low_cpu_mem_usage=self._device_info.low_cpu_mem_usage,
        )
        model_kwargs.pop("revision", None)
        model_kwargs.pop("trust_remote_code", None)
        model_kwargs.pop("use_safetensors", None)
        model_kwargs.update(
            resolve_dtype_kwarg(AutoModelForCausalLM, resolve_torch_dtype(self._device_info))
        )

        self._tokenizer = AutoTokenizer.from_pretrained(
            self._entry.repo_id,
            revision=self._entry.revision,
            trust_remote_code=False,
            **tok_kwargs,
        )
        self._model = AutoModelForCausalLM.from_pretrained(
            self._entry.repo_id,
            revision=self._entry.revision,
            trust_remote_code=False,
            use_safetensors=True,
            **model_kwargs,
        )
        if self._device_info.device_map is None and self._device_info.device != "cpu":
            self._model = self._model.to(self._device_info.device)
        self._model.eval()
        return self._model, self._tokenizer

    def _generate_sync(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int,
        temperature: float,
    ) -> str:
        """Run chat-templated generation synchronously and return only new tokens."""
        import torch

        model, tokenizer = self._ensure_loaded()
        structured = [{"role": msg.role, "content": msg.content} for msg in messages]
        if hasattr(tokenizer, "apply_chat_template"):
            rendered = tokenizer.apply_chat_template(
                structured,
                tokenize=False,
                add_generation_prompt=True,
            )
        else:
            rendered = "\n".join(f"{m['role']}: {m['content']}" for m in structured)

        encoded = tokenizer(rendered, return_tensors="pt")
        input_len = int(encoded["input_ids"].shape[1])
        target_device = next(model.parameters()).device
        encoded = {k: v.to(target_device) for k, v in encoded.items()}

        pad_id = getattr(tokenizer, "pad_token_id", None)
        gen_kwargs: dict[str, Any] = {
            "max_new_tokens": max(1, int(max_tokens)),
            "do_sample": temperature > 0.0,
            "pad_token_id": pad_id
            if pad_id is not None
            else getattr(tokenizer, "eos_token_id", None),
        }
        if temperature > 0.0:
            gen_kwargs["temperature"] = temperature

        with torch.inference_mode():
            output_ids = model.generate(**encoded, **gen_kwargs)

        new_tokens = output_ids[0][input_len:]
        return str(tokenizer.decode(new_tokens, skip_special_tokens=True)).strip()

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> str:
        """Generate a completion on a worker thread from structured chat messages."""
        if not messages:
            raise ValueError("messages must not be empty")
        try:
            return await asyncio.to_thread(
                self._generate_sync,
                messages,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        except ProviderNotReadyError:
            raise
        except Exception as exc:
            raise ProviderNotReadyError("Local LLM inference failed") from exc

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> AsyncIterator[str]:
        """Yield words from a generated response as an async stream."""
        text = await self.generate(messages, max_tokens=max_tokens, temperature=temperature)
        if text:
            words = text.split(" ")
            for idx, word in enumerate(words):
                yield f"{word}{' ' if idx < len(words) - 1 else ''}"

    async def health(self) -> ProviderHealth:
        """Report local LLM readiness based on the local-torch extra."""
        installed = is_local_torch_installed()
        return ProviderHealth(
            provider_id="local_transformers_llm",
            role="llm",
            ready=installed,
            model_id=self._entry.repo_id,
            mode="local_transformers",
            detail=None if installed else "missing_local_torch_extra",
            extra={"revision": self._entry.revision, "device": self._device_info.device},
        )

    async def aclose(self) -> None:
        """Release references to the loaded model and tokenizer."""
        self._model = None
        self._tokenizer = None
