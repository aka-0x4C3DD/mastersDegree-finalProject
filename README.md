<div align="center">

# ClinicalGPT Medical Assistant

**Explore medical questions, inspect synthetic documents and trace citations to their sources.**

[![Python 3.15](https://img.shields.io/badge/python-3.15-3776AB.svg)](.python-version)
[![FastAPI](https://img.shields.io/badge/FastAPI-API-009688.svg)](src/clinicalgpt/api)
[![uv](https://img.shields.io/badge/uv-locked-DE5FE9.svg)](uv.lock)
[![Model profiles](https://img.shields.io/badge/Hugging%20Face-models-FFD21E.svg)](models.toml)
[![CC0 and Apache 2.0](https://img.shields.io/badge/license-CC0%20%2F%20Apache%202.0-blue.svg)](NOTICE)

[![CI on main-alt](https://github.com/aka-0x4C3DD/mastersDegree-finalProject/actions/workflows/ci.yml/badge.svg?branch=main-alt&event=push)](https://github.com/aka-0x4C3DD/mastersDegree-finalProject/actions/workflows/ci.yml?query=branch%3Amain-alt)
[![Container on main-alt](https://github.com/aka-0x4C3DD/mastersDegree-finalProject/actions/workflows/container.yml/badge.svg?branch=main-alt&event=push)](https://github.com/aka-0x4C3DD/mastersDegree-finalProject/actions/workflows/container.yml?query=branch%3Amain-alt)
[![Security on main-alt](https://github.com/aka-0x4C3DD/mastersDegree-finalProject/actions/workflows/security.yml/badge.svg?branch=main-alt&event=push)](https://github.com/aka-0x4C3DD/mastersDegree-finalProject/actions/workflows/security.yml?query=branch%3Amain-alt)

[Showcase](#showcase-and-live-demo) · [Quick start](#quick-start) · [Using the app](#using-the-app) · [Architecture](#system-architecture) · [Models](#models-and-execution) · [Privacy](#privacy-and-history) · [API](#api-reference) · [Testing](#testing) · [Troubleshooting](#troubleshooting)

</div>

**`main-alt`** is the active FastAPI implementation. The original Flask project continues separately on [`main`](https://github.com/aka-0x4C3DD/mastersDegree-finalProject/tree/main). Use the instructions for the branch you checked out.

> [!WARNING]
> **Education and research only.** Use synthetic examples and keep patient data out. ClinicalGPT has no clinical clearance. Never rely on it for diagnosis, dosing, treatment or emergency decisions. Read the [clinical safety guide](docs/clinical-safety.md) before use.

## Showcase and live demo

ClinicalGPT provides a zero-cost (`₹0`) dual-layer showcase deployed from `main-alt`:

- **Layer 1 — Public GitHub Pages Showcase (No Auth):** Explore synthetic clinical cases, recorded `local_8_16gb_haidef` / `remote_hf_router` / `mock` outputs, document/OCR pipeline demos, an in-memory-only synthetic file inspector, and security boundary diagrams at **[aka-0x4c3dd.github.io/mastersDegree-finalProject](https://aka-0x4c3dd.github.io/mastersDegree-finalProject/)** (built from [`showcase/`](showcase/index.html) via [`.github/workflows/pages.yml`](.github/workflows/pages.yml)).
- **Layer 2 — Hugging Face Space Backend (`OIDC` + `hf_router` + `mock` Fallback):** Hardened free-tier (`cpu-basic`, 48h sleep) Docker Space enforcing `CLINICALGPT_AUTH_MODE=oidc`, `CLINICALGPT_SHOWCASE_MODE=true` (no persistence, uploads disabled by default, eager PHI-marker rejection, 20 RPM limit, 512-token cap), non-PHI `hf_router` inference, and clearly labelled `mock` fallback via [`.github/workflows/deploy-hf-space.yml`](.github/workflows/deploy-hf-space.yml).

Read the [showcase deployment guide](docs/showcase-deployment.md) for Auth0 free-tier OIDC setup, required GitHub Actions secrets/variables, and guardrail details.

## Quick start

Try the browser interface and API with deterministic replies. This demo needs [Git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/getting-started/installation/). It runs on CPU without a model download, account or API key. The first dependency sync needs internet access.

```bash
git clone --branch main-alt --single-branch https://github.com/aka-0x4C3DD/mastersDegree-finalProject.git ClinicalGPT
cd ClinicalGPT
uv sync --frozen
CLINICALGPT_EXECUTION_MODE=mock uv run --no-sync clinicalgpt serve
```

Open [127.0.0.1:8000](http://127.0.0.1:8000). Look for **Ready** and **mock** in the sidebar, then select a sample prompt and send it. The demo exercises streaming, uploads and the interface with simulated model output. It makes no medical API calls. Press `Ctrl+C` in the terminal to stop the server.

Already on `main-alt`? Run the last two commands from the repository root. The examples use a POSIX shell. [`.python-version`](.python-version) selects Python 3.15 for development and CI. The package supports Python 3.12 through 3.15.

![ClinicalGPT in mock mode showing the ephemeral session notice, sample questions, file attachment button and search switch in the off position](docs/clinicalgpt.png)

## Using the app

| Try this | What to look for |
| --- | --- |
| **Ask a question** | Type `What is a red blood cell?` and press Enter. The reply streams into the chat. Use Shift+Enter for a new line. |
| **Attach a document** | Save `Study code ALPHA-47` in a text file and use the paperclip. Inspect the extracted text and the attachment bar. Detach it to stop including that text in new requests. |
| **Inspect a citation** | With [real inference](#connect-a-local-server), turn on **Search official medical APIs** and ask a general question. Open the returned source and check the passage against the answer. |
| **Start over** | Select **New Chat** to reset the conversation and attachment. Reloading clears an unsaved chat. Saved conversations have separate deletion controls. |

A verified citation means the identifier in the answer matched a retrieved passage or PubMed ID. You still need to assess the source and the claim. Search may return no citations.

### Document support

| Input | How it is processed |
| --- | --- |
| TXT, CSV, JSON | Built-in parsers for UTF-8 text, rows and structured data. |
| PDF | PDFium reads the text layer first. Pages with insufficient text need OCR. |
| PNG, JPG, JPEG | Local Granite Docling OCR with a compatible profile and the `local-torch` extra. Check extracted numbers against the image. |
| DOCX, PPTX, XLSX | Optional Docling conversion through the API after `uv sync --frozen --extra office`. The browser file picker supports the first three rows. |

Default limits include **10 MiB per file**, **20 PDF pages** and **25 million pixels per image**. The browser sends up to 20,000 characters of attached text with a chat request. TIFF uploads are rejected. See the [upload checks](src/clinicalgpt/security/uploads.py) and [parsers](src/clinicalgpt/services/parsers).

## System architecture

### Component architecture

```mermaid
flowchart TB
    subgraph Client["Client Layer"]
        UI["Web Interface (Self-Hosted Bootstrap, Marked, DOMPurify)"]
        APIC["API Clients"]
    end

    subgraph Edge["Edge & Security Middleware"]
        MW["HTTP Guard (Host/Origin Allowlist, CSP, No-Store, Rate Limit)"]
        AUTH["Auth & RBAC (local_loopback | OIDC PKCE S256 + CSRF)"]
    end

    subgraph Routers["FastAPI /api/v1/* Endpoints"]
        HE["Health (/health/live, /ready, /info, /capabilities)"]
        AE["Auth (/auth/me, /login, /callback, /logout)"]
        CE["Chat & History (/chat, /conversations*)"]
        DE["Document Analysis (/documents)"]
        TE["Medical Terms (/terms)"]
    end

    subgraph Services["Core Domain Services"]
        CS["Chat Service (Context Window, Prompt Framing, SSE)"]
        DS["Document Service (Upload Gate, Parsers, OCR Routing)"]
        TS["Term Service (BioNER + LLM Fallback)"]
        RS["Retrieval Service (Keyword Rewrite, Embed, Rerank)"]
        SAFE["Clinical Safety & Nonce Prompt Guard"]
    end

    subgraph Ingestion["Document & Image Pipeline"]
        UP["Upload Gate (Magic Bytes, 10 MiB, 25 MP, Reject TIFF)"]
        TXT["Built-In Parsers (TXT, CSV, Depth-Bounded JSON)"]
        PDF["PDFium Fast Path (pypdfium2 Text Layer, <= 20 Pages)"]
        OFF["Optional Office Converter (Docling DOCX, PPTX, XLSX)"]
    end

    subgraph Providers["Model Provider Registry (SHA-Pinned safetensors in models.toml)"]
        REG["Provider Registry"]
        subgraph Modes["Execution Backends"]
            MB1["Mode B Default: local_openai (llama-server / vLLM / SGLang)"]
            MB2["Mode B Embedded: local_transformers (CUDA / ROCm / MPS / CPU)"]
            MA["Mode A Opt-In: hf_router (HF Inference Providers)"]
            MC["Mode C Dedicated: hf_endpoint (Private HF Endpoint)"]
            MK["Mock Mode: Deterministic Offline & CI Providers"]
        end
        subgraph Roles["Specialist Model Roles"]
            LLM["Chat LLM (MedGemma 2 / Qwen3.5)"]
            OCR["Document VLM OCR (Granite Docling v2)"]
            VIS["Medical Vision (MedSigLIP 448)"]
            NER["Biomedical NER (OpenMed / Biomedical NER)"]
            EMB["Embeddings & Reranker (Qwen3-Embedding / MedCPT + BGE)"]
        end
    end

    subgraph Data["External Medical APIs & Local Storage"]
        EGRESS["SafeEgressClient (HTTPS 443 Allowlist + DNS IP Pinning)"]
        subgraph Sources["Official Medical Sources (Off by Default)"]
            PM["NCBI PubMed E-utilities"]
            EPMC["Europe PMC REST API"]
            MLP["NIH MedlinePlus Connect & Search"]
        end
        VDB["Embedded LanceDB Vector Store"]
        STORE["SessionStore & Opt-In AES-256-GCM SQLite ChatStore"]
    end

    UI -->|HTTP / SSE| MW
    APIC -->|HTTP / SSE| MW
    MW --> AUTH
    AUTH --> HE & AE & CE & DE & TE

    AE --> STORE
    CE --> CS
    CE --> STORE
    DE --> DS
    TE --> TS

    CS --> SAFE
    CS --> RS
    CS --> REG
    CS --> STORE

    DS --> UP
    UP --> TXT & PDF & OFF
    DS --> SAFE
    DS --> REG
    TS --> REG

    RS --> EGRESS
    EGRESS --> PM & EPMC & MLP
    RS --> VDB
    RS --> REG

    REG --> MB1 & MB2 & MA & MC & MK
    MB1 & MB2 & MA & MC & MK --> LLM & OCR & VIS & NER & EMB
```

### Request and document lifecycle

```mermaid
sequenceDiagram
    actor User
    participant WebUI as Web Interface
    participant Edge as Security & Auth Middleware
    participant API as FastAPI /api/v1/*
    participant ChatSvc as Chat & Safety Service
    participant DocSvc as Document Service
    participant RetSvc as Retrieval & LanceDB
    participant Egress as SafeEgressClient
    participant MedAPIs as PubMed / Europe PMC / MedlinePlus
    participant Registry as Model Provider Registry
    participant Store as Encrypted ChatStore

    User->>WebUI: Enter medical query (optional attachment, search_web, persist)
    WebUI->>Edge: POST /api/v1/chat (SSE stream=true)
    Edge->>API: Verify Host/Origin, rate limit, session/RBAC (reader+), CSRF
    API->>ChatSvc: Validate non-blank query & cap context at 40 messages
    ChatSvc->>ChatSvc: Detect emergency red flags & wrap untrusted context with nonce tags

    alt search_web enabled
        ChatSvc->>Registry: Generate de-identified medical search keywords
        alt Keywords pass identifier checks
            ChatSvc->>RetSvc: Retrieve evidence for validated keywords
            RetSvc->>Egress: HTTPS 443 allowlisted request with pinned IP
            Egress->>MedAPIs: Query PubMed, Europe PMC & MedlinePlus
            MedAPIs-->>RetSvc: Passages & canonical IDs (PMID, PMC, MLP)
            RetSvc->>Registry: Embed & rerank passages alongside LanceDB
            RetSvc-->>ChatSvc: Ranked passages wrapped as untrusted reference data
        else Keyword validation fails
            ChatSvc->>ChatSvc: Skip outbound retrieval & record warning (no raw-query fallback)
        end
    else search_web disabled (default)
        Note over ChatSvc,Egress: Zero keyword generation or outbound medical API calls
    end

    ChatSvc->>Registry: Stream completion (mock | local_openai | local_transformers | hf_router | hf_endpoint)
    loop Token chunks
        Registry-->>ChatSvc: Next text delta
        ChatSvc-->>WebUI: SSE event: delta
    end

    ChatSvc->>ChatSvc: Verify cited IDs against retrieved sources & build SafetyBanner
    opt OIDC persistence enabled AND persist=true
        ChatSvc->>Store: Atomically append encrypted turn (AES-256-GCM + HKDF-SHA256)
    end
    ChatSvc-->>WebUI: SSE events: citations, safety, done
    WebUI->>WebUI: Sanitize Markdown (Marked + DOMPurify) & highlight terms (/api/v1/terms)
    WebUI-->>User: Render answer, verified citations & safety notices

    rect rgba(0, 150, 136, 0.10)
        Note over User,Registry: Document & Image Upload Flow (POST /api/v1/documents)
        User->>WebUI: Select supported file (TXT, CSV, JSON, PDF, PNG, JPEG)
        WebUI->>Edge: POST /api/v1/documents (multipart/form-data)
        Edge->>API: Verify uploader+ role, CSRF & rate limit
        API->>DocSvc: Check magic bytes, 10 MiB size & 25 MP pixel limits (reject TIFF)
        alt PDF document
            DocSvc->>DocSvc: Extract text layer via pypdfium2 (up to 20 pages)
            opt Scanned or low-text page (< 40 chars)
                DocSvc->>Registry: Render capped-DPI PNG & run Granite Docling VLM OCR
            end
        else PNG or JPEG image
            DocSvc->>Registry: Run Granite Docling VLM OCR & optional MedSigLIP modality check
        else TXT, CSV, JSON (or optional Docling Office)
            DocSvc->>DocSvc: Parse structured text, rows, depth-bounded JSON or Office file
        end
        DocSvc->>Registry: Extract BioNER entities & chunk text
        Registry-->>DocSvc: Entities, OCR text & warnings
        DocSvc-->>WebUI: DocumentAnalysisResponse + OCR numeric verification banner
        WebUI-->>User: Display attachment bar (up to 20,000 chars kept in tab memory only)
    end
```

See [docs/architecture.md](docs/architecture.md) for package responsibilities, upload bounds and API schemas.

## Models and execution

### Connect a local server

The default mode expects a **separately running OpenAI-compatible server**. Start one such as `llama-server` or vLLM with the model ID for the selected profile. For the ungated profile below, serve `Qwen/Qwen3.5-9B` at `http://127.0.0.1:8080/v1`. Run these commands from the repository root in a new terminal.

```bash
export CLINICALGPT_EXECUTION_MODE=local_openai
export CLINICALGPT_MODEL_PROFILE=local_8_16gb_apache
export CLINICALGPT_LOCAL_OPENAI_BASE_URL=http://127.0.0.1:8080/v1
uv run --no-sync clinicalgpt doctor
uv run --no-sync clinicalgpt smoke
uv run --no-sync clinicalgpt serve
```

`doctor` validates the selected manifest and reports optional dependencies and endpoint reachability. `smoke` requests a short answer. Look for `llm_ready: True` and a positive `reply_chars` count. An HTTP response from `/models` alone cannot establish that generation works.

### Choose a runtime

| `CLINICALGPT_EXECUTION_MODE` | Where generation runs | What to configure |
| --- | --- | --- |
| `mock` | Inside the app with fixed providers | Demo and offline tests |
| `local_openai` · B, default | Your model server | Base URL, model ID and optional API key |
| `local_transformers` · B | In the app process | `uv sync --frozen --extra local-torch`, compatible hardware and model access |
| `hf_router` · A | Hugging Face Inference Providers | `remote_hf_router` profile and an inference token |
| `hf_endpoint` · C | Configured Hugging Face endpoint | `CLINICALGPT_HF_ENDPOINT_URL`, matching profile and token |

### Choose a profile

| `CLINICALGPT_MODEL_PROFILE` | Primary chat model | Intended use |
| --- | --- | --- |
| `local_8_16gb_haidef` · default | MedGemma 2 E4B | Gated HAI-DEF models, including MedSigLIP |
| `local_8_16gb_apache` | Qwen3.5 9B | Ungated local models |
| `local_cpu_4b` | MedGemma 1.5 4B | CPU or lower VRAM, with MedCPT retrieval |
| `local_24gb` | MedGemma 2 26B A4B | Larger GPU, with Granite Docling v2 2B |
| `remote_hf_router` | Qwen3.5 9B via DeepInfra | Hosted inference, no local OCR entry |

Hardware labels are planning estimates. Context size, precision and loaded auxiliary models affect memory use. Accept the applicable model terms and set `HF_TOKEN` before downloading gated weights. The [manifest](models.toml) pins revisions for in-process loading, requires `safetensors` and disables remote code. The operator of an external server controls its weights and logging.

Read the [deployment guide](docs/deployment-modes.md) for model access, remote providers, OIDC and containers.

### Run with Docker Compose

The container image builds on `python:3.15-slim-trixie` and runs on digest-pinned `cgr.dev/chainguard/python` (nonroot UID/GID `65532:65532`, `read_only: true` root filesystem, `cap_drop: ["ALL"]`, `no-new-privileges:true`, loopback port `127.0.0.1:8000`).

Because Docker NAT requires binding `0.0.0.0` inside the container, `docker-compose.yml` fails closed unless `CLINICALGPT_AUTH_MODE=oidc` is configured. Copy `.env.example` to `.env`, set `CLINICALGPT_OIDC_ISSUER_URL`, `CLINICALGPT_OIDC_CLIENT_ID` and `CLINICALGPT_OIDC_REDIRECT_URI` (plus `HF_TOKEN` if needed), and pre-populate `./hf_cache` for offline weights:

```bash
docker compose up --build

# Optional local GPU llama-server sidecar on the internal-only llm_internal network:
# Set CLINICALGPT_LOCAL_OPENAI_BASE_URL=http://llama-server:8080/v1 in .env
docker compose --profile local-gpu up --build
```

Ensure mounted host paths for `clinicalgpt_lancedb` (and optional `clinicalgpt_data`) are writable by UID/GID `65532`.

## Packaging, Bootstrap & Distribution

ClinicalGPT separates **production/runtime** ([`pyproject.toml`](pyproject.toml), [`Dockerfile`](Dockerfile)), **development** ([`.devcontainer/`](.devcontainer/devcontainer.json), [`compose.dev.yml`](compose.dev.yml)), **QA/release staging** ([`scripts/package-release.py`](scripts/package-release.py), [`.github/workflows/release-package.yml`](.github/workflows/release-package.yml)), and **sanitized AI agent templates** ([`.agents/templates/`](.agents/templates/README.md)).

- **Single-command bootstrap & uninstall:**

```bash
# Dev environment (locked deps + dev extra, initializes .env if absent, runs doctor + mock smoke)
bash scripts/bootstrap.sh --mode dev --init-env --verify

# Isolated wheel install & safe uninstall (preserves .env, data/, lancedb_data/, HF cache)
bash scripts/bootstrap.sh --mode wheel --prefix .venv-dist --verify
bash scripts/bootstrap.sh --prefix .venv-dist --uninstall
```

- **Local release bundle, CycloneDX 1.5 SBOMs & clean-env wheel smoke:**

```bash
uv run --no-sync python scripts/package-release.py --out-dir dist/release --smoke-wheel
(cd dist/release && sha256sum -c SHA256SUMS)
```

- **Interactive dev container (`compose.dev.yml`):** `docker compose -f compose.dev.yml up -d --build` (or open in VS Code Dev Containers via [`.devcontainer/devcontainer.json`](.devcontainer/devcontainer.json)).

External model weights (including gated Google HAI-DEF checkpoints), `HF_TOKEN`, OIDC IdP credentials, container engines, and GPU drivers are never bundled. See the [packaging and distribution guide](docs/packaging-and-distribution.md) and [AI agent setup guide](docs/ai-agent-setup.md).

## Privacy and history

- **Loopback default and fail-closed networking:** `clinicalgpt serve` binds `127.0.0.1:8000` with `local_loopback` authentication. Non-loopback binds refuse to start unless `CLINICALGPT_AUTH_MODE=oidc` is configured (Authorization Code + PKCE `S256`, JWKS signature verification, `reader` / `uploader` / `admin` RBAC, CSRF tokens and `HttpOnly; Secure; SameSite=Strict` cookies). `CLINICALGPT_DEBUG=true` is rejected on non-loopback hosts.
- **Ephemeral session default:** Chats stay in memory for the current browser tab. Reloading clears unsaved conversations. The frontend writes zero items to `localStorage`, `sessionStorage` or `IndexedDB`.
- **Opt-in encrypted persistence:** Disabled unless both server configuration (`CLINICALGPT_PERSISTENCE_ENABLED=true` with OIDC and a 32-byte base64url `CLINICALGPT_MASTER_KEY`) and the request (`persist=true`) opt in. Saved turns are stored in SQLite using **AES-256-GCM** envelope encryption, **HKDF-SHA256** per-user/record subkeys, AAD binding and optional keyring rotation (`CLINICALGPT_KEYRING_JSON`). The 40-message client window supplies model context only; each opted-in turn appends atomically in SQLite without truncating earlier saved turns. **New Chat** resets only the active view, while `DELETE /api/v1/conversations/{id}` and `DELETE /api/v1/conversations` permanently remove server records.
- **Outbound search and provider boundaries:** `search_web` defaults to `false`. An explicit `search_web=false` skips both keyword generation and outbound retrieval even when `CLINICALGPT_SEARCH_WEB_DEFAULT=true`. If keyword generation fails or triggers identifier validation, retrieval is skipped with a warning rather than falling back to words from the user prompt. Keyword validation is heuristic and cannot guarantee full de-identification, and remote execution modes (`hf_router`, `hf_endpoint`) still send prompts and attached document text to the configured inference provider.
- **PHI-free logs and strict CSP:** Structured JSON logs record `request_id`, route, status and latency without prompts, answers, filenames or OCR text. Bootstrap, Font Awesome, Marked and DOMPurify are self-hosted with SHA-384 verification (`scripts/verify-vendor.py`) under `script-src 'self'`.

Read the [security model](docs/security-model.md) for the full threat model, egress allowlist, cryptography details and container Trivy baseline.

## API reference

All API routes live under `/api/v1/*` and return `Cache-Control: no-store`.

| Method & Path | Purpose |
| :--- | :--- |
| `GET /api/v1/health/live` | Minimal public liveness probe (`{"status": "ok"}`) |
| `GET /api/v1/health/ready` | Provider readiness probe (HTTP `503` when unready) |
| `GET /api/v1/health/info` | Service metadata and version summary (loopback or authenticated) |
| `GET /api/v1/health/capabilities` | Runtime mode, profile, auth mode and role availability (loopback or authenticated) |
| `GET /api/v1/auth/me` | Current principal, roles, CSRF token and persistence availability |
| `GET /api/v1/auth/login` | Start OIDC Authorization Code + PKCE (`S256`) login redirect |
| `GET /api/v1/auth/callback` | Verify state, nonce and JWKS, then issue session cookies |
| `POST /api/v1/auth/logout` | Revoke the active session (CSRF-protected; optional history wipe) |
| `POST /api/v1/chat` | Structured medical Q&A (`stream=false` JSON `ChatResponse`, or `stream=true` SSE events: `meta`, `delta`, `citations`, `safety`, `done`, `error`) |
| `POST /api/v1/documents` | Upload and extract text, tables and chunks from supported documents/images (`uploader` role) |
| `POST /api/v1/terms` | Biomedical NER entity extraction with optional LLM fallback |
| `GET /api/v1/conversations` | List current user's encrypted saved conversations |
| `GET /api/v1/conversations/{id}` | Retrieve one user-scoped encrypted conversation |
| `DELETE /api/v1/conversations/{id}` | Permanently delete one saved conversation (CSRF-protected) |
| `DELETE /api/v1/conversations` | Delete all saved conversations for the current user (CSRF-protected) |

### Example requests

Non-streaming chat request (against `http://127.0.0.1:8000`):

```bash
curl -sS -X POST http://127.0.0.1:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"query":"What is a red blood cell?","search_web":false,"persist":false,"stream":false}'
```

Synthetic text file upload:

```bash
printf 'Synthetic example only. Study code ALPHA-47.\n' > /tmp/study.txt
curl -sS -X POST http://127.0.0.1:8000/api/v1/documents \
  -F "file=@/tmp/study.txt;type=text/plain"
rm -f /tmp/study.txt
```

## Testing

Run the same offline verification suite enforced in CI (100% statement and branch coverage plus desktop/mobile Chromium checks):

```bash
uv sync --frozen --extra dev --extra browser
uv run --no-sync ruff format --check src tests scripts
uv run --no-sync ruff check src tests scripts
uv run --no-sync mypy --strict src scripts tests
uv run --no-sync --env-file .env.example clinicalgpt doctor --no-check-endpoints
uv run --no-sync pytest -m "not live" --cov=clinicalgpt --cov-branch --cov-report=term-missing --cov-fail-under=100
uv run --no-sync python scripts/verify-vendor.py
bash scripts/check-upstream-drift.sh --offline
uv run --no-sync bandit -r src -ll
uv run --no-sync playwright install --with-deps --only-shell chromium
uv run --no-sync python scripts/check-browser.py
```

Opt-in live checks require a running local model server or configured provider credentials:

```bash
uv run --no-sync pytest -m live
uv run --no-sync python scripts/check-browser.py --live-local
```

> [!NOTE]
> `.github/workflows/security.yml` keeps `pip-audit --strict` and `osv-scanner` unsuppressed. The unfixed upstream `pillow 13.0.0` advisory (`CVE-2026-137940` / `GHSA-rr9w-vmjp-9cg9`) remains visible until a patched Pillow release is published. ClinicalGPT rejects TIFF uploads and does not call `PIL.ImageMath`.

## Troubleshooting

| Symptom | Fix |
| :--- | :--- |
| JSON list parse error when loading `.env` with `uv --env-file` | Keep outer single quotes around JSON arrays (for example `'["127.0.0.1","localhost","::1"]'`) as shown in [`.env.example`](.env.example). |
| `doctor` or `/api/v1/health/ready` reports `503` / `local_openai` unreachable | Start your OpenAI-compatible server at `CLINICALGPT_LOCAL_OPENAI_BASE_URL`, or run `CLINICALGPT_EXECUTION_MODE=mock` for offline UI checks. |
| Startup refuses to bind `0.0.0.0` or `docker compose up` exits immediately | Non-loopback binds require `CLINICALGPT_AUTH_MODE=oidc` plus `CLINICALGPT_OIDC_ISSUER_URL`, `CLINICALGPT_OIDC_CLIENT_ID` and `CLINICALGPT_OIDC_REDIRECT_URI`. Ensure `clinicalgpt_lancedb` and `clinicalgpt_data` mounts are writable by UID/GID `65532`. |
| Image or scanned-PDF OCR reports `text_layer_only`, or Office upload is rejected | Install `uv sync --frozen --extra local-torch` for in-process Granite Docling VLM OCR and `uv sync --frozen --extra office` for `.docx`, `.pptx` and `.xlsx` conversion. |
| `401` or `403` when downloading `medgemma-*` or `medsiglip-448` | Accept the Google HAI-DEF terms on Hugging Face and set `HF_TOKEN`, or switch to the ungated `CLINICALGPT_MODEL_PROFILE=local_8_16gb_apache` profile. |

## Documentation and license

- [Architecture](docs/architecture.md) — component flow, package layout, document and retrieval pipeline
- [Showcase deployment](docs/showcase-deployment.md) — Layer 1 GitHub Pages showcase and Layer 2 free-tier Hugging Face Space (`OIDC` + `hf_router` + `mock`)
- [Deployment modes](docs/deployment-modes.md) — Modes A/B/C, model profiles, OIDC setup and hardened containers
- [Packaging and distribution](docs/packaging-and-distribution.md) — layered packaging, single-command bootstrap, wheel/SBOM/checksum staging, update and uninstall
- [AI agent setup](docs/ai-agent-setup.md) — sanitized MCP/skill templates, `.gitar/`/Copilot/Graphify rules and secret-hygiene boundaries
- [Security model](docs/security-model.md) — threat posture, cryptography, CSP, egress controls and Trivy baseline
- [Clinical safety](docs/clinical-safety.md) — intended use, red-flag handling, citation checks and OCR verification warnings
- [Original project presentation shortcut]([mastersDegree-finalYearProject.pptx.url](https://www.slideshare.net/slideshow/mastersdegree-finalyearproject-clinicalgpt/279090128?utm_source=clipboard_share_button&utm_campaign=slideshare_make_sharing_viral_v2&utm_variation=variant&utm_medium=share))

**Dual licensing:** original material prior to the `main-alt` modernization is dedicated under **CC0-1.0 Universal** ([`LICENSE`](LICENSE)). Newly developed `main-alt` application code, tests, scripts, and CI workflows are licensed under **Apache-2.0** ([`LICENSE-APACHE`](LICENSE-APACHE)); third-party notices and Google HAI-DEF Section 3.2 pass-through terms are documented in [`NOTICE`](NOTICE) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

---

<div align="center">

**Made with 🧡 for the clinical AI research community.**

ClinicalGPT (`main-alt`) · [CC0-1.0](LICENSE) & [Apache-2.0](LICENSE-APACHE) · [Notices](NOTICE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

[↑ Back to top](#clinicalgpt-medical-assistant)

</div>
