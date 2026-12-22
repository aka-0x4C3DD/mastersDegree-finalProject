# ClinicalGPT (`main-alt`)

[![Python 3.15](https://img.shields.io/badge/python-3.15-3776AB.svg)](.python-version)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](pyproject.toml)
[![uv](https://img.shields.io/badge/uv-lockfile-DE5FE9.svg)](uv.lock)
[![Hugging Face](https://img.shields.io/badge/%F0%9F%A4%97-models.toml-FFD21E.svg)](models.toml)
[![License: CC0-1.0 AND Apache-2.0](https://img.shields.io/badge/license-CC0--1.0%20%2F%20Apache--2.0-blue.svg)](NOTICE)

Privacy-first clinical **education and research** assistant built on FastAPI, pinned `safetensors`-only Hugging Face models, official medical knowledge APIs, embedded LanceDB retrieval, and strict security defaults.

> **Branch note:** Active modernization lives on **`main-alt`**. The original thesis snapshot on **`main`** (`0ac4f0f`) stays frozen for archival reference.

> **Clinical safety notice:** ClinicalGPT is an educational and research prototype only. It is **not** a medical device, is **not** FDA/CE cleared, and must **not** be used for autonomous diagnosis, dosing, or emergency care. See [docs/clinical-safety.md](docs/clinical-safety.md).

## Key Features

- **Clean `/api/v1/*` FastAPI architecture** — async I/O, Pydantic v2 strict validation, Server-Sent Events (SSE) streaming, zero legacy `/api/*` compatibility shims.
- **Pinned, supply-chain-safe Hugging Face models ([`models.toml`](models.toml))** — every model entry pins an immutable 40-character commit SHA, enforces `safetensors = true`, and forbids `trust_remote_code = true`.
- **Three deployment modes (A / B / C)** — Mode B local OpenAI-compatible runtime is the default for privacy; Mode A remote HF Router is opt-in for de-identified queries only; Mode C targets a dedicated single-tenant HF Endpoint.
- **Modern document & OCR pipeline** — core `pypdfium2` + `ibm-granite/granite-docling-v2-500m` for PDFs and images (zero Java, Poppler, Tesseract, or remote code), plus optional `[office]` (`docling`) extra for DOCX/PPTX/XLSX.
- **Official medical retrieval + embedded RAG** — NCBI PubMed E-utilities, Europe PMC REST API, and MedlinePlus Connect/Search via an SSRF-safe egress client, paired with embedded `lancedb` and HF embeddings/reranking (`Qwen/Qwen3-Embedding-0.6B` or `ncbi/MedCPT` + `BAAI/bge-reranker-v2-m3`). **`search_web` defaults to `false`.**
- **Fail-closed security & privacy-first history** — loopback bind (`127.0.0.1`), `Host`/`Origin` validation, no wildcard CORS, full OIDC/OAuth2 (PKCE S256) + RBAC (`reader` / `uploader` / `admin`) + CSRF + `HttpOnly; Secure; SameSite=Strict` cookies, in-memory ephemeral chat by default, and optional AES-256-GCM encrypted SQLite persistence (disabled by default; requires OIDC + opt-in).
- **Offline-ready self-hosted frontend** — Bootstrap, Font Awesome, Marked, and DOMPurify vendored under `src/clinicalgpt/static/vendor/` with SHA-384 verification (`scripts/verify-vendor.py`) and strict CSP (`script-src 'self'`).

## Architecture Overview

```mermaid
flowchart LR
    UI["Web UI (self-hosted vendor + DOMPurify)"] -->|HTTPS / SSE| API["FastAPI /api/v1/*"]
    API --> SEC["Middleware (Host/Origin, OIDC/RBAC/CSRF, RateLimit, CSP)"]
    SEC --> SVC["Services (chat, documents, terms, retrieval)"]
    SVC --> RET["Official APIs (PubMed, Europe PMC, MedlinePlus)"]
    SVC --> VS["Embedded LanceDB"]
    SVC --> REG["Provider Registry (Modes A / B / C / Mock)"]
    REG --> LOCAL["Mode B: llama-server / vLLM / optional [local-torch]"]
    REG --> HFR["Mode A: HF Router (non-PHI only)"]
    REG --> HFE["Mode C: Dedicated HF Endpoint"]
```

Detailed diagrams and component contracts live in [docs/architecture.md](docs/architecture.md).

## Deployment Modes & Model Profiles

Runtime Python version is single-sourced in [`.python-version`](.python-version) (`3.15`); `pyproject.toml` supports `>=3.12,<3.16`.

| Mode | `CLINICALGPT_EXECUTION_MODE` | Target Runtime | PHI Posture |
| :--- | :--- | :--- | :--- |
| **Mode B (default)** | `local_openai` | Local `llama-server` / `vLLM` / `SGLang` on loopback (`127.0.0.1:8080/v1`) | Local-only weights (`HF_HUB_OFFLINE=1`) |
| **Mode B (embedded)** | `local_transformers` | Optional `[local-torch]` extra (`safetensors`, `trust_remote_code=False`) | Local-only weights |
| **Mode A (opt-in)** | `hf_router` | `https://router.huggingface.co/v1` (third-party Inference Providers) | **De-identified / non-PHI only** unless BAA/DPA + ZDR |
| **Mode C** | `hf_endpoint` | Dedicated private HF Inference Endpoint (`CLINICALGPT_HF_ENDPOINT_URL`) | Single-tenant cloud (subject to cloud BAA/DPA) |
| **Test / CI** | `mock` | Deterministic in-process mock providers | Zero network / GPU |

Profiles in [`models.toml`](models.toml):

| Profile | Tier | Primary LLM | Notes |
| :--- | :--- | :--- | :--- |
| `local_8_16gb_haidef` *(default)* | 8–16 GB VRAM | `google/medgemma-2-E4B-it` (+ `google/medsiglip-448`) | Requires accepting HAI-DEF Terms & `HF_TOKEN` (`gated=auto`) |
| `local_8_16gb_apache` | 8–16 GB VRAM | `Qwen/Qwen3.5-9B` | Fully ungated Apache-2.0 stack (no `HF_TOKEN` required) |
| `local_cpu_4b` | CPU / low VRAM | `google/medgemma-1.5-4b-it` (fallback: `Qwen/Qwen3.5-4B`) | `granite-docling-258M` + `ncbi/MedCPT` |
| `local_24gb` | 24 GB VRAM | `google/medgemma-2-26B-A4B-it` | `granite-docling-v2-2b` + `medsiglip-448` |
| `remote_hf_router` | Remote (Mode A) | `Qwen/Qwen3.5-9B:deepinfra` (`27B` option) | Opt-in non-PHI queries only |

See [docs/deployment-modes.md](docs/deployment-modes.md) for setup guides and switching instructions.

## Quick Start

### Prerequisites

- [`uv`](https://docs.astral.sh/uv/) (installs and manages Python from [`.python-version`](.python-version))
- Optional local OpenAI-compatible inference server (`llama-server` or `vLLM`) for Mode B
- Optional `HF_TOKEN` (fine-grained read token) if using gated HAI-DEF weights or Mode A

### Install & Run

```bash
cp .env.example .env
uv sync --frozen

# Optional extras:
# uv sync --frozen --extra office        # DOCX / PPTX / XLSX via docling
# uv sync --frozen --extra local-torch   # Embedded PyTorch/Transformers runtime
# uv sync --frozen --extra dev           # Tests, ruff, mypy, bandit, pip-audit

# Check environment, models manifest, and optional endpoints
uv run clinicalgpt doctor

# Start loopback API server (http://127.0.0.1:8000)
uv run clinicalgpt serve
```

### CLI Commands

- `uv run clinicalgpt serve` — run the FastAPI/Uvicorn server (defaults to `127.0.0.1:8000`, fails closed on non-loopback bind without OIDC)
- `uv run clinicalgpt doctor` — verify Python version, dependencies, `models.toml` invariants, vendor integrity, and configured endpoints
- `uv run clinicalgpt clean` — remove stale project-local caches/temp files (never wipes global Hugging Face cache blindly)
- `uv run clinicalgpt smoke` — run smoke checks against the configured runtime mode

### Docker Usage

Pre-fetch pinned model weights into `./hf_cache` for offline Mode B runs, configure `CLINICALGPT_OIDC_*` in `.env` (required because the container binds `0.0.0.0` behind Docker NAT and fails closed without OIDC), then start the hardened container (`read_only: true`, writable `clinicalgpt_lancedb` volume, Chainguard Wolfi nonroot `65532:65532`, `cap_drop: ["ALL"]`, loopback port `127.0.0.1:8000`):

```bash
docker compose up --build

# Optional local GPU sidecar template (llama-server on internal-only llm_internal network):
# Set CLINICALGPT_LOCAL_OPENAI_BASE_URL=http://llama-server:8080/v1 in .env
docker compose --profile local-gpu up --build
```

## API Reference (`/api/v1/*`)

| Method & Path | Purpose |
| :--- | :--- |
| `GET /api/v1/health/live` | Minimal public liveness probe (`{"status":"ok"}`) |
| `GET /api/v1/health/ready` | Provider readiness probe (HTTP `503` when unready) |
| `GET /api/v1/health/info` | Service metadata & version summary (loopback/authenticated) |
| `GET /api/v1/health/capabilities` | Runtime mode, profile, auth mode, and role availability (loopback/authenticated) |
| `GET /api/v1/auth/me` | Current session principal, roles, CSRF token, and persistence availability |
| `GET /api/v1/auth/login` | Begin OIDC Authorization Code + PKCE (S256) login redirect |
| `GET /api/v1/auth/callback` | Verify state/nonce/JWKS and issue `HttpOnly; Secure; SameSite=Strict` session |
| `POST /api/v1/auth/logout` | Revoke session (CSRF-protected; optional history wipe) |
| `POST /api/v1/chat` | Structured medical Q&A (JSON or SSE stream, `search_web` defaults `false`, `persist` defaults `false`) |
| `POST /api/v1/documents` | Bounded document/image upload, magic-byte validation, OCR, table & chunk extraction (`uploader` role) |
| `POST /api/v1/terms` | Biomedical NER entity extraction with optional LLM fallback |
| `GET /api/v1/conversations` | List current user's encrypted saved conversations (when persistence enabled + opted in) |
| `GET /api/v1/conversations/{id}` | Retrieve one user-scoped encrypted conversation |
| `DELETE /api/v1/conversations/{id}` | Permanently delete one saved conversation (CSRF-protected) |
| `DELETE /api/v1/conversations` | Clear all saved conversations for the current user (CSRF-protected) |

Sample request:

```json
POST /api/v1/chat
{
  "query": "Summarize lifestyle interventions for type 2 diabetes.",
  "search_web": false,
  "persist": false,
  "stream": false
}
```

## Security & Privacy Summary

- **Loopback default & fail-closed networking** — binding outside `127.0.0.1`/`localhost`/`::1` refuses to start unless `CLINICALGPT_AUTH_MODE=oidc` is configured; `debug=true` is rejected on non-loopback hosts.
- **OIDC / RBAC / CSRF** — Authorization Code + PKCE (S256), JWKS verification, `reader` / `uploader` / `admin` roles, `HttpOnly; Secure; SameSite=Strict` cookies, and CSRF tokens.
- **Privacy-first history** — ephemeral in-memory chat by default (zero `localStorage`, `sessionStorage`, or `IndexedDB` chat content). Optional SQLite persistence uses AES-256-GCM envelope encryption with HKDF-SHA256 per-user/record subkeys and key rotation (admin-enabled **and** user opted-in; disabled by default).
- **Zero PHI in logs or default outbound requests** — structured JSON logging to `stdout` without queries, responses, OCR text, or filenames; `Cache-Control: no-store` on `/api/v1/*`; strict SSRF-safe HTTPS allowlist with IP pinning.
- **Strict frontend CSP** — self-hosted assets only, DOMPurify sanitization, zero `unsafe-inline` / `unsafe-eval` for scripts.
- **Container & base-image notes** — `Dockerfile` builds on `python:3.15-slim-trixie` and runs on digest-pinned `cgr.dev/chainguard/python` (Wolfi glibc 2.44, Python 3.15.3, nonroot `65532:65532`, **0 HIGH/CRITICAL CVEs** under Trivy v0.77.0); `container.yml` emits both CycloneDX SBOM and `trivy-results.json` even if Trivy fails. See [docs/security-model.md](docs/security-model.md) for the full comparison table.

Full threat model and controls: [docs/security-model.md](docs/security-model.md).

## Development & Verification

```bash
uv sync --frozen --extra dev
uv run ruff format --check src tests
uv run ruff check src tests
uv run mypy src
uv run pytest -m "not live" --cov
uv run python scripts/verify-vendor.py
bash scripts/check-upstream-drift.sh --offline
```

## Project References

- [Original project presentation slides (Canva, view-only shortcut)](mastersDegree-finalYearProject.pptx.url)

## License & Notices

- **Original project material** (prior to `main-alt` modernization): **CC0-1.0 Universal** — see [`LICENSE`](LICENSE).
- **Newly developed application code** on `main-alt` (`src/clinicalgpt/`, `tests/`, scripts, CI): **Apache License, Version 2.0** — see [`LICENSE-APACHE`](LICENSE-APACHE).
- **Summary & third-party terms** (including pinned Hugging Face models, official medical APIs, Python packages, frontend assets, and **HAI-DEF Section 3.2 pass-through terms**): see [`NOTICE`](NOTICE) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
