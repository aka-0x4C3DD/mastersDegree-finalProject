---
title: ClinicalGPT Showcase
emoji: 🩺
colorFrom: blue
colorTo: teal
sdk: docker
app_port: 8000
pinned: false
license: apache-2.0
short_description: Privacy-first clinical education assistant (OIDC + hf_router + mock fallback)
---

# ClinicalGPT Live Showcase Space

Zero-cost live backend showcase for **ClinicalGPT** (`aka-0x4C3DD/mastersDegree-finalProject`, branch `main-alt`).

## Free-Tier Runtime & Limitations

- **Hardware tier:** Hugging Face Spaces Free Tier (`cpu-basic`: 2 vCPU, 16 GB RAM, 50 GB ephemeral disk, ₹0/month). Spaces sleep automatically after 48 hours of inactivity and cold-start on the next HTTP request.
- **No local GPU / VLM OCR:** `remote_hf_router` does not ship a local GPU VLM OCR slot. Document uploads are disabled by default (`CLINICALGPT_SHOWCASE_ALLOW_UPLOADS=false`, HTTP `403`).
- **Ephemeral sessions only:** Server-side conversation persistence is strictly prohibited (`CLINICALGPT_PERSISTENCE_ENABLED=false`) and browser storage (`localStorage`/`sessionStorage`/`IndexedDB`) is never used.

## Security & Authentication Requirements

- **Mandatory OIDC Authentication:** Non-loopback deployments enforce `CLINICALGPT_AUTH_MODE=oidc` (Authorization Code + PKCE `S256`, `state`, `nonce`, JWKS verification, `__Host-` `HttpOnly; Secure; SameSite=Strict` cookies, and CSRF double-submit protection).
- **Zero PHI Policy:** Submitting real patient identifiers (SSN, MRN/Patient ID, DOB, email, phone) is blocked across `/api/v1/chat`, `/api/v1/terms`, and `/api/v1/documents`. Use synthetic educational examples only.
- **Rate Limits & Token Caps:** Default space rate limit is `20` requests/min/client (`CLINICALGPT_TRUST_PROXY_HEADERS=true`) and generation is clamped to `CLINICALGPT_SHOWCASE_MAX_TOKENS=512`.

## `hf_router` + `mock` Demonstration Fallback

- When `HF_TOKEN` is configured as a Space secret, chat turns use `hf_router` (`remote_hf_router` profile).
- When `HF_TOKEN` is absent or upstream `hf_router` inference is unavailable/quota-limited, the Space transparently degrades to the clearly labelled simulated `mock` demonstration provider (`backend_mode="mock_fallback"`, `model_id="mock/clinicalgpt-llm"`).
