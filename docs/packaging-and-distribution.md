# Packaging, Bootstrap & Distribution (`main-alt`)

This guide explains how ClinicalGPT (`main-alt`) is packaged, bootstrapped, verified, updated, and safely uninstalled across local, container, and CI environments without publishing unrequested external releases.

## 1. Layered Packaging Architecture

ClinicalGPT separates runtime, development, quality assurance, and AI-agent automation into four distinct layers:

| Layer | Primary Files & Formats | Purpose & Boundary |
| :--- | :--- | :--- |
| **1. Production / Runtime** | [`pyproject.toml`](../pyproject.toml), [`uv.lock`](../uv.lock), [`models.toml`](../models.toml) (bundled into wheels as `clinicalgpt/_models.toml`), [`Dockerfile`](../Dockerfile), [`docker-compose.yml`](../docker-compose.yml) | Ships the FastAPI/Typer package (`clinicalgpt`), self-hosted SHA-384 frontend assets, and digest-pinned Chainguard Wolfi (`65532:65532`) runtime container with `read_only: true`, zero shells/`pip`/`ensurepip`, and fail-closed OIDC on non-loopback binds. |
| **2. Development** | [`.devcontainer/Dockerfile.dev`](../.devcontainer/Dockerfile.dev), [`.devcontainer/devcontainer.json`](../.devcontainer/devcontainer.json), [`compose.dev.yml`](../compose.dev.yml), [`scripts/bootstrap.sh`](../scripts/bootstrap.sh) | Reproducible non-root (`vscode`, `1000:1000`) interactive workspace with `uv`, `git`, `shellcheck`, and pre-owned `/workspace/.venv`, kept strictly separate from the hardened production `Dockerfile`. |
| **3. QA / Testing & Release Staging** | [`tests/`](../tests/), [`scripts/package-release.py`](../scripts/package-release.py), [`scripts/verify-vendor.py`](../scripts/verify-vendor.py), [`scripts/check-browser.py`](../scripts/check-browser.py), [`scripts/check-upstream-drift.sh`](../scripts/check-upstream-drift.sh), [`.github/workflows/release-package.yml`](../.github/workflows/release-package.yml) | Builds deterministic wheels/sdists, CycloneDX 1.5 SBOMs, `requirements-runtime.txt`, `packaging-manifest.json`, and `SHA256SUMS`; runs clean-env wheel smoke checks, 100% statement/branch coverage tests, SAST/SCA, and stages CI artifacts without auto-publishing. |
| **4. Sanitized AI Agent / Automation** | [`AGENTS.md`](../AGENTS.md), [`.agents/templates/`](../.agents/templates/README.md), [`.agents/rules/graphify.md`](../.agents/rules/graphify.md), [`.gitar/`](../.gitar/review/clinicalgpt-invariants.md), [`.github/copilot-instructions.md`](../.github/copilot-instructions.md) | Repository-tracked instructions and zero-secret MCP/skill templates. Excludes host-local `~/.gemini/`, `graphify-out/`, `.qlty/` caches, and `.codacy/generated/`. See the [AI agent setup guide](ai-agent-setup.md). |

---

## 2. System & Dependency Requirements

