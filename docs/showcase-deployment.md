# Dual-Layer Showcase Deployment Guide (`main-alt`)

ClinicalGPT uses a **two-layer, ₹0-budget showcase architecture** built strictly from branch `main-alt`:

1. **Layer 1 — Public Interactive GitHub Pages Showcase (Zero Auth):** Static interactive web application built from `showcase/` and published to `https://aka-0x4c3dd.github.io/mastersDegree-finalProject/` via [`.github/workflows/pages.yml`](../.github/workflows/pages.yml).
2. **Layer 2 — Live Hugging Face Space Backend (OIDC + `hf_router` + `mock` Fallback):** Hardened Docker Space running on Hugging Face's free `cpu-basic` tier with `CLINICALGPT_AUTH_MODE=oidc`, `CLINICALGPT_SHOWCASE_MODE=true`, non-PHI `hf_router` inference, and clearly labelled `mock` fallback via [`.github/workflows/deploy-hf-space.yml`](../.github/workflows/deploy-hf-space.yml).

> [!WARNING]
> **Strictly zero patient data (PHI) and strictly ₹0 budget.** Do not attach paid subscriptions, billing cards, automatic upgrades, or paid inference tiers. Both layers reject or prohibit real PHI, browser storage (`localStorage`, `sessionStorage`, `IndexedDB`), and persistent chat history.

---

## 1. Layer 1: Public GitHub Pages Showcase

### Architecture & Security Guarantees

- **Source directory:** [`showcase/`](../showcase/index.html) (`index.html`, `css/showcase.css`, `js/showcase.js`, `data/cases.json`).
- **Self-hosted dependencies:** `scripts/build_pages.py` copies `showcase/`, `src/clinicalgpt/static/vendor/` (Bootstrap 5.3.9, Font Awesome 7.3.1, Marked 18.4.2, DOMPurify 3.5.2), and [`docs/clinicalgpt.png`](clinicalgpt.png) into `dist/pages/`.
- **Strict CSP-safe markup:** Zero inline `<script>`, zero inline `<style>`, zero `style=` attributes, zero `on*=` handlers, and zero external CDN requests (no external Mermaid script; architecture diagrams use inline static SVG).
- **Zero browser storage:** The client-side `.txt` / `.csv` / `.json` inspector reads files strictly in tab memory using `await file.text()`, checks client-side PHI marker patterns, and clears on reload.

### Local Verification & Build

```bash
uv run --no-sync python scripts/build_pages.py --verify-only
uv run --no-sync python scripts/build_pages.py --out-dir dist/pages
```

### GitHub Pages Deployment

`.github/workflows/pages.yml` triggers on `push` to `main-alt` (for showcase/vendor/builder paths) and `workflow_dispatch`:

- Uses SHA-pinned Node 24+ actions (`actions/checkout`, `astral-sh/setup-uv`, `actions/setup-python`, `actions/configure-pages`, `actions/upload-pages-artifact`, `actions/deploy-pages`).
- Registers a genuine deployment in the repository's `github-pages` environment (`environment.url: ${{ steps.deployment.outputs.page_url }}`).

---

## 2. Layer 2: Zero-Cost Live Hugging Face Space Backend

### Free-Tier Platform & Limitations

- **Hardware tier:** Hugging Face Spaces `cpu-basic` (2 vCPU, 16 GB RAM, 50 GB disk, **₹0/month**).
- **48-hour inactivity sleep:** Free-tier Spaces automatically sleep after 48 hours without HTTP traffic. The first visitor after sleep triggers a cold container wake (~15–60 seconds).
- **Container hardening:** [`scripts/stage_hf_space.py`](../scripts/stage_hf_space.py) derives the Space `Dockerfile` directly from the root [`Dockerfile`](../Dockerfile) SSOT (`python:3.15-slim-trixie` builder + digest-pinned `cgr.dev/chainguard/python` Wolfi runtime, UID/GID `65532:65532`, zero shells/`pip`/`ensurepip`, zero baked secrets), injecting showcase `ENV` defaults and `--proxy-headers --forwarded-allow-ips *` for `app_port: 8000` behind HF's TLS reverse proxy.

### Free OIDC Provider Setup (Auth0 Free Plan)

All non-loopback ClinicalGPT deployments **fail closed** unless `CLINICALGPT_AUTH_MODE=oidc` is configured. Auth0's Free Plan provides up to 25,000 monthly active users at ₹0 with Authorization Code + PKCE (`S256`) and `RS256` JWKS.

