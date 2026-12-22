# Deployment Modes & Model Profiles

ClinicalGPT separates **application serving** (FastAPI API + UI) from **model execution** via `CLINICALGPT_EXECUTION_MODE` and [`models.toml`](../models.toml).

## 1. Execution Modes

| Mode | Env Value | Backend | Typical Hardware | PHI Guidance |
| :--- | :--- | :--- | :--- | :--- |
| **Mode B (Default)** | `local_openai` | Local OpenAI-compatible server (`llama-server`, `vLLM`, `SGLang`) at `CLINICALGPT_LOCAL_OPENAI_BASE_URL` | 8–24 GB VRAM or CPU (4B preset) | Weights stay local (`HF_HUB_OFFLINE=1`); suitable for local-first privacy |
| **Mode B (Embedded)** | `local_transformers` | In-process Hugging Face `transformers` (`[local-torch]` optional extra) | Single-host GPU / CPU | Local-only; `safetensors=True`, `trust_remote_code=False`, SHA-pinned |
| **Mode A (Opt-In)** | `hf_router` | `https://router.huggingface.co/v1` (HF Inference Providers) | Zero local GPU | **De-identified / non-PHI only** unless governed by approved BAA/DPA + Zero Data Retention |
| **Mode C** | `hf_endpoint` | Dedicated private HF Inference Endpoint (`CLINICALGPT_HF_ENDPOINT_URL`) | Single-tenant cloud GPU | Verify cloud provider BAA/DPA, VPC isolation, and TLS |
| **Test / CI** | `mock` | Deterministic in-process mock adapters | Any | Zero network or GPU |

## 2. Model Profiles (`models.toml`)

Every profile pins 40-character commit SHAs, sets `safetensors = true`, and enforces `trust_remote_code = false`.

| Profile Name | Default? | Tier | LLM | Vision / OCR / RAG | `HF_TOKEN` |
| :--- | :---: | :--- | :--- | :--- | :---: |
| `local_8_16gb_haidef` | **Yes** | 8–16 GB VRAM | `google/medgemma-2-E4B-it` | `google/medsiglip-448`, `ibm-granite/granite-docling-v2-500m`, OpenMed NER/PII, `Qwen/Qwen3-Embedding-0.6B`, `BAAI/bge-reranker-v2-m3` | Required (`gated=auto`, accept HAI-DEF Terms) |
| `local_8_16gb_apache` | No | 8–16 GB VRAM | `Qwen/Qwen3.5-9B` | `granite-docling-v2-500m`, OpenMed NER/PII, `Qwen3-Embedding-0.6B`, `bge-reranker-v2-m3` | **Not required** (Apache-2.0) |
| `local_cpu_4b` | No | CPU / low VRAM | `google/medgemma-1.5-4b-it` (`llm_fallback`: `Qwen/Qwen3.5-4B`) | `granite-docling-258M`, `ncbi/MedCPT-{Query,Article}-Encoder`, `d4data/biomedical-ner-all` | Required for MedGemma (`llm_fallback` is ungated) |
| `local_24gb` | No | 24 GB VRAM | `google/medgemma-2-26B-A4B-it` | `medsiglip-448`, `granite-docling-v2-2b`, OpenMed NER/PII, `Qwen3-Embedding-0.6B`, `bge-reranker-v2-m3` | Required (`gated=auto`, accept HAI-DEF Terms) |
| `remote_hf_router` | No | Mode A remote | `Qwen/Qwen3.5-9B:deepinfra` (`llm_large`: `Qwen/Qwen3.5-27B:deepinfra`) | `Qwen3-Embedding-0.6B:deepinfra`, `bge-reranker-v2-m3`, OpenMed NER (`hf-inference`) | Required (fine-grained Inference Providers token) |

> **Licensing note:** HAI-DEF models (`medgemma-*`, `medsiglip-448`) carry Section 3.2 pass-through terms documented in [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md). To operate with exclusively Apache-2.0 weights, select `CLINICALGPT_MODEL_PROFILE=local_8_16gb_apache`.

## 3. Running Each Mode

### Token Environment Variables (`HF_TOKEN` & `NCBI_API_KEY`)

- `CLINICALGPT_HF_TOKEN` and `HF_TOKEN` are both accepted by `Settings.hf_token` (`CLINICALGPT_HF_TOKEN` takes precedence if both are set). Use a fine-grained least-privilege read/inference token; never commit tokens or bake them into container layers.
- `NCBI_API_KEY` mirrors into `retrieval.ncbi_api_key` when set, increasing NCBI E-utilities throughput from 3 req/s to 10 req/s.

### Mode B — Local OpenAI-Compatible Runtime (Default)

1. Start `llama-server` or `vLLM` bound to loopback `127.0.0.1:8080` serving your chosen profile's LLM.
2. Configure `.env`:
   ```env
   CLINICALGPT_EXECUTION_MODE=local_openai
   CLINICALGPT_MODEL_PROFILE=local_8_16gb_haidef   # or local_8_16gb_apache
   CLINICALGPT_LOCAL_OPENAI_BASE_URL=http://127.0.0.1:8080/v1
   CLINICALGPT_SEARCH_WEB_DEFAULT=false
   ```
