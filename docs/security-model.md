# Security Model (`main-alt`)

ClinicalGPT applies defense-in-depth across authentication, cryptography, egress control, upload handling, frontend rendering, logging, containerization, and supply-chain verification.

## 1. Threat Posture & Network Binding

- **Default loopback posture**: `CLINICALGPT_HOST=127.0.0.1`, `CLINICALGPT_AUTH_MODE=local_loopback`, `CLINICALGPT_DEBUG=false`.
- **Fail-closed startup validation (`src/clinicalgpt/config/settings.py`)**:
  - Refuses `debug=True` on any non-loopback host.
  - Refuses `auth_mode="local_loopback"` on any non-loopback bind (requires `auth_mode="oidc"`).
  - Refuses wildcard `*` in `allowed_hosts` or `allowed_origins`.
  - Refuses `chat_persistence.enabled=True` unless `auth_mode="oidc"` **and** a valid 32-byte key for `master_key_id` is present.
- **Host / Origin & rate limits**: Enforces explicit `Host` allowlist (DNS rebinding defense), explicit CORS origins, and bounded per-client RPM throttling (`rate_limit_rpm`, `rate_limit_max_clients`).

## 2. Authentication, RBAC & CSRF

- **OIDC / OAuth2 (`src/clinicalgpt/security/oidc.py`)**: Authorization Code flow with PKCE (`S256`), one-time `state` (constant-time comparison), `nonce`, strict `iss`/`aud`/`exp`/`iat` claims validation, and JWKS signature verification limited to `RS256`/`RS384`/`RS512`/`ES256`/`ES384`. Discovery endpoints must share the issuer host and use `https://` (loopback `http://` requires explicit opt-in flag).
- **RBAC (`src/clinicalgpt/schemas/auth.py`)**: Hierarchical roles `reader` < `uploader` < `admin` mapped from `oidc_roles_claim` (defaulting to least-privilege `reader`).
- **Session & CSRF protection**: Server-side sessions (`SessionStore`), `HttpOnly; Secure; SameSite=Strict` cookies, session TTL expiry (`28800s` default), immediate logout revocation, and CSRF tokens bound to sessions.

## 3. Privacy-First History & Envelope Encryption

- **Ephemeral default**: Chat content lives in memory only across **all** modes — zero `localStorage`, `sessionStorage`, or `IndexedDB` chat persistence.
- **Optional encrypted server-side persistence (`src/clinicalgpt/security/crypto.py`, `stores.py`)**:
  - Disabled by default; requires both admin enablement (`CLINICALGPT_PERSISTENCE_ENABLED=true` + OIDC) **and** per-user opt-in (`persist=true`).
  - The most recent 40 client messages provide model context only. Each opted-in turn appends one question and answer to the user's encrypted conversation in a single SQLite transaction. Enabling saving never imports earlier unsaved turns. Expired or deleted history is not restored from the client.
  - Uses local SQLite behind pluggable `SessionStore` / `ChatStore` interfaces.
  - **AES-256-GCM envelope encryption** with 12-byte CSPRNG nonce (`os.urandom(12)`), **HKDF-SHA256** subkeys derived per `(key_id, user_id, record_id)`, and AAD binding `(v1, key_id, purpose, user_id, record_id)` to prevent cross-user/record ciphertext swaps.
  - Supports seamless **key rotation** via `CLINICALGPT_MASTER_KEY_ID` + `CLINICALGPT_KEYRING_JSON`.
  - Configurable retention/auto-expiry (`persistence_retention_days`), per-user caps (`persistence_max_conversations_per_user`), permanent deletion, and wipe on logout/expiry.
  - **Clear Chat vs Delete Saved Conversation:** Clearing the active UI chat resets ephemeral in-memory view state only; deleting a persisted server-side conversation requires explicit `DELETE /api/v1/conversations/{id}` (or `DELETE /api/v1/conversations` for Clear All History), both CSRF-protected and scoped strictly to the authenticated user.
  - **Outbound search** uses the server default (off by default) only when the request omits `search_web`. An explicit `false` skips both keyword generation and retrieval. Failed or invalid keyword generation skips retrieval and returns a warning. The service never falls back to extracting words from the original question.
  - **Limits of de-identification** apply even to well-formed model output. Keyword checks reject some obvious identifiers but cannot reliably detect names or all PHI. The search switch controls retrieval only. Remote inference still sends prompts to the configured model provider.

