# Agent Guidelines for ClinicalGPT (`main-alt`)

Repository instructions for AI coding assistants working in `aka-0x4C3DD/mastersDegree-finalProject`. Keep changes minimal, secure, well-tested, and verified on **`main-alt`**.

## Repository Map

- [`pyproject.toml`](pyproject.toml), [`uv.lock`](uv.lock), [`.python-version`](.python-version) — Package metadata (`requires-python = ">=3.12,<3.16"`, CI/dev Python `3.15`), optional extras (`local-torch`, `office`, `dev`, `browser`), Ruff, strict `mypy`, and pytest configuration.
- [`models.toml`](models.toml) — Single source of truth for Hugging Face model profiles (`local_8_16gb_haidef` default, `local_8_16gb_apache`, `local_cpu_4b`, `local_24gb`, `remote_hf_router`). Every entry pins a 40-char commit SHA, `safetensors = true`, and `trust_remote_code = false`.
- [`src/clinicalgpt/api/`](src/clinicalgpt/api/) — FastAPI `/api/v1/*` routes (`health`, `auth`, `chat`, `conversations`, `documents`, `terms`).
- [`src/clinicalgpt/config/`](src/clinicalgpt/config/) — Fail-closed Pydantic settings (`settings.py`, `defaults.py`) and host/auth/persistence validation.
- [`src/clinicalgpt/providers/`](src/clinicalgpt/providers/) — Execution backends: `local_openai` (Mode B default), `local_transformers` (Mode B embedded), `hf_router` (Mode A opt-in, non-PHI), `hf_endpoint` (Mode C dedicated), and deterministic `mock`.
- [`src/clinicalgpt/services/`](src/clinicalgpt/services/) — Chat/SSE orchestration, document parsing (`TXT`, `CSV`, depth-bounded `JSON`, `pypdfium2` PDFs, optional Docling Office), VLM OCR (`ibm-granite/granite-docling-v2-500m`, plus `258M`/`2b` profile variants), BioNER term extraction, and retrieval/LanceDB.
- [`src/clinicalgpt/security/`](src/clinicalgpt/security/) — `SafeEgressClient` (`egress.py`), OIDC + PKCE (`oidc.py`), session/CSRF/RBAC (`auth.py`), AES-256-GCM SQLite stores (`crypto.py`, `stores.py`), strict CSP headers (`headers.py`), upload validation (`uploads.py`), PHI-free logging (`logging.py`), prompt isolation (`prompting.py`), rate limiting (`rate_limit.py`), and clinical safety banners/red-flag/OCR warnings (`clinical_safety.py`).
- [`src/clinicalgpt/static/`](src/clinicalgpt/static/) — Self-hosted frontend assets and SHA-384 verified [`vendor-manifest.json`](src/clinicalgpt/static/vendor/vendor-manifest.json) (Bootstrap, Font Awesome, Marked, DOMPurify; zero external CDNs).
- [`Dockerfile`](Dockerfile), [`docker-compose.yml`](docker-compose.yml) — Digest-pinned multi-stage production build (builder `python:3.15-slim-trixie` with `uv sync --frozen --no-dev --no-editable --no-build`, runtime `cgr.dev/chainguard/python` Wolfi `65532:65532`, read-only rootfs, zero shells/`pip`/`ensurepip`); isolated dev workspace layer in [`.devcontainer/devcontainer.json`](.devcontainer/devcontainer.json), [`.devcontainer/Dockerfile.dev`](.devcontainer/Dockerfile.dev), and [`compose.dev.yml`](compose.dev.yml).
- [`scripts/`](scripts/) — [`bootstrap.sh`](scripts/bootstrap.sh), [`package-release.py`](scripts/package-release.py), [`verify-vendor.py`](scripts/verify-vendor.py), [`check-browser.py`](scripts/check-browser.py), and [`check-upstream-drift.sh`](scripts/check-upstream-drift.sh).
- [`docs/`](docs/) — [`architecture.md`](docs/architecture.md), [`deployment-modes.md`](docs/deployment-modes.md), [`packaging-and-distribution.md`](docs/packaging-and-distribution.md), [`ai-agent-setup.md`](docs/ai-agent-setup.md), [`security-model.md`](docs/security-model.md), and [`clinical-safety.md`](docs/clinical-safety.md), plus sanitized AI agent starter templates in [`.agents/templates/`](.agents/templates/README.md).
- Quality & review configs: [`.qlty/qlty.toml`](.qlty/qlty.toml), [`.sonarcloud.properties`](.sonarcloud.properties) + [`.sonar-config.json`](.sonar-config.json) (SonarQube Cloud `aka-0x4C3DD_mastersDegree-finalProject`, org `n-a`, Automatic Analysis — do **not** add `sonar-project.properties` or `sonarqube-scan-action`), [`codecov.yml`](codecov.yml) + [`.github/workflows/coverage.yml`](.github/workflows/coverage.yml), [`.github/workflows/release-package.yml`](.github/workflows/release-package.yml), [`.codacy.yml`](.codacy.yml) + [`.codacy/codacy.config.json`](.codacy/codacy.config.json), [`.bandit`](.bandit), [`eslint.config.mjs`](eslint.config.mjs), [`.eslintrc.json`](.eslintrc.json), [`.stylelintrc.json`](.stylelintrc.json), [`.markdownlint.json`](.markdownlint.json), [`.cfduplication.yml`](.cfduplication.yml), [`.oxlintrc.json`](.oxlintrc.json), [`.docstr.yaml`](.docstr.yaml), [`.aikido`](.aikido), [`.github/dependabot.yml`](.github/dependabot.yml) (`target-branch: "main-alt"`), [`.github/actionlint.yaml`](.github/actionlint.yaml), [`.github/workflows/dependency-review.yml`](.github/workflows/dependency-review.yml), [`.github/copilot-instructions.md`](.github/copilot-instructions.md), [`.gitar/`](.gitar/), and gitignored `graphify-out/` (see [`.agents/rules/graphify.md`](.agents/rules/graphify.md)). Default CodeQL Setup is configured (do **not** add a duplicate `codeql.yml`). CodeRabbit was removed (do **not** add `.coderabbit.yaml`). CodeFactor uses `.bandit`, `.cfduplication.yml`, `.oxlintrc.json`, and `pyproject.toml` (do **not** add `.codefactor.yml`).

