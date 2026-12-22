"""Offline coverage for the Flask application and its shared inference path."""

import io
import logging
from pathlib import Path
from unittest.mock import Mock

import pytest
from flask import Flask

from server.api.query import register_query_routes
from utils.web_scraper import core
from utils.web_scraper.providers import pubmed


@pytest.fixture
def manager():
    return Mock(
        model_path="local-model", model=object(), spec=["model", "model_path", "generate_response"]
    )


@pytest.fixture
def client(manager):
    app = Flask(__name__)
    register_query_routes(app, manager, {"main_device": "cpu"})
    return app.test_client()


@pytest.fixture
def search(monkeypatch):
    lookup = Mock(return_value=[])
    monkeypatch.setattr(core, "search_medical_sites", lookup)
    return lookup


def test_search_requires_explicit_boolean_and_starts_off(client, manager, search, caplog):
    caplog.set_level(logging.INFO)
    manager.generate_response.return_value = "Answer"
    for extra in ({}, {"search_web": False}):
        response = client.post("/api/query", json={"query": "PrivateMarker", **extra})
        assert response.status_code == 200
        assert response.json["web_results"] == []
    for invalid in ("false", 1, None):
        response = client.post("/api/query", json={"query": "PrivateMarker", "search_web": invalid})
        assert response.status_code == 400
    search.assert_not_called()
    assert manager.generate_response.call_count == 2
    assert "PrivateMarker" not in caplog.text
    html = (Path(__file__).parents[1] / "server/static/index.html").read_text()
    checkbox = next(line for line in html.splitlines() if 'id="web-search-check"' in line)
    assert "checked" not in checkbox


@pytest.mark.parametrize("query", ["   ", 42, None])
def test_invalid_query_does_not_reach_model_or_search(client, manager, search, query):
    assert client.post("/api/query", json={"query": query, "search_web": True}).status_code == 400
    manager.generate_response.assert_not_called()
    search.assert_not_called()


@pytest.mark.parametrize("rewrite", [RuntimeError("unavailable"), "", "PrivateMarker", "asthma"])
def test_search_never_falls_back_to_original_text(client, manager, search, rewrite):
    manager.generate_response.side_effect = [rewrite, "Local answer"]
    response = client.post(
        "/api/query", json={"query": "PrivateMarker diabetes", "search_web": True}
    )
    search.assert_not_called()
    assert response.status_code == 200
    assert response.json["response"] == "Local answer"
    assert response.json["web_results"] == []


def test_search_only_uses_grounded_vocabulary(client, manager, search, caplog):
    caplog.set_level(logging.INFO)
    manager.generate_response.side_effect = ["Diabetes, diabetes, PrivateMarker", "Answer"]
    search.return_value = [
        {"source": "https://www.nih.gov/", "title": "Study", "content": "Excerpt"}
    ]
    response = client.post(
        "/api/query",
        json={
            "query": "PrivateMarker diabetes",
            "search_web": True,
            "search_term": "PrivateMarker",
        },
    )
    assert response.status_code == 200
    assert response.json["response"] == "Answer"
    assert search.call_args.args == ("diabetes",)
    assert "Excerpt" in manager.generate_response.call_args.args[0]
    assert "PrivateMarker" not in caplog.text


def test_pubmed_uses_configured_timeout_and_extracts_numeric_article_link(monkeypatch):
    monkeypatch.setattr(
        pubmed,
        "get_search_settings",
        lambda: {"max_results": 2, "timeout_seconds": 3, "enable_detailed_content": False},
    )
    html = """
        <article class="full-docsum"><div class="docsum-content">
            <a class="docsum-title" href="/12345/">Example study</a>
            <div class="full-view-snippet">Study snippet</div>
        </div></article>
    """
    fetch = Mock(return_value=Mock(status_code=200, text=html))
    monkeypatch.setattr(pubmed.requests, "get", fetch)
    articles = pubmed.search_pubmed("blood pressure")
    assert fetch.call_args.kwargs["timeout"] == 3
    assert articles == [
        {
            "title": "Example study",
            "source": "https://pubmed.ncbi.nlm.nih.gov/12345/",
            "content": "Study snippet",
        }
    ]