## 4. Browser, Headers & Output Security

- **Strict CSP (`src/clinicalgpt/security/headers.py`)**:
  ```text
  default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:;
  font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none';
  form-action 'self'; object-src 'none'
  ```
- **Companion headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy: camera=(), microphone=(), geolocation=()`, `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin`, `Strict-Transport-Security` (HTTPS), and `Cache-Control: no-store` + `Pragma: no-cache` on `/api/v1/*`.
- **Self-hosted vendor assets**: Bootstrap, Font Awesome, Marked, and DOMPurify live under `src/clinicalgpt/static/vendor/` with SHA-384 integrity verification via `scripts/verify-vendor.py`. Zero external CDNs or analytics.

## 5. Egress / SSRF Defense & Prompt Isolation

- **`SafeEgressClient` (`src/clinicalgpt/security/egress.py`)**:
  - `https://` only, TCP port `443` only, zero embedded `userinfo`, zero IP literals.
  - Exact hostname (or dot-prefixed suffix) allowlist (`eutils.ncbi.nlm.nih.gov`, `www.ebi.ac.uk`, `wsearch.nlm.nih.gov`, `connect.medlineplus.gov`, `router.huggingface.co`, `api-inference.huggingface.co`, `huggingface.co`).
  - Pre-connect DNS resolution rejecting loopback, RFC 1918, link-local (`169.254.0.0/16`), CGNAT (`100.64.0.0/10`), multicast, reserved, unspecified, ULA, and IPv4-mapped IPv6 addresses; **pins the resolved IP** with explicit `Host` + TLS `sni_hostname` (prevents DNS rebinding).
  - `follow_redirects=False` by default, `trust_env=False`, streamed response cap (`1 MiB` default), separate connect/read timeouts, per-host rate limiter, and circuit breaker.
- **Prompt isolation**: Untrusted retrieved/uploaded text is separated from system instructions using role-structured messages and delimited framing, never concatenated with raw exception strings.

## 6. Upload Hardening & Logging Hygiene

- **Uploads (`src/clinicalgpt/security/uploads.py`)**: Size cap (`10 MiB`), basename sanitization, magic-byte validation (`%PDF-`, PNG, JPEG, UTF-8 text/CSV/JSON, OOXML ZIP structure + uncompressed bomb limit), `PIL.Image.MAX_IMAGE_PIXELS` (`25 MP`), JSON depth limit (`16`), PDF page/DPI limits, and `0o700`/`0o600` private temp directories with explicit cleanup logging.
- **PHI-free structured logging**: JSON logs to `stdout` contain opaque `request_id`, route, status, latency, and error type — zero prompts, responses, OCR text, filenames, or secrets.

## 7. Supply Chain, CI & Container Hardening

- **Model invariants (`models.toml`)**: Immutable 40-char commit SHA, `safetensors = true`, `trust_remote_code = false`, zero pickle fallbacks.
- **Dependencies**: Locked in `uv.lock`; audited continuously via Dependabot (`uv`, `docker`, `github-actions`), hash-verified `pip-audit` (exported from `uv.lock` without `--no-hashes`), `osv-scanner`, `bandit`, `semgrep`, and `gitleaks`.
- **GitHub Actions**: Every `uses:` pinned to a live 40-char commit SHA (`# vX.Y.Z`), Node 24+ action majors, minimal `permissions: contents: read` defaults; CI/Security/Container workflows run on both `main` and `main-alt` (push & pull_request).
- **Upstream drift watch**: `scripts/check-upstream-drift.sh --offline` runs on every PR; `--online` runs weekly via `.github/workflows/upstream-drift.yml` (fails hard on EOL Python; report-only drift on pinned HF models and vendored assets).
- **Container**: Multi-stage non-root (**Chainguard Wolfi `65532:65532`**, glibc 2.44, Python 3.15.3) built from digest-pinned `python:3.15-slim-trixie`, zero shells/compilers/Java/Poppler/Tesseract/curl/wget/`pip`/`ensurepip` in runtime stage, `read_only: true` rootfs, `noexec,nosuid,nodev,mode=1777` `/tmp` tmpfs, writable named volume for LanceDB, `cap_drop: ["ALL"]`, `no-new-privileges:true`, CycloneDX SBOM **and** `trivy-results.json` emitted unconditionally (before the strict Trivy `HIGH,CRITICAL`, `exit-code: "1"`, `ignore-unfixed: false` gate using `aquasecurity/trivy-action` pinned to `v0.77.0`; zero `.trivyignore`).

### Container Runtime & Trivy Comparison (Measured `2026-12-22`, Identical DB)

All comparisons ran against the exact same Trivy DB downloaded `2026-12-22` (`severity: HIGH,CRITICAL`, `ignore-unfixed: false`):

| Runtime Image | Scope Scanned | Trivy Version | Package Rows | Distinct CVEs | CRITICAL | Decision |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `python:3.13-slim-bookworm` (Debian 12.15, CI baseline `50852777095`) | Full app + `pip` | `v0.70.0` | 24 (19 OS + 5 `pip`) | — | 2 (`libsqlite3-0`, `zlib1g`) | Replaced |
| `python:3.13-slim-trixie` (Debian 13.8, pre-`pip`-strip) | Full app + `pip` | `v0.70.0` | 56 (51 OS + 5 `pip`) | 20 (15 OS + 5 `pip`) | 0 | Superseded |
| `python:3.13-slim-trixie` (Debian 13.8, pre-`pip`-strip) | Full app + `pip` | `v0.77.0` | 56 (51 OS + 5 `pip`) | 20 (15 OS + 5 `pip`) | 0 | Identical findings to `v0.70.0` |
| `gcr.io/distroless/python3-debian13:nonroot` (Python 3.13.5) | Base only | `v0.77.0` | 41 OS | 22 OS | 0 | Rejected (older Python 3.13.5 + more distinct CVEs) |
| **`cgr.dev/chainguard/python` (Wolfi, glibc 2.44, Python 3.15.3)** | **Full app + `/opt/venv`** | **`v0.77.0`** | **0** (0 OS + 0 `python-pkg`) | **0** | **0** | **Adopted** (smallest: 744 MB vs 787 MB; SQLite 3.55.0; CA bundle verified; LanceDB/pypdfium2/uvicorn smoke passed) |

> **Note:** Trivy scanned both classes on the adopted Chainguard image (`wolfi 20230201` `os-pkgs`, 35 packages, `vulns=0`; `python-pkg` `lang-pkgs`, `vulns=0`). Trivy remains strictly configured (`ignore-unfixed: false`, zero `.trivyignore`, `exit-code: "1"`).

### Dependency Pin & Live Advisory Notes (`pyproject.toml` / `uv.lock`)

- **`typer` pinned by `docling-core`:** `docling-core 2.110.0` (optional `[office]` extra) constrains `typer>=0.12.5,<0.28.0`, blocking `typer 0.29.5`. Keep `typer 0.27.3` locked until upstream `docling-core` relaxes `<0.28.0` (**review date: `2027-01-22`**).
- **`pypdfium2` upgraded** from `5.15.2` → `5.16.0` (compatible with `docling 2.159.1` and Python `3.15.3`).
- **`python:3.15` adoption verified** across core + `dev` + `office` + `local-torch` resolution, native binary wheels (`lancedb`, `pyarrow`, `cryptography`, `pillow`, `numpy`, `pypdfium2`, `torch`, `docling-parse`), `mypy --strict`, `pytest`, and full Chainguard Wolfi runtime smoke test.
- **Unfixed upstream `pillow 13.0.0` advisory (`CVE-2026-137940` / `GHSA-rr9w-vmjp-9cg9`, disclosed `2026-12-22`, `fixed_in: []`):** Newly published advisory in `PIL.ImageMath` integer divide/modulo (`INT32_MIN / -1` on mode-`I` TIFF). **Not suppressed** in `pip-audit` (`--strict` remains enabled). **Applicability:** ClinicalGPT rejects TIFF uploads (magic-byte allowlist permits PNG/JPEG only) and never calls `ImageMath`. Upgrade `pillow` immediately once `>13.0.0` is released upstream.
