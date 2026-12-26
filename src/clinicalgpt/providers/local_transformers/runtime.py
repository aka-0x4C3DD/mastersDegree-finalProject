# SPDX-License-Identifier: Apache-2.0
"""Safe Hugging Face Hub/Transformers loading invariants (no pickle, no remote code, SHA pin)."""

from __future__ import annotations

import importlib.util
import inspect
import re
from typing import Any

from clinicalgpt.config.defaults import ModelEntry
from clinicalgpt.providers.base import ProviderNotReadyError

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


def is_local_torch_installed() -> bool:
    """Return True if optional [local-torch] dependencies (torch + transformers) are installed."""
    return (
        importlib.util.find_spec("torch") is not None
        and importlib.util.find_spec("transformers") is not None
    )


def require_local_torch() -> None:
    """Raise ProviderNotReadyError with clear install hint when [local-torch] is absent."""
    if not is_local_torch_installed():
        raise ProviderNotReadyError(
            "Local transformers backend requires optional extra: uv sync --extra local-torch"
        )


def validate_model_entry(entry: ModelEntry) -> ModelEntry:
    """Re-verify security invariants on a ModelEntry prior to loading weights."""
    if entry.trust_remote_code:
        raise ValueError(f"Refusing trust_remote_code=True for {entry.repo_id}")
    if not entry.safetensors:
        raise ValueError(f"Refusing pickle weights (safetensors=False) for {entry.repo_id}")
    if not _SHA40_RE.fullmatch(entry.revision):
        raise ValueError(
            f"Refusing unpinned revision {entry.revision!r} for {entry.repo_id}; "
            "40-char commit SHA required"
        )
    return entry


def build_safe_load_kwargs(
    entry: ModelEntry,
    *,
    hf_token: str | None = None,
    device_map: str | None = None,
    low_cpu_mem_usage: bool = True,
) -> dict[str, Any]:
    """Build mandatory safe from_pretrained kwargs enforcing safetensors, SHA pin, no remote."""
    validated = validate_model_entry(entry)
    kwargs: dict[str, Any] = {
        "revision": validated.revision,
        "trust_remote_code": False,
        "use_safetensors": True,
        "low_cpu_mem_usage": low_cpu_mem_usage,
    }
    if device_map is not None:
        kwargs["device_map"] = device_map
    if isinstance(hf_token, str) and hf_token.strip():
        kwargs["token"] = hf_token.strip()
    return kwargs


def build_tokenizer_kwargs(entry: ModelEntry, *, hf_token: str | None = None) -> dict[str, Any]:
    """Build safe tokenizer/processor loading kwargs enforcing SHA pin and no remote code."""
    validated = validate_model_entry(entry)
    kwargs: dict[str, Any] = {
        "revision": validated.revision,
        "trust_remote_code": False,
    }
    if isinstance(hf_token, str) and hf_token.strip():
        kwargs["token"] = hf_token.strip()
    return kwargs


def resolve_dtype_kwarg(model_cls: Any, dtype: object) -> dict[str, object]:
    """Use `dtype` on transformers 5.x / >=4.56, falling back to `torch_dtype` on older 4.x."""
    try:
        params = inspect.signature(model_cls.from_pretrained).parameters
    except (TypeError, ValueError):
        return {"dtype": dtype}
    if "dtype" in params:
        return {"dtype": dtype}
    return {"torch_dtype": dtype}


def load_pinned_safetensors_pair(
    entry: ModelEntry,
    *,
    hf_token: str | None,
    device_info: Any,
    loader_cls: Any,
    model_cls: Any,
) -> tuple[Any, Any]:
    """Lazily load and eval a pinned safetensors preprocessor/tokenizer and model pair."""
    require_local_torch()
    validated = validate_model_entry(entry)
    tok_kwargs = build_tokenizer_kwargs(validated, hf_token=hf_token)
    tok_kwargs.pop("revision", None)
    tok_kwargs.pop("trust_remote_code", None)

    model_kwargs = build_safe_load_kwargs(
        validated,
        hf_token=hf_token,
        device_map=None,
        low_cpu_mem_usage=device_info.low_cpu_mem_usage,
    )
    model_kwargs.pop("revision", None)
    model_kwargs.pop("trust_remote_code", None)
    model_kwargs.pop("use_safetensors", None)

    loader = loader_cls.from_pretrained(
        validated.repo_id,
        revision=validated.revision,
        trust_remote_code=False,
        **tok_kwargs,
    )
    model = model_cls.from_pretrained(
        validated.repo_id,
        revision=validated.revision,
        trust_remote_code=False,
        use_safetensors=True,
        **model_kwargs,
    )
    if device_info.device != "cpu":
        model = model.to(device_info.device)
    model.eval()
    return loader, model
