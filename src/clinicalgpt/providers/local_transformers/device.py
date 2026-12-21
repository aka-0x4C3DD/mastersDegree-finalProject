# SPDX-License-Identifier: Apache-2.0
"""Lazy hardware detection selecting bfloat16/fp16/MPS/CPU with device_map='auto'."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

DeviceKind = Literal["cuda", "mps", "cpu"]


@dataclass(frozen=True)
class DeviceSelection:
    """Resolved PyTorch device and dtype configuration (without custom layer sharding)."""

    device: DeviceKind
    torch_dtype_name: Literal["bfloat16", "float16", "float32"]
    device_map: str | None
    low_cpu_mem_usage: bool = True


def detect_device() -> DeviceSelection:
    """Detect best available torch device lazily; falls back cleanly to CPU."""
    try:
        import torch
    except ImportError:
        return DeviceSelection(
            device="cpu",
            torch_dtype_name="float32",
            device_map=None,
            low_cpu_mem_usage=True,
        )

    if torch.cuda.is_available():
        use_bf16 = bool(getattr(torch.cuda, "is_bf16_supported", lambda: False)())
        return DeviceSelection(
            device="cuda",
            torch_dtype_name="bfloat16" if use_bf16 else "float16",
            device_map="auto",
            low_cpu_mem_usage=True,
        )

    mps_backend = getattr(torch.backends, "mps", None)
    if mps_backend is not None and mps_backend.is_available():
        return DeviceSelection(
            device="mps",
            torch_dtype_name="float16",
            device_map=None,
            low_cpu_mem_usage=True,
        )

    return DeviceSelection(
        device="cpu",
        torch_dtype_name="float32",
        device_map=None,
        low_cpu_mem_usage=True,
    )


def resolve_torch_dtype(selection: DeviceSelection) -> object:
    """Return concrete torch.dtype object for a DeviceSelection."""
    import torch

    return getattr(torch, selection.torch_dtype_name)
