# SPDX-License-Identifier: Apache-2.0
"""Opt-in live smoke tests (excluded by default via -m 'not live')."""

from __future__ import annotations

import pytest

from clinicalgpt.config.settings import ExecutionMode, Settings
from clinicalgpt.providers.registry import build_provider_registry
from clinicalgpt.schemas.chat import ChatMessage


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_configured_llm_smoke() -> None:
    settings = Settings()
    assert settings.execution_mode != ExecutionMode.MOCK, "Select a real backend for live tests"
    registry = build_provider_registry(settings)
    try:
        health = await registry.probe_health()
        assert health["llm"].ready is True
        reply = await registry.llm.generate(
            [ChatMessage(role="user", content="State what hypertension means in one sentence.")],
            max_tokens=96,
            temperature=0.0,
        )
        assert len(reply.strip()) > 0
    finally:
        await registry.aclose()