- **Python**: `>=3.12,<3.16` supported (`3.15` pinned in [`.python-version`](../.python-version) as the Single Source of Truth for CI, Docker, and development).
- **Package manager**: [`uv`](https://docs.astral.sh/uv/getting-started/installation/) (`0.14.0` in CI/containers) consuming the frozen [`uv.lock`](../uv.lock) lockfile. Standard `pip` / `venv` is supported for wheel installation when `uv` is absent.
- **Optional Python extras** (defined in [`pyproject.toml`](../pyproject.toml)):
  - `local-torch`: `torch`, `transformers`, `accelerate`, `safetensors`, `numpy`, `sentence-transformers`, `openmed` for Mode B embedded inference (`local_transformers`), local Granite Docling VLM OCR, and local BioNER/embeddings.
  - `office`: `docling` for `.docx`, `.pptx`, and `.xlsx` conversion via `/api/v1/documents`.
  - `dev`: `pytest`, `pytest-asyncio`, `pytest-cov`, `ruff`, `mypy`, `bandit`, `pip-audit`, `types-defusedxml`.
  - `browser`: `playwright` for desktop/mobile Chromium verification (`scripts/check-browser.py`).
- **Container & GPU tooling (optional)**:
  - Docker Engine + Docker Compose v2 **or** rootless Podman + `podman compose` for [`docker-compose.yml`](../docker-compose.yml), [`compose.dev.yml`](../compose.dev.yml), and [`.devcontainer/`](../.devcontainer/devcontainer.json).
  - NVIDIA GPU driver + NVIDIA Container Toolkit (for `docker compose --profile local-gpu`), ROCm, or Apple MPS when running local inference workloads.

---

## 3. Non-Bundleable External Requirements

The following assets **cannot** be legally, securely, or technically bundled into wheels, sdists, container images, or repository templates and must be provisioned by the operator:

| Category | Examples | Why Not Bundled & Operator Action |
| :--- | :--- | :--- |
| **Model Weights & Terms** | Hugging Face checkpoints pinned in [`models.toml`](../models.toml) (including gated Google HAI-DEF `medgemma-*` and `medsiglip-448`) | Multi-GB weights exceed package/image bounds and gated HAI-DEF models require upstream Hugging Face account click-through and compliance with Google HAI-DEF Section 3.2 pass-through terms (see [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md)). Pre-populate `HF_HOME` (e.g., `./hf_cache`) or set `HF_TOKEN`, or select ungated `CLINICALGPT_MODEL_PROFILE=local_8_16gb_apache`. |
| **External Inference Engines** | `llama-server`, `vLLM`, `SGLang` | Mode B default (`local_openai`) connects to an operator-managed OpenAI-compatible endpoint (`CLINICALGPT_LOCAL_OPENAI_BASE_URL`) or the optional `local-gpu` `llama-server` Compose sidecar. |
| **Credentials & Cryptographic Keys** | `HF_TOKEN` / `CLINICALGPT_HF_TOKEN`, `NCBI_API_KEY`, `CLINICALGPT_OIDC_*`, `CLINICALGPT_MASTER_KEY`, `CLINICALGPT_KEYRING_JSON` | Secrets are never committed or baked into images; provide via environment variables or `.env` (copied from [`.env.example`](../.env.example)). |
| **Container Runtimes & GPU Drivers** | `docker`, `podman`, Buildx, NVIDIA/ROCm kernel drivers | Host OS kernel/runtime prerequisites outside Python/OCI application bundles. |
| **Browser & Docling Runtime Downloads** | Playwright headless Chromium shell (`playwright install --with-deps --only-shell chromium`), optional Docling model artifacts | Downloaded on demand into user cache directories when running browser E2E checks or `[office]` conversion. |
| **Host-Local AI Agent State** | `~/.gemini/` session history/credentials, `graphify-out/`, `.qlty/` caches, `.codacy/generated/` | Machine-local and potentially sensitive; kept outside source control and replaced by sanitized templates in [`.agents/templates/`](../.agents/templates/README.md). |

---

## 4. Bootstrap, Clean-Environment Install, Update & Uninstall

### 4.1 Single-Command Bootstrap (`scripts/bootstrap.sh`)

[`scripts/bootstrap.sh`](../scripts/bootstrap.sh) provides idempotent setup, verification, update, and safe uninstall across isolated prefixes using `UV_PROJECT_ENVIRONMENT` so installing into a custom `--prefix` never mutates an existing `.venv`:

```bash
# 1. Developer environment (locked deps + dev extra)
bash scripts/bootstrap.sh --mode dev --init-env --verify

# 2. Deterministic offline/CPU mock runtime (no dev tools, sets mock mode in new .env)
bash scripts/bootstrap.sh --mode mock --init-env --verify

# 3. Runtime environment with optional extras (e.g., local-torch and office)
bash scripts/bootstrap.sh --mode runtime --extras local-torch,office --verify

# 4. Clean-environment wheel install into an isolated prefix (defaults to .venv-dist)
bash scripts/bootstrap.sh --mode wheel --prefix /tmp/clinicalgpt-wheel-env --verify
```

Supported flags:

- `--mode <dev|runtime|wheel|mock>`: selects `uv sync --frozen --extra dev` (`dev`), `uv sync --frozen --no-dev` (`runtime`/`mock`), or wheel installation via `uv pip install` with `python3 -m venv` + `pip` fallback (`wheel`).
- `--extras <csv>`: comma-separated optional extras (`local-torch`, `office`, `browser`, `dev`).
- `--prefix <dir>`: target virtual environment directory (default `.venv` for `dev`/`runtime`/`mock`; `.venv-dist` for `wheel`).
- `--wheel <path>`: explicit `.whl` path for `--mode wheel` (defaults to searching `dist/release/clinicalgpt-*.whl`, then `dist/clinicalgpt-*.whl`).
- `--init-env`: copies `.env.example` to `.env` **only if `.env` does not exist** (existing `.env` files are never overwritten). Outside a source checkout where `.env.example` is absent, `--init-env` fails with an actionable error.
- `--update`: re-syncs frozen dependencies or upgrades the installed wheel in `--prefix`.
- `--verify`: runs `clinicalgpt doctor --no-check-endpoints` and `CLINICALGPT_EXECUTION_MODE=mock clinicalgpt smoke` from `--prefix`.
- `--uninstall`: removes `--prefix` safely. Repo-local caches (`clinicalgpt clean --root "$REPO_ROOT" --no-dry-run`) are cleared before removing `--prefix` **only** when `--prefix` resolves to the repository `.venv` or when `--clean-caches` is explicitly passed. `.env`, `lancedb_data/`, `data/`, and `~/.cache/huggingface` are **never** deleted.
- `--dry-run`, `-h|--help`: print planned commands or usage without modifying the filesystem.

### 4.2 Direct Clean-Environment Wheel Build & Install

To build and test a standalone wheel without an editable checkout:

```bash
uv build --wheel --sdist --out-dir dist/release
python3 -m venv /tmp/clean-clinicalgpt
/tmp/clean-clinicalgpt/bin/pip install dist/release/clinicalgpt-*.whl
(
  cd /tmp/clean-clinicalgpt
  ./bin/clinicalgpt doctor --no-check-endpoints
  CLINICALGPT_EXECUTION_MODE=mock ./bin/clinicalgpt smoke
)
```

Built wheels embed `models.toml` as `clinicalgpt/_models.toml` via `[tool.hatch.build.targets.wheel.force-include]`, and [`load_models_manifest`](../src/clinicalgpt/config/defaults.py) falls back to that bundled file **only** when the caller leaves `CLINICALGPT_MODELS_MANIFEST` at the default `models.toml` and no `models.toml` exists in the current working directory. Setting an explicit missing `CLINICALGPT_MODELS_MANIFEST=/path/to/missing.toml` still fails closed with `FileNotFoundError`.

### 4.3 Development Container & Compose Workspaces

- **Production container (`docker-compose.yml`)**: builds the hardened Chainguard Wolfi image (`65532:65532`) and binds `0.0.0.0` behind Docker NAT, so it intentionally requires `CLINICALGPT_AUTH_MODE=oidc` and `CLINICALGPT_OIDC_*` in `.env` (see [deployment modes](deployment-modes.md)).
- **Development container (`compose.dev.yml` / `.devcontainer/`)**: provides an interactive `vscode` (`1000:1000`) container running `sleep infinity` with a pre-owned `/workspace/.venv` volume for local `pytest`, `ruff`, `mypy`, and loopback `127.0.0.1:8000` testing:

```bash
docker compose -f compose.dev.yml up -d --build
docker compose -f compose.dev.yml exec clinicalgpt-dev uv sync --frozen --extra dev
docker compose -f compose.dev.yml exec clinicalgpt-dev uv run --no-sync pytest -m "not live"
```

> **Note:** Publishing port `8000` across container NAT (`0.0.0.0`) requires `CLINICALGPT_AUTH_MODE=oidc` and `CLINICALGPT_OIDC_*` just like `docker-compose.yml`.

### 4.4 Update & Safe Uninstall

- **Update source checkout**: `git pull --ff-only origin main-alt && bash scripts/bootstrap.sh --mode dev --update --verify`
- **Update installed wheel**: build or stage the newer `.whl`, then run `bash scripts/bootstrap.sh --mode wheel --wheel <new.whl> --prefix <dir> --update --verify`
- **Uninstall**:

```bash
# Removes only the managed virtual environment prefix (preserves .env, data/, lancedb_data/, HF cache)
bash scripts/bootstrap.sh --prefix .venv-dist --uninstall

# Also clear repo-local Python/pytest/ruff/mypy caches when tearing down a dev checkout
bash scripts/bootstrap.sh --prefix .venv --uninstall --clean-caches
```

---

## 5. Release Staging, SBOMs, Checksums & Quality Gates

### 5.1 Local Release Staging (`scripts/package-release.py`)

[`scripts/package-release.py`](../scripts/package-release.py) generates a verifiable local release bundle under `dist/release` (never pushing to PyPI, GHCR, or GitHub Releases):

```bash
uv run --no-sync python scripts/package-release.py --out-dir dist/release --smoke-wheel
```

Staged artifacts in `dist/release/`:

1. `clinicalgpt-<version>-py3-none-any.whl` and `clinicalgpt-<version>.tar.gz` (`uv build`), verified to contain `clinicalgpt/_models.toml` + `clinicalgpt/static/vendor/vendor-manifest.json` in the wheel and `models.toml`, `uv.lock`, `.python-version`, `README.md`, `LICENSE`, `LICENSE-APACHE`, `NOTICE`, and `THIRD_PARTY_NOTICES.md` in the sdist.
2. `clinicalgpt-python-sbom.cdx.json` — CycloneDX 1.5 SBOM for locked runtime dependencies (`uv export --frozen --no-dev --format cyclonedx1.5`).
3. `clinicalgpt-python-all-extras-sbom.cdx.json` — CycloneDX 1.5 SBOM including all optional extras (`uv export --frozen --all-extras --no-dev --format cyclonedx1.5`).
4. `requirements-runtime.txt` — hash-pinned runtime export (`uv export --frozen --no-dev --no-emit-project --format requirements.txt`).
5. Read-only copies of `models.toml`, `.env.example`, `vendor-manifest.json`, `LICENSE`, `LICENSE-APACHE`, `NOTICE`, and `THIRD_PARTY_NOTICES.md`.
6. `packaging-manifest.json` — structured metadata honoring `SOURCE_DATE_EPOCH`, recording package/Python versions, staged artifacts, host tool availability, and external non-bundleable requirements.
7. `SHA256SUMS` — sorted SHA-256 checksums for every staged artifact.

Verify an existing staged directory at any time:

```bash
(cd dist/release && sha256sum -c SHA256SUMS)
uv run --no-sync python scripts/package-release.py --out-dir dist/release --verify-only
```

Pass `--with-container` to additionally run an opt-in local OCI build check with `docker` or `podman` when available.

### 5.2 CI Artifact Staging (`.github/workflows/release-package.yml`)

On pushes and pull requests to **`main-alt`** (and manual `workflow_dispatch`), [`.github/workflows/release-package.yml`](../.github/workflows/release-package.yml):

- Runs with least-privilege `permissions: contents: read` and SHA-pinned Node 24+ actions (`persist-credentials: false`).
- Installs locked `dev` dependencies via `uv sync --frozen --extra dev`.
- Executes `scripts/package-release.py --out-dir dist/release --smoke-wheel`.
- Re-verifies `SHA256SUMS` and `--verify-only`.
- Uploads `dist/release/**` as the workflow artifact `clinicalgpt-staged-release` (`retention-days: 30`) without publishing to any external package index or container registry.

### 5.3 Full Verification & Quality Gate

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
shellcheck scripts/*.sh
actionlint
zizmor --offline .github/workflows/
```

---

## 6. Troubleshooting & Known Limitations

| Issue / Limitation | Details & Resolution |
| :--- | :--- |
| **`pillow 13.0.0` advisory (`CVE-2026-137940` / `GHSA-rr9w-vmjp-9cg9`)** | Intentionally **unsuppressed** in `pip-audit --strict` and `osv-scanner` until an upstream fixed Pillow release ships. ClinicalGPT rejects TIFF uploads at the magic-byte gate and never calls `PIL.ImageMath`. |
| **Wheel vs editable `models.toml` resolution** | Editable installs (`uv sync`) read `./models.toml` from the repository root; installed wheels outside the repo fall back to bundled `clinicalgpt/_models.toml` unless `CLINICALGPT_MODELS_MANIFEST` is explicitly set. |
| **Offline wheel smoke on air-gapped hosts** | Installing a `.whl` with dependencies requires either network access or a pre-populated `uv`/pip wheel cache; use `--mode mock` (`uv sync --frozen --no-dev`) for locked offline checkout runs. |
| **OCR or Office uploads return `text_layer_only` / `415`** | Install `--extras local-torch` for in-process Granite Docling VLM OCR and `--extras office` for `.docx`/`.pptx`/`.xlsx` support. TIFF uploads are always rejected. |
| **`docker` unavailable on Podman-only hosts** | Use `podman` / `podman compose` locally (`podman compose -f compose.dev.yml up -d --build`). OCI container scans (`syft`, `trivy`) run automatically in [`.github/workflows/container.yml`](../.github/workflows/container.yml). |
| **Non-loopback startup fails closed** | Binding `0.0.0.0` or non-loopback hosts requires `CLINICALGPT_AUTH_MODE=oidc` and valid `CLINICALGPT_OIDC_*` settings. |

---

## 7. Security & Dual Licensing Summary

- **Security posture**: loopback default (`local_loopback`), mandatory OIDC PKCE (`S256`) + JWKS + CSRF on networked hosts, `SafeEgressClient` HTTPS port `443` allowlist with DNS IP pinning, ephemeral in-memory browser history with opt-in AES-256-GCM + HKDF-SHA256 SQLite persistence, strict self-hosted CSP (`verify-vendor.py`), deterministic emergency red-flag detection, citation grounding (`verify_cited_ids`), and OCR numeric verification warnings. See the [security model](security-model.md) and [clinical safety guide](clinical-safety.md).
- **Dual licensing**: original pre-`main-alt` material is dedicated under **CC0-1.0 Universal** ([`LICENSE`](../LICENSE)). Newly authored `main-alt` source, tests, scripts, packaging templates, and CI workflows are licensed under **Apache-2.0** ([`LICENSE-APACHE`](../LICENSE-APACHE)). Third-party notices and Google HAI-DEF Section 3.2 pass-through terms are recorded in [`NOTICE`](../NOTICE) and [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md).
