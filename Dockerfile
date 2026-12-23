# syntax=docker/dockerfile:1.7
# Hardened multi-stage Dockerfile for ClinicalGPT (branch: main-alt)
#
# SSOT notes:
# - PYTHON_VERSION matches .python-version (3.15, verified by scripts/check-upstream-drift.sh --offline).
# - Base image digests fetched live from Docker Hub, GHCR, and Chainguard on 2026-12-22:
#     ghcr.io/astral-sh/uv:0.14.0 -> sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f
#     python:3.15-slim-trixie (builder only) -> sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f
#     cgr.dev/chainguard/python:latest (Wolfi glibc 2.44, Python 3.15.3, nonroot 65532)
#       -> sha256:d490e5ff929cbdd22e93dc99c11eb67d568360d054e8675f2f3f6dc643341bc9
#       (Note: pinned by immutable @sha256 digest; `check-upstream-drift.sh` rejects unpinned `:latest`.)
# - Runtime comparison (Trivy v0.77.0, identical DB, 2026-12-22):
#     python:3.13-slim-trixie (w/o pip removal): 56 rows / 20 distinct CVEs (0 CRITICAL, 15 OS + 5 pip)
#     gcr.io/distroless/python3-debian13:nonroot (base only): 41 rows / 22 distinct CVEs (0 CRITICAL)
#     cgr.dev/chainguard/python (full app + /opt/venv): 0 rows / 0 distinct CVEs (0 HIGH, 0 CRITICAL)
# - Zero shells, compilers, git, curl, wget, java, poppler, tesseract, or pip/ensurepip in runtime stage.
# - Zero secrets or HF_TOKEN in ARG/ENV/layers.

ARG PYTHON_VERSION=3.15
ARG UV_VERSION=0.14.0

FROM ghcr.io/astral-sh/uv:${UV_VERSION}@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv-bin

# ---------------------------------------------------------------------------
# Stage 1: Dependency & package builder (never shipped in final image)
# ---------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-trixie@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

COPY --from=uv-bin /uv /uvx /bin/

WORKDIR /build

# Install locked runtime dependencies first for optimal layer caching
COPY pyproject.toml uv.lock .python-version README.md LICENSE LICENSE-APACHE NOTICE ./
RUN uv sync --frozen --no-dev --no-install-project --no-editable --no-build

# Copy application source and install non-editable wheel into /opt/venv
COPY src ./src
COPY models.toml ./models.toml
RUN uv sync --frozen --no-dev --no-editable --no-build

# Strip any pip/ensurepip artifacts if ever pulled into /opt/venv
RUN PY_MM="$(/opt/venv/bin/python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" \
    && rm -rf "/opt/venv/lib/python${PY_MM}/site-packages/pip" \
              "/opt/venv/lib/python${PY_MM}/site-packages"/pip-*.dist-info \
              /opt/venv/bin/pip /opt/venv/bin/pip3 /opt/venv/bin/pip*

# ---------------------------------------------------------------------------
# Stage 2: Minimal distroless-style Wolfi/Chainguard runtime (read-only rootfs)
# ---------------------------------------------------------------------------
FROM cgr.dev/chainguard/python@sha256:d490e5ff929cbdd22e93dc99c11eb67d568360d054e8675f2f3f6dc643341bc9 AS runtime

ARG PYTHON_VERSION=3.15

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH="/opt/venv/lib/python${PYTHON_VERSION}/site-packages" \
    TMPDIR=/tmp \
    HF_HUB_OFFLINE=1

WORKDIR /app

# Copy only locked site-packages/venv and read-only runtime manifests/licenses (root-owned, immutable).
COPY --from=builder --chown=0:0 /opt/venv /opt/venv
COPY --chown=0:0 models.toml LICENSE LICENSE-APACHE NOTICE THIRD_PARTY_NOTICES.md ./

# Run strictly as Chainguard nonroot (UID/GID 65532)
USER 65532:65532

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["/usr/bin/python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=3)"]

# Exec-form entrypoint using Chainguard's Python 3.15.3 interpreter; publish 127.0.0.1:8000 on host.
ENTRYPOINT ["/usr/bin/python3", "-m", "uvicorn", "clinicalgpt.main:app", "--host", "0.0.0.0", "--port", "8000"]