@pytest.mark.parametrize(
    "extension,content",
    [
        ("txt", b"Diabetes and insulin."),
        ("csv", b"test,value\nA,1\n"),
        ("json", b'{"test": "value"}'),
    ],
)
def test_file_routes_share_model_manager(manager, extension, content):
    from server.api import register_routes

    app = Flask(__name__)
    register_routes(app, manager, {"main_device": "cpu"})
    manager.generate_response.side_effect = ["Summary", "Insulin, invented"]
    response = app.test_client().post(
        "/api/process-file", data={"file": (io.BytesIO(content), "example." + extension)}
    )
    assert response.status_code == 200
    assert response.json["response"] == "Summary"
    if extension == "txt":
        assert response.json["medical_terms_detected"] == ["diabetes", "insulin"]


def test_term_extraction_is_grounded_and_retains_local_fallback(manager):
    from server.api import register_routes

    app = Flask(__name__)
    register_routes(app, manager, {"main_device": "cpu"})
    client = app.test_client()
    manager.generate_response.side_effect = ["Metformin, METFORMIN, invented", RuntimeError()]
    for expected in (["diabetes", "metformin"], ["diabetes"]):
        response = client.post("/api/detect-medical-terms", json={"text": "Diabetes and Metformin"})
        assert response.status_code == 200
        assert response.json["medical_terms"] == expected
    assert client.post("/api/detect-medical-terms", json={"text": "  "}).status_code == 400


def test_local_generation_decodes_only_generated_tokens(caplog):
    torch = pytest.importorskip("torch")
    from server.model_management.inference import InferenceEngine

    tokenizer = Mock(return_value={"input_ids": torch.tensor([[1, 2, 3]])})
    tokenizer.decode.return_value = "PrivateMarker"
    model = Mock()
    model.generate.return_value = torch.tensor([[1, 2, 3, 4, 5]])
    engine = InferenceEngine(model, tokenizer, {"main_device": "cpu"})
    caplog.set_level(logging.INFO)
    assert engine.generate_response("User: Assistant: sample\nAssistant:") == "PrivateMarker"
    assert tokenizer.decode.call_args.args[0].tolist() == [4, 5]
    assert "PrivateMarker" not in caplog.text


def test_file_dispatch_uses_same_manager_for_image_and_pdf(manager, monkeypatch):
    from PIL import Image
    from PyPDF2 import PdfWriter

    from server.api import register_routes
    from utils.file_processor import image_processor, pdf_processor

    monkeypatch.setattr(image_processor, "HAS_PYTESSERACT", False)
    monkeypatch.setattr(pdf_processor, "HAS_TABULA", False)
    monkeypatch.setattr(pdf_processor, "HAS_PDF2IMAGE", False)
    app = Flask(__name__)
    register_routes(app, manager, {"main_device": "cpu"})
    client = app.test_client()
    manager.generate_response.return_value = "Summary"
    image = io.BytesIO()
    Image.new("RGB", (32, 32)).save(image, format="PNG")
    pdf = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=80, height=80)
    writer.write(pdf)
    for name, data, kind in [("test.png", image, "image"), ("test.pdf", pdf, "pdf")]:
        data.seek(0)
        response = client.post("/api/process-file", data={"file": (data, name)})
        assert response.status_code == 200
        assert response.json["file_type"] == kind
        assert response.json["response"] == "Summary"
    assert manager.generate_response.call_count == 2


def test_detailed_content_requires_configured_https_host(monkeypatch):
    from utils.web_scraper import content_extractor

    fetch = Mock(return_value=Mock(status_code=200, text="<article><p>Example</p></article>"))
    monkeypatch.setattr(content_extractor.requests, "get", fetch)
    monkeypatch.setattr(content_extractor.time, "sleep", lambda _: None)
    for url in (
        "https://unlisted.example.org/",
        "https://www.nih.gov.example.org/",
        "http://www.nih.gov/",
    ):
        assert content_extractor.get_detailed_content(url) is None
    fetch.assert_not_called()
    assert content_extractor.get_detailed_content("https://www.nih.gov/example") == "Example"
    assert fetch.call_args.kwargs["allow_redirects"] is False


def test_search_ignores_untrusted_results_and_preserves_pubmed(monkeypatch):
    def provider(_query):
        return [
            {"source": "https://unknown.example.org/", "content": "Untrusted content"},
            {"source": "https://pubmed.ncbi.nlm.nih.gov/5678/", "content": "Reviewed"},
        ]

    monkeypatch.setattr(core, "SEARCH_PROVIDERS", [provider])
    assert [x["content"] for x in core.search_medical_sites("anemia")] == ["Reviewed"]