## Non-Negotiable Invariants

1. **Strict branch & file boundaries:** All active development, CI/CD, Dependabot, and PRs target **`main-alt` strictly**. Never modify legacy Flask `main`, never reopen PR `#5`, and never modify protected files (`mastersDegree-finalYearProject.pptx.url`, `LICENSE`, `LICENSE-APACHE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`).
2. **Model supply chain & clinical safety:**
   - Every entry in [`models.toml`](models.toml) must keep a 40-char commit SHA, `safetensors = true`, and `trust_remote_code = false` (no pickle `.bin`/`.pt` fallbacks).
   - Preserve deterministic emergency red-flag detection, `verify_cited_ids`, remote-mode non-PHI warnings, and OCR numeric/dosage/decimal verification warnings (`requires_numeric_verification=true`) whenever VLM OCR runs (`ibm-granite/granite-docling-v2-500m` or profile variants).
   - `search_web` defaults to `false`; never fall back to raw user prompt words when keyword generation fails or triggers identifier checks.
3. **SSRF, auth, crypto & browser security:**
   - Route outbound medical/HF traffic through `SafeEgressClient` (HTTPS port `443` only, exact hostname allowlist, DNS IP pinning with `Host`/SNI, private/loopback/link-local/CGNAT `100.64.0.0/10`/benchmark `198.18.0.0/15`/ULA/mapped-IPv4 denylist, `follow_redirects=False`, `trust_env=False`).
   - Preserve OIDC Authorization Code + PKCE (`S256`) + `state` + `nonce` + JWKS verification (`RS256`/`RS384`/`RS512`/`ES256`/`ES384`), `__Host-` `HttpOnly; Secure; SameSite=Strict` session cookies on HTTPS, and the intentional OWASP Double-Submit CSRF cookie paired with `X-CSRF-Token` validation.
   - Keep SQLite session and opt-in chat stores AES-256-GCM envelope-encrypted with HKDF-SHA256 subkeys, AAD binding, `O_NOFOLLOW | 0o600` file permissions, and `PRAGMA busy_timeout=5000`. Chat history stays ephemeral in memory by default (zero `localStorage`, `sessionStorage`, or `IndexedDB`).
   - Preserve strict CSP (`script-src 'self'`, `style-src 'self'`, zero inline scripts/styles, zero external CDNs), SHA-384 verified `vendor-manifest.json`, and PHI-free structured JSON logs.
   - Reject TIFF uploads and keep `pillow 13.0.0` advisory `CVE-2026-137940` / `GHSA-rr9w-vmjp-9cg9` **unsuppressed** (`pip-audit --strict`, `osv-scanner`) until an upstream patched release is published.
4. **Container & CI hygiene:**
   - Keep [`Dockerfile`](Dockerfile) digest-pinned on `cgr.dev/chainguard/python` (`65532:65532`, read-only rootfs, `--no-build`, zero shells/`pip`/`ensurepip`) and Trivy strict (`ignore-unfixed: false`, zero `.trivyignore`).
   - Pin all `.github/workflows/**` actions to 40-char commit SHAs with Node 24+ runtimes, `persist-credentials: false`, and least-privilege `permissions`.
5. **Code quality & coverage:**
   - Maintain **100% docstring coverage** across `src/clinicalgpt/` and `scripts/`, **`100.00%` pytest statement and branch coverage**, and clean `mypy --strict src scripts tests`.

## Verification Gate (Run Before Every Final Response)

```bash
uv run --no-sync ruff format --check src tests scripts
uv run --no-sync ruff check src tests scripts
uv run --no-sync mypy --strict src scripts tests
uv run --no-sync --env-file .env.example clinicalgpt doctor --no-check-endpoints
uv run --no-sync pytest -m "not live" --cov=clinicalgpt --cov-branch --cov-report=term-missing --cov-fail-under=100
uv run --no-sync bandit -r src scripts
uv run --no-sync python scripts/verify-vendor.py
bash scripts/check-upstream-drift.sh --offline
uv run --no-sync python scripts/check-browser.py
```

Also run `actionlint`, `zizmor`, `qlty check`, `/home/_0x00syfer/.local/bin/codacy-analysis validate-configuration .`, and `/home/_0x00syfer/.local/bin/codacy-analysis analyze .` when touching workflows, JS/CSS/Markdown, or repo config. Never claim checks passed unless executed after your final edit with zero failures.