1. Create a free Auth0 tenant and register a **Regular Web Application** (or Public Client with PKCE `S256`).
2. Note your issuer URL with its trailing slash (for example, `https://<tenant>.us.auth0.com/`). ClinicalGPT's `OIDCClient.discover()` preserves the provider's exact issuer string so Auth0 ID token `iss` validation matches both with and without a trailing slash.
3. In Auth0 Application Settings, configure:
   - **Allowed Callback URLs:** `https://<owner>-<space>.hf.space/api/v1/auth/callback`
   - **Allowed Logout URLs:** `https://<owner>-<space>.hf.space/`
4. Ensure `RS256` ID token signing and standard `openid profile email` scopes are enabled. Optionally inject a `roles` claim (`reader`, `uploader`, `admin`) via an Auth0 Post-Login Action; unmapped users default to `CLINICALGPT_OIDC_DEFAULT_ROLE=reader`.

### GitHub Secrets & Repository Variables

Configure these in **Settings → Secrets and variables → Actions** on `aka-0x4C3DD/mastersDegree-finalProject`:

| Name | Kind | Required | Purpose |
| :--- | :--- | :---: | :--- |
| `HF_TOKEN` | Secret | Yes | Fine-grained HF token (`write` on Space + Inference Providers) |
| `HF_SPACE_ID` | Variable | Yes | Target Space slug (for example, `aka-0x4C3DD/clinicalgpt-showcase`) |
| `CLINICALGPT_OIDC_ISSUER_URL` | Variable | Yes | OIDC issuer URL (for example, `https://<tenant>.us.auth0.com/`) |
| `CLINICALGPT_OIDC_CLIENT_ID` | Variable | Yes | OIDC application client ID |
| `CLINICALGPT_OIDC_CLIENT_SECRET` | Secret | Optional | Confidential client secret (optional when using PKCE `S256`) |
| `CLINICALGPT_OIDC_ROLES_CLAIM` | Variable | Optional | Custom roles claim name (defaults to `roles`) |

If any required secret or variable is absent during a `push` to `main-alt`, `deploy-hf-space.yml` writes exact setup instructions to `$GITHUB_STEP_SUMMARY` and skips deployment cleanly without creating a fake deployment. Manual `workflow_dispatch` runs fail explicitly if required inputs are missing.

### Showcase Guardrails, `hf_router` Limits & `mock` Fallback

When `CLINICALGPT_SHOWCASE_MODE=true` is active in the Space container:

- **No persistence:** `Settings` refuses startup if `CLINICALGPT_PERSISTENCE_ENABLED=true`. All conversations stay ephemeral in tab memory.
- **Uploads disabled by default:** `POST /api/v1/documents` returns HTTP `403` unless `CLINICALGPT_SHOWCASE_ALLOW_UPLOADS=true` (and even then, hard ceilings of 1 MiB, 5 PDF pages, 4 MP images, 500 CSV rows, and 20,000 characters are enforced).
- **Eager PHI rejection:** `detect_obvious_phi_markers()` scans `query`, `document_context`, `history`, `/api/v1/terms`, and uploads for SSN, MRN/Patient ID, explicit DOB, email, and phone patterns, returning HTTP `400` before SSE streaming or remote inference calls.
- **Token & rate limits:** Output generation is clamped to `CLINICALGPT_SHOWCASE_MAX_TOKENS=512` (range `64–1024`), `CLINICALGPT_RATE_LIMIT_RPM=20` per forwarded client IP (`CLINICALGPT_TRUST_PROXY_HEADERS=true`), and `CLINICALGPT_SEARCH_WEB_DEFAULT=false`.
- **`hf_router` + `mock` fallback (`CLINICALGPT_SHOWCASE_MOCK_FALLBACK=true`):**
  - Primary inference uses the `remote_hf_router` profile in [`models.toml`](../models.toml) (`Qwen/Qwen3.5-9B:deepinfra`, non-PHI queries only).
  - If `HF_TOKEN` is missing, exhausted, or temporarily unreachable, ClinicalGPT falls back cleanly to `mock/clinicalgpt-llm` (`backend_mode="mock_fallback"`) with explicit `capability_warnings` notices so the Space remains demonstrably functional without incurring charges.

---

## 3. Related Documentation

- [Deployment Modes & Model Profiles](deployment-modes.md)
- [Security Model & Threat Posture](security-model.md)
- [Clinical Safety Guidelines](clinical-safety.md)
- [System Architecture](architecture.md)