3. Run `uv run clinicalgpt doctor && uv run clinicalgpt serve`.

### Mode B — Optional Embedded `[local-torch]`

```bash
uv sync --frozen --extra local-torch
CLINICALGPT_EXECUTION_MODE=local_transformers \
CLINICALGPT_MODEL_PROFILE=local_cpu_4b \
uv run clinicalgpt serve
```

### Mode A — Remote HF Router (Opt-In, Non-PHI Only)

```env
CLINICALGPT_EXECUTION_MODE=hf_router
CLINICALGPT_MODEL_PROFILE=remote_hf_router
CLINICALGPT_HF_ROUTER_BASE_URL=https://router.huggingface.co/v1
HF_TOKEN=<fine-grained-inference-providers-token>
```

Never submit real patient identifiers or PHI in Mode A unless covered by an approved BAA/DPA with Zero Data Retention. Responses include `SafetyBanner.remote_mode_warning`.

### Mode C — Dedicated HF Inference Endpoint

```env
CLINICALGPT_EXECUTION_MODE=hf_endpoint
CLINICALGPT_HF_ENDPOINT_URL=https://<your-endpoint>.endpoints.huggingface.cloud/v1
HF_TOKEN=<fine-grained-endpoint-token>
```

## 4. Networked / Multi-User Deployment (OIDC + Encrypted Persistence)

Non-loopback binds (`CLINICALGPT_HOST=0.0.0.0` or reverse-proxied deployments) **fail closed** unless OIDC is enabled:

1. Terminate TLS 1.3 at a reverse proxy (Caddy, Nginx, Envoy, or ingress controller).
2. Set `CLINICALGPT_AUTH_MODE=oidc` with `CLINICALGPT_OIDC_ISSUER_URL`, `CLINICALGPT_OIDC_CLIENT_ID`, `CLINICALGPT_OIDC_REDIRECT_URI` (plus optional `CLINICALGPT_OIDC_CLIENT_SECRET`, `CLINICALGPT_OIDC_ROLES_CLAIM`).
3. Keep `CLINICALGPT_SESSION_COOKIE_SECURE=true` and `CLINICALGPT_ALLOWED_ORIGINS` strictly set to your HTTPS origin (no `*`).
4. Leave `CLINICALGPT_PERSISTENCE_ENABLED=false` for ephemeral chats, or enable **both** server config and user opt-in with a 32-byte base64url `CLINICALGPT_MASTER_KEY` (and optional `CLINICALGPT_KEYRING_JSON` for rotation).

## 5. Hardened Containers

`docker-compose.yml` provides:
- Default service `clinicalgpt-api`: built on `python:3.15-slim-trixie` and run on digest-pinned `cgr.dev/chainguard/python` (Wolfi glibc 2.44, Python 3.15.3, **nonroot UID/GID `65532:65532`**, zero shells/`pip`/`ensurepip`/compilers), `CLINICALGPT_HOST=0.0.0.0` with **fail-closed `CLINICALGPT_AUTH_MODE=oidc`** (required under Docker NAT; configure `CLINICALGPT_OIDC_*` in `.env`), `read_only: true`, writable `clinicalgpt_lancedb` named volume (`/var/lib/clinicalgpt/lancedb`, writable by UID `65532`), `tmpfs /tmp` (`noexec,nosuid,nodev,mode=1777` so nonroot `65532` creates private `0o700` subdirs), `cap_drop: ["ALL"]`, `no-new-privileges:true`, `127.0.0.1:8000:8000`, read-only `HF_HOME` mount, `HF_HUB_OFFLINE=1`, `host.docker.internal:host-gateway` default for host-side inference, and split `egress` (official APIs/OIDC) + `llm_internal` (`internal: true`) networks.
- Optional profile `local-gpu`: digest-pinned `llama-server` (`ghcr.io/ggml-org/llama.cpp:server-cuda@sha256:8ea427ae20c168110d9c6cbbcb0bc9f0d4578ca9223d402906aa1910103e69e5`) and commented `vLLM` template isolated on the `llm_internal` (`internal: true`) Docker network (override `CLINICALGPT_LOCAL_OPENAI_BASE_URL=http://llama-server:8080/v1`).

> **Loopback vs Compose OIDC:** Local `uv run clinicalgpt serve` binds `127.0.0.1:8000` using `auth_mode=local_loopback` without requiring OIDC. Docker Compose binds `0.0.0.0` inside the container behind Docker NAT, so it intentionally requires `auth_mode=oidc` (`CLINICALGPT_OIDC_ISSUER_URL`, `CLINICALGPT_OIDC_CLIENT_ID`, `CLINICALGPT_OIDC_REDIRECT_URI`). Ensure any mounted host directory for `clinicalgpt_lancedb` (or optional `clinicalgpt_data` SQLite persistence) is writable by UID/GID `65532`.
