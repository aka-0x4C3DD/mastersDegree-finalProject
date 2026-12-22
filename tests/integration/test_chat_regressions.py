# SPDX-License-Identifier: Apache-2.0
"""Chat privacy, grounding, and encrypted history at the JSON and SSE boundaries."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from clinicalgpt.config.settings import RetrievalConfig, Settings
from clinicalgpt.main import create_app
from clinicalgpt.providers.mocks import MockLLMProvider
from clinicalgpt.providers.registry import ProviderRegistry
from clinicalgpt.services.retrieval.service import RetrievalService


def _chat(client: TestClient, **body: object) -> dict[str, object]:
    response = client.post("/api/v1/chat", json=body)
    assert response.status_code == 200
    if not body.get("stream"):
        return response.json()

    events = {}
    for frame in response.text.strip().split("\n\n"):
        event, data = frame.splitlines()
        events[event.removeprefix("event: ")] = json.loads(data.removeprefix("data: "))
    assert "error" not in events
    return {**events["meta"], **events.get("citations", {}), **events["done"]}


@pytest.mark.parametrize("stream", [False, True])
def test_search_opt_out_overrides_default(
    loopback_settings: Settings, mock_providers: ProviderRegistry, stream: bool
) -> None:
    settings = loopback_settings.model_copy(
        update={"retrieval": RetrievalConfig(search_web_default=True)}
    )
    retrieval = RetrievalService()
    app = create_app(settings, providers=mock_providers, retrieval_service=retrieval)
    llm = mock_providers.llm
    with (
        TestClient(app, base_url="http://127.0.0.1:8000") as client,
        patch.object(llm, "generate", wraps=llm.generate) as generate,
        patch.object(retrieval, "retrieve", return_value=[]) as retrieve,
    ):
        result = _chat(client, query="Explain hypertension", search_web=False, stream=stream)
        retrieve.assert_not_awaited()
        assert generate.await_count == (0 if stream else 1)
        assert result["search_keywords"] == []

        inherited = _chat(client, query="Explain hypertension", stream=stream)
        retrieve.assert_awaited_once()
        assert inherited["search_keywords"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "rewrite",
    [
        RuntimeError("unavailable"),
        "invalid JSON",
        "[]",
        '["   "]',
        '["hypertension", 123]',
        'extra text ["private"]',
        '["name@example.org"]',
        '["MRN-1234567"]',
    ],
)
def test_failed_keyword_rewrite_skips_search(
    loopback_settings: Settings, mock_providers: ProviderRegistry, stream: bool, rewrite: object
) -> None:
    retrieval = RetrievalService()
    mock_providers.llm = MockLLMProvider(canned_answer="Local answer")
    app = create_app(loopback_settings, providers=mock_providers, retrieval_service=retrieval)
    with (
        TestClient(app, base_url="http://127.0.0.1:8000") as client,
        patch.object(mock_providers.llm, "generate", side_effect=[rewrite, "Local answer"]),
        patch.object(retrieval, "retrieve", return_value=[]) as retrieve,
    ):
        result = _chat(client, query="SyntheticUser MRN-1234567", search_web=True, stream=stream)
        retrieve.assert_not_awaited()
        assert result["search_keywords"] == []
        assert result["citations"] == []
        assert "Web search skipped" in str(result["capability_warnings"])
        assert "SyntheticUser" not in str(result)
