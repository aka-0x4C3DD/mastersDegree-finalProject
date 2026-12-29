# ClinicalGPT Review Invariants (`main-alt`)

When reviewing pull requests in `aka-0x4C3DD/mastersDegree-finalProject`, enforce every invariant below:

## Branch Scope & Protected Files

- Target **`main-alt` strictly** for all application changes, CI/CD workflows, Dependabot (`target-branch: "main-alt"`), and documentation updates.
- Never modify the legacy Flask `main` branch and never reopen PR `#5`.
- Never modify protected files: `mastersDegree-finalYearProject.pptx.url`, `LICENSE`, `LICENSE-APACHE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`.

## Model Supply Chain & Clinical Safety

- Require every entry in `models.toml` to specify a 40-character immutable commit SHA, `safetensors = true`, and `trust_remote_code = false` (no pickle `.bin`/`.pt` fallback).
- Preserve all execution-mode boundaries across `local_openai` (Mode B default), `local_transformers` (Mode B embedded), `hf_router` (Mode A opt-in, non-PHI), `hf_endpoint` (Mode C dedicated), and `mock`.
- Preserve deterministic emergency red-flag detection, `verify_cited_ids` citation grounding checks, remote-mode non-PHI warnings, and OCR dosage/decimal/unit numeric verification warnings (`requires_numeric_verification=true`) whenever VLM OCR runs (`ibm-granite/granite-docling-v2-500m` or profile variants).
- Keep `search_web` default `false`; reject any raw user-query fallback when keyword generation fails or triggers identifier checks.

## Auth, Cryptography, Storage & Egress Security

- Preserve `SafeEgressClient` protections: HTTPS port `443` only, exact hostname allowlist, pre-connect DNS resolution with IP pinning (`Host` + TLS SNI), CIDR denylist covering loopback, RFC 1918, link-local, CGNAT `100.64.0.0/10`, benchmark `198.18.0.0/15`, multicast/reserved/unspecified, IPv6 ULA/link-local/docs, and IPv4-mapped IPv6, `follow_redirects=False`, `trust_env=False`, timeouts, response caps, and circuit breaker.
- Preserve OIDC Authorization Code + PKCE (`S256`) + constant-time `state` + `nonce` + JWKS verification (`RS256`/`RS384`/`RS512`/`ES256`/`ES384`), RBAC (`reader` < `uploader` < `admin`), and fail-closed non-loopback startup guards.
- Preserve `__Host-` `HttpOnly; Secure; SameSite=Strict` session cookies on HTTPS and the intentional OWASP Double-Submit CSRF cookie (`httponly=False`, `samesite="strict"`) paired with constant-time `X-CSRF-Token` and `Origin`/`Sec-Fetch-Site` verification.
- Keep SQLite session and opt-in chat stores AES-256-GCM envelope-encrypted with HKDF-SHA256 per-user/record subkeys, AAD binding, `O_NOFOLLOW | 0o600` file permissions, and `PRAGMA busy_timeout=5000`.
- Keep chat history ephemeral in browser memory by default (zero `localStorage`, `sessionStorage`, or `IndexedDB`).

## Frontend CSP, Uploads, Logging & Advisories

- Preserve strict self-hosted CSP (`default-src 'self'; script-src 'self'; style-src 'self'`; zero inline scripts/styles or external CDNs) and SHA-384 verified `src/clinicalgpt/static/vendor/vendor-manifest.json` (`scripts/verify-vendor.py`).
- Preserve upload size/pixel/page/JSON-depth caps and TIFF rejection; keep structured JSON logs PHI-free.
- Keep `pillow 13.0.0` advisory `CVE-2026-137940` / `GHSA-rr9w-vmjp-9cg9` **unsuppressed** in `pip-audit --strict` and `osv-scanner` until an upstream patched release is available.

## Container, Quality & CI/CD Hygiene

- Keep `Dockerfile` digest-pinned on `cgr.dev/chainguard/python` (Wolfi `65532:65532`, read-only rootfs, `--no-build`, zero shells/`pip`/`ensurepip`) and Trivy strict (`HIGH,CRITICAL`, `ignore-unfixed: false`, zero `.trivyignore`).
- Require 100% docstring coverage across `src/clinicalgpt/` and `scripts/`, `100.00%` pytest statement and branch coverage, `mypy --strict src scripts tests`, clean `ruff format`/`ruff check`, and `bandit -r src scripts`.
- Require 40-char commit SHA pinning, Node 24+ runtimes, `persist-credentials: false`, and least-privilege `permissions` across `.github/workflows/**`.
- Keep SonarQube Cloud on Automatic Analysis (`.sonarcloud.properties` + `.sonar-config.json`, `projectKey: aka-0x4C3DD_mastersDegree-finalProject`, `organization: n-a`) and Default CodeQL Setup active; reject `sonar-project.properties`, `sonarqube-scan-action`, duplicate `codeql.yml`, or `.coderabbit.yaml`.
