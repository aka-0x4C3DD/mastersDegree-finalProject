# ClinicalGPT Architecture (`main-alt`)

## 1. Design Principles

- **Clean v1 cutover**: FastAPI + Uvicorn serving strictly `/api/v1/*` with Pydantic v2 validation and async I/O. Legacy Flask routes, `server/`, and `utils/` are retired on `main-alt`.
- **Protocol-driven ML providers**: Services depend on abstract provider interfaces, never directly on `torch`, `transformers`, or `huggingface_hub`.
- **Single Source of Truth (SSOT)**:
  - Python runtime version: [`.python-version`](../.python-version) (`3.15`, validated against `pyproject.toml` `>=3.12,<3.16`, `Dockerfile`, and `README.md` by `scripts/check-upstream-drift.sh`).
  - Model profiles & immutable revisions: [`models.toml`](../models.toml) (validated strictly by `clinicalgpt.config.defaults.load_models_manifest`).
  - Frontend vendor integrity: `src/clinicalgpt/static/vendor/vendor-manifest.json` (verified by `scripts/verify-vendor.py`).
- **Fail-closed security posture**: Loopback default, OIDC required on non-loopback binds, `search_web=false` default, ephemeral in-memory history default, zero pickle weights, and zero `trust_remote_code`.

## 2. High-Level Component Flow

```mermaid
flowchart TB
    subgraph Client["Client (Browser / API)"]
        UI["Static Web UI\n(self-hosted vendor + Marked + DOMPurify)"]
    end

    subgraph Edge["FastAPI Application (src/clinicalgpt/)"]
        MW["Security Middleware\n(Host/Origin, CSP, HSTS, No-Store,\nRate Limit, Request ID)"]
        AUTH["Auth & RBAC\n(local_loopback | OIDC PKCE S256 + CSRF)"]
        API["/api/v1/* Routers\n(health, chat, documents, terms)"]
    end

    subgraph Services["Domain Services"]
        CHAT["Chat Service\n(prompt framing, citations, SSE)"]
        DOC["Document Service\n(pypdfium2, granite-docling-v2-500m,\noptional docling [office])"]
        TERM["Term Service\n(BioNER + optional LLM fallback)"]
        SAFE["Clinical Safety Layer\n(disclaimer, red-flags, citation verify)"]
    end

    subgraph Retrieval["Retrieval & Storage"]
        EGRESS["SafeEgressClient\n(HTTPS allowlist, IP pin, CB, rate limit)"]
        APIS["Official APIs\n(PubMed E-utilities, Europe PMC, MedlinePlus)"]
        VDB["Embedded LanceDB\n(local vector store)"]
        STORE["SessionStore / ChatStore\n(in-memory default | opt-in AES-256-GCM SQLite)"]
    end

    subgraph Providers["Model Provider Registry (models.toml)"]
        MODEB["Mode B (default): local_openai\nllama-server / vLLM / SGLang"]
        MODET["Mode B (optional): local_transformers\n[local-torch] safetensors"]
        MODEA["Mode A (opt-in): hf_router\nnon-PHI only"]
        MODEC["Mode C: hf_endpoint\ndedicated private endpoint"]
    end

    UI --> MW --> AUTH --> API
    API --> CHAT & DOC & TERM
    CHAT --> SAFE
    CHAT --> EGRESS --> APIS
    CHAT --> VDB
    CHAT --> STORE
    CHAT & DOC & TERM --> Providers
    Providers --> MODEB & MODET & MODEA & MODEC
```

## 3. Package Layout (`src/clinicalgpt/`)

| Area | Responsibility |
| :--- | :--- |
| `config/` | Fail-closed Pydantic v2 `Settings` (`CLINICALGPT_*`), flat `.env.example` overrides, `models.toml` schema loader (`defaults.py`) |
| `schemas/` | Strict Pydantic v2 contracts for `auth`, `chat`, `documents`, `medical_terms`, `retrieval`, `health`, `errors`, and `common` (`SafetyBanner`) |
| `security/` | `auth`, `oidc`, `crypto` (AES-256-GCM + HKDF-SHA256), `stores` (`SessionStore`/`ChatStore`), `egress` (SSRF protection), `headers` (CSP/no-store), `rate_limit`, `uploads` (magic bytes & bounds), `prompting`, `clinical_safety`, `logging` (PHI-free JSON) |
| `providers/` | Mode-driven registry and adapters (`local_openai`, optional `local_transformers`, `hf_router`, `hf_endpoint`, `mock`) |
| `services/` | Chat orchestration, document parsing/OCR (`pypdfium2`, `granite-docling-v2-500m`, optional `[office]` `docling`), BioNER, official API connectors, LanceDB RAG |
| `api/` | Versioned FastAPI routers mounted at `/api/v1/*` (`/health/*`, `/auth/*`, `/chat`, `/documents`, `/terms`, `/conversations*`) and dependency injection |
| `static/` | Offline-ready HTML/CSS/JS and self-hosted `vendor/` assets with SHA-384 manifest |
| `cli.py` | Typer CLI (`serve`, `doctor`, `clean`, `smoke`) |

## 4. Document & Retrieval Pipeline

1. **Upload gate (`security/uploads.py`)**: enforces byte cap (`10 MiB` default), sanitized basename, extension allowlist, declared `Content-Type` compatibility, magic bytes (`%PDF-`, PNG, JPEG, UTF-8 text/CSV/JSON, optional Office OOXML ZIP structure), pixel ceiling (`25 MP`), JSON depth cap (`16`), and `0o700`/`0o600` private temporary storage with logged cleanup.
2. **Extraction**: `pypdfium2` + `ibm-granite/granite-docling-v2-500m` handles PDFs and images without Java, Poppler, or Tesseract. Optional extra `[office]` enables `docling` for `.docx`/`.pptx`/`.xlsx`.
3. **Retrieval (off by default)**: when `search_web=true`, de-identified search terms query PubMed E-utilities, Europe PMC, and MedlinePlus via `SafeEgressClient`, ranked via `Qwen/Qwen3-Embedding-0.6B` (or `ncbi/MedCPT`) + `BAAI/bge-reranker-v2-m3` alongside embedded `lancedb`.
4. **Prompt & safety framing**: untrusted document/retrieved text is isolated from system instructions, passed via role-structured chat messages (`system`/`user`/`assistant`), and checked against deterministic emergency red-flag patterns and retrieved citation IDs.

## 5. Key API Contracts

- `GET /api/v1/health/live` — returns `{"status": "ok"}` with zero host disclosure.
- `GET /api/v1/health/ready` — returns provider readiness map (`ready` / `degraded` / `not_ready`); HTTP `503` when unready.
- `GET /api/v1/health/capabilities` — returns version, execution mode, active profile, auth mode, persistence flag, `search_web_default`, `phi_safe_local`, and role availability.
- `POST /api/v1/chat` — accepts strict `ChatRequest` (`query`, optional `conversation_id`, `history`, `search_web`, `persist`, `stream`, `max_tokens`, `temperature`, `document_context`, `document_is_ocr`); returns `ChatResponse` or SSE `StreamEvent` frames (`meta`, `delta`, `citations`, `safety`, `done`, `error`).
- `POST /api/v1/documents` — returns `DocumentAnalysisResponse` with metadata, extracted text, structured tables (`requires_numeric_verification: true`), chunks, modality prediction, medical entities, and `SafetyBanner`.
- `POST /api/v1/terms` — returns `TermsResponse` with character-offset `MedicalEntity` spans.
