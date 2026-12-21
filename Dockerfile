# syntax=docker/dockerfile:1.7
# Hardened multi-stage Dockerfile for ClinicalGPT (branch: main-alt)
#
# SSOT notes:
# - PYTHON_VERSION matches .python-version (verified by scripts/check-upstream-drift.sh --offline).
# - Base image digests fetched live from Docker Hub and GHCR on 2026-12-21:
#     python:3.13-slim-trixie (Debian 13.8) -> sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534
#     ghcr.io/astral-sh/uv:0.14.0 -> sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f
# - Zero compilers, git, curl, wget, java, poppler, tesseract, or pip/ensurepip in the runtime stage.
# - Zero secrets or HF_TOKEN in ARG/ENV/layers.

ARG PYTHON_VERSION=3.13
ARG UV_VERSION=0.14.0

FROM ghcr.io/astral-sh/uv:${UV_VERSION}@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv-bin

# ---------------------------------------------------------------------------
# Stage 1: Dependency & package builder (never shipped in final image)
# ---------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

COPY --from=uv-bin /uv /uvx /bin/

WORKDIR /build

# Install locked runtime dependencies first for optimal layer caching
COPY pyproject.toml uv.lock .python-version README.md LICENSE LICENSE-APACHE NOTICE ./
RUN uv sync --frozen --no-dev --no-install-project --no-editable

# Copy application source and install non-editable wheel into /opt/venv
COPY src ./src
COPY models.toml ./models.toml
RUN uv sync --frozen --no-dev --no-editable

# ---------------------------------------------------------------------------
# Stage 2: Minimal non-root runtime (read-only rootfs compatible)
# ---------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-trixie@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS runtime

ARG PYTHON_VERSION=3.13

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}" \
    TMPDIR=/tmp \
    HF_HUB_OFFLINE=1

WORKDIR /app

# Create dedicated unprivileged user/group (UID/GID 10001) and remove unused pip/ensurepip
# (eliminates bundled pip 26.2.2 _vendor msgpack/urllib3/setuptools HIGH CVEs from runtime).
# Note: base image sets ENV PYTHON_VERSION=<major.minor.patch>, which shadows ARG PYTHON_VERSION,
# so derive major.minor directly from sys.version_info before removing pip/ensurepip.
RUN groupadd --system --gid 10001 appgroup \
    && useradd --system --uid 10001 --gid appgroup --home-dir /nonexistent --shell /usr/sbin/nologin appuser \
    && PY_MM="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" \
    && rm -rf "/usr/local/lib/python${PY_MM}/site-packages/pip" \
              "/usr/local/lib/python${PY_MM}/site-packages"/pip-*.dist-info \
              "/usr/local/lib/python${PY_MM}/ensurepip" \
              /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip* \
    && test ! -e "/usr/local/lib/python${PY_MM}/ensurepip" \
    && test ! -e "/usr/local/lib/python${PY_MM}/site-packages/pip" \
    && test -z "$(ls -A /usr/local/bin/pip* 2>/dev/null || true)"

# Copy only the locked virtualenv and read-only runtime manifests/licenses
COPY --from=builder --chown=root:root /opt/venv /opt/venv
COPY --chown=root:root models.toml LICENSE LICENSE-APACHE NOTICE THIRD_PARTY_NOTICES.md ./

# Run strictly as non-root; application code and /opt/venv stay root-owned & immutable
USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=3)"]

# Exec-form entrypoint; bind 127.0.0.1:8000 on host (docker-compose.yml) and enable OIDC for networked access.
ENTRYPOINT ["uvicorn", "clinicalgpt.main:app", "--host", "0.0.0.0", "--port", "8000"]
