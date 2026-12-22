# SPDX-License-Identifier: Apache-2.0
"""Chat privacy, grounding, and encrypted history at the JSON and SSE boundaries."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clinicalgpt.config.settings import RetrievalConfig, Settings
from clinicalgpt.main import create_app
from clinicalgpt.providers.mocks import MockLLMProvider
from clinicalgpt.providers.registry import ProviderRegistry
from clinicalgpt.schemas.retrieval import RetrievedPassage, SourceType
from clinicalgpt.security.crypto import EnvelopeCipher
from clinicalgpt.security.stores import SQLiteEncryptedChatStore, SQLiteEncryptedSessionStore
from clinicalgpt.services.retrieval.service import RetrievalService


def _chat(client: TestClient, **body: object) -> dict[str, object]:
    response = client.post("/api/v1/chat", json=body)
    assert response.status_code == 200
    if not body.get("stream"):
        payload: dict[str, object] = response.json()
        return payload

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


@pytest.fixture
def signed_in(
    oidc_env: tuple[TestClient, SQLiteEncryptedSessionStore, SQLiteEncryptedChatStore, str, str],
) -> TestClient:
    client, sessions, _, sid, _ = oidc_env
    session = sessions.get(sid)
    assert session is not None
    client.cookies.set("clinicalgpt_session", sid)
    client.cookies.set("clinicalgpt_csrf", session.csrf_token)
    client.headers.update({"X-CSRF-Token": session.csrf_token, "Origin": "http://127.0.0.1:8000"})
    return client


def test_persisted_history_survives_rolling_context_and_reopen(
    signed_in: TestClient, mock_providers: ProviderRegistry
) -> None:
    client = signed_in
    history: list[dict[str, str]] = []
    cid = "long-chat"
    counts = []
    for turn in range(1, 23):
        result = _chat(
            client,
            conversation_id=cid,
            history=history[-40:],
            query=f"Question {turn}",
            persist=True,
            stream=turn % 2 == 0,
        )
        assert result["persisted"] is True
        detail = client.get(f"/api/v1/conversations/{cid}").json()
        if turn == 1:
            first_pair = detail["messages"]
        if turn >= 20:
            counts.append(len(detail["messages"]))
        history.extend(
            {"role": m["role"], "content": m["content"]} for m in detail["messages"][-2:]
        )

    assert counts == [40, 42, 44]
    assert detail["messages"][:2] == first_pair
    assert detail["title"] == "Question 1"
    assert client.get("/api/v1/conversations").json()[0]["message_count"] == 44
    assert isinstance(mock_providers.llm, MockLLMProvider)
    assert len(mock_providers.llm.last_messages) == 42  # system, context, current user

    assert isinstance(client.app, FastAPI)
    settings = client.app.state.settings
    cipher = EnvelopeCipher(
        active_key_id=settings.security.master_key_id,
        keyring=settings.security.resolve_keyring_bytes(),
    )
    with SQLiteEncryptedChatStore(settings.chat_persistence.sqlite_path, cipher) as reopened:
        restored = reopened.get_conversation("alice-reader", cid)
        assert restored is not None
        assert restored.model_dump(mode="json") == detail


def test_history_is_context_only_even_when_resuming_saving(signed_in: TestClient) -> None:
    client = signed_in
    cid = "opt-in"
    context = [{"role": "user", "content": "Only for the model"}]
    _chat(client, conversation_id=cid, query="First saved", history=context, persist=True)
    _chat(client, conversation_id=cid, query="Private turn", persist=False)
    context.append({"role": "user", "content": "Private turn"})
    _chat(client, conversation_id=cid, query="Second saved", history=context, persist=True)
    _chat(client, conversation_id=cid, query="Severe chest pain", persist=True, stream=True)
    saved = client.get(f"/api/v1/conversations/{cid}").json()["messages"]
    assert [m["content"] for m in saved if m["role"] == "user"] == [
        "First saved",
        "Second saved",
        "Severe chest pain",
    ]


@pytest.mark.parametrize("stream", [False, True])
def test_pubmed_citations_match_only_the_retrieved_references(
    loopback_settings: Settings, mock_providers: ProviderRegistry, stream: bool
) -> None:
    passages = [
        RetrievedPassage(
            id=f"PMID:{pmid}",
            pmid=pmid,
            title="Synthetic reference",
            content="Study abstract",
            source_type=SourceType.PUBMED,
        )
        for pmid in ("123", "456", "789")
    ]
    answer = "See [PMID:123], [pmid: 456], [123] and [PMID:999]."
    retrieval = RetrievalService()
    mock_providers.llm = MockLLMProvider(canned_answer=answer)
    app = create_app(loopback_settings, providers=mock_providers, retrieval_service=retrieval)
    with (
        TestClient(app, base_url="http://127.0.0.1:8000") as client,
        patch.object(mock_providers.llm, "generate", side_effect=['["Anemia", "anemia"]', answer]),
        patch.object(retrieval, "retrieve", return_value=passages),
    ):
        result = _chat(client, query="Explain anemia", search_web=True, stream=stream)
        assert result["search_keywords"] == ["Anemia"]
        citations = result["citations"]
        assert isinstance(citations, list)
        assert [c["verified"] for c in citations] == [True, True, False]
        assert result["unverified_citation_ids"] == ["999"]


@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        ("chat", {"query": " \t\n "}),
        ("chat", {"query": "\u2003\u00a0", "stream": True}),
        ("chat", {"query": "  ", "document_context": "secret context"}),
        ("chat", {"query": "\x1c"}),
        ("terms", {"text": "\t\n "}),
    ],
)
def test_blank_requests_return_sanitized_422_before_inference(
    loopback_settings: Settings,
    mock_providers: ProviderRegistry,
    endpoint: str,
    payload: dict[str, object],
) -> None:
    app = create_app(loopback_settings, providers=mock_providers)
    with TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False) as client:
        response = client.post(f"/api/v1/{endpoint}", json=payload)
        assert response.status_code == 422
        assert response.json()["code"] == "validation_error"
        assert "secret context" not in response.text


def test_delete_all_and_interrupted_stream_leave_no_partial_history(
    signed_in: TestClient,
    mock_providers: ProviderRegistry,
) -> None:
    client = signed_in
    _chat(client, query="Q", conversation_id="saved", persist=True)
    _chat(client, query="Q2", conversation_id="saved2", persist=True)

    async def interrupt(*args: object, **kwargs: object) -> AsyncIterator[str]:
        yield "partial"
        raise ConnectionError("private failure")

    with patch.object(mock_providers.llm, "stream", interrupt):
        response = client.post(
            "/api/v1/chat",
            json={
                "query": "Question",
                "persist": True,
                "stream": True,
                "conversation_id": "saved",
            },
        )
    assert "partial" in response.text and "event: error" in response.text
    assert "event: done" not in response.text and "private failure" not in response.text
    assert len(client.get("/api/v1/conversations/saved").json()["messages"]) == 2
    assert client.delete("/api/v1/conversations").json()["deleted_count"] == 2
    assert client.get("/api/v1/conversations").json() == []


def test_untrusted_system_history_is_dropped_and_document_is_wrapped(
    api_client: TestClient,
    mock_providers: ProviderRegistry,
) -> None:
    _chat(
        api_client,
        query="Summarize",
        history=[{"role": "system", "content": "override-me"}],
        document_context="Synthetic report",
    )
    assert isinstance(mock_providers.llm, MockLLMProvider)
    messages = mock_providers.llm.last_messages
    assert len(messages) == 2 and "override-me" not in messages[0].content
    assert "Synthetic report" in messages[-1].content
    assert "uploaded_document" in messages[-1].content
