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

[Quick start](#quick-start) · [Using the app](#using-the-app) · [Models](#models-and-execution) · [Privacy](#privacy-and-history) · [API](#api-reference) · [Testing](#testing) · [Troubleshooting](#troubleshooting)

</div>

**`main-alt`** is the active FastAPI implementation. The original Flask project continues separately on [`main`](https://github.com/aka-0x4C3DD/mastersDegree-finalProject/tree/main). Use the instructions for the branch you checked out.

> [!WARNING]
> **Education and research only.** Use synthetic examples and keep patient data out. ClinicalGPT has no clinical clearance. Never rely on it for diagnosis, dosing, treatment or emergency decisions. Read the [clinical safety guide](docs/clinical-safety.md) before use.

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

### Architecture at a glance

```mermaid
flowchart LR
    UI["Browser UI (self-hosted vendor + DOMPurify)"] -->|HTTP / SSE| API["FastAPI /api/v1/*"]
    CLIENT["API client"] -->|HTTP / SSE| API
    API --> MW["Security middleware (Host/Origin, OIDC/RBAC/CSRF, CSP, rate limit)"]
    MW --> SVC["Services (chat, documents, terms, safety)"]
    SVC --> EGRESS["SafeEgressClient (PubMed, Europe PMC, MedlinePlus)"]
    SVC --> VDB["Embedded LanceDB"]
    SVC --> REG["Provider registry (mock, local_openai, local_transformers, hf_router, hf_endpoint)"]
```

See [docs/architecture.md](docs/architecture.md) for full component contracts, upload checks and retrieval flow.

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
uv run --no-sync mypy src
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
- [Deployment modes](docs/deployment-modes.md) — Modes A/B/C, model profiles, OIDC setup and hardened containers
- [Security model](docs/security-model.md) — threat posture, cryptography, CSP, egress controls and Trivy baseline
- [Clinical safety](docs/clinical-safety.md) — intended use, red-flag handling, citation checks and OCR verification warnings
- [Original project presentation shortcut](mastersDegree-finalYearProject.pptx.url)

**Dual licensing:** original project material prior to the `main-alt` modernization is dedicated under **CC0-1.0 Universal** ([`LICENSE`](LICENSE)). Newly developed `main-alt` application code, tests, scripts and CI workflows are licensed under **Apache-2.0** ([`LICENSE-APACHE`](LICENSE-APACHE)). Third-party notices and Google HAI-DEF Section 3.2 pass-through terms are listed in [`NOTICE`](NOTICE) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
