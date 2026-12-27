# syntax=docker/dockerfile:1.7
# Hardened multi-stage Hugging Face Space Dockerfile for ClinicalGPT (branch: main-alt)
#
# Exact pinned digests matching root Dockerfile:
#   ghcr.io/astral-sh/uv:0.14.0 -> sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f
#   python:3.15-slim-trixie -> sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f
#   cgr.dev/chainguard/python -> sha256:d490e5ff929cbdd22e93dc99c11eb67d568360d054e8675f2f3f6dc643341bc9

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

COPY pyproject.toml uv.lock .python-version README.md LICENSE LICENSE-APACHE NOTICE ./
RUN uv sync --frozen --no-dev --no-install-project --no-editable --no-build

COPY src ./src
COPY models.toml ./models.toml
RUN uv sync --frozen --no-dev --no-editable --no-build

RUN PY_MM="$(/opt/venv/bin/python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" \
    && rm -rf "/opt/venv/lib/python${PY_MM}/site-packages/pip" \
              "/opt/venv/lib/python${PY_MM}/site-packages"/pip-*.dist-info \
              /opt/venv/bin/pip /opt/venv/bin/pip3 /opt/venv/bin/pip*

# ---------------------------------------------------------------------------
# Stage 2: Minimal Chainguard Wolfi runtime (read-only rootfs, nonroot 65532)
# ---------------------------------------------------------------------------
FROM cgr.dev/chainguard/python@sha256:d490e5ff929cbdd22e93dc99c11eb67d568360d054e8675f2f3f6dc643341bc9 AS runtime

ARG PYTHON_VERSION=3.15

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH="/opt/venv/lib/python${PYTHON_VERSION}/site-packages" \
    TMPDIR=/tmp \
    HF_HUB_OFFLINE=0 \
    CLINICALGPT_HOST=0.0.0.0 \
    CLINICALGPT_PORT=8000 \
    CLINICALGPT_AUTH_MODE=oidc \
    CLINICALGPT_SHOWCASE_MODE=true \
    CLINICALGPT_SHOWCASE_ALLOW_UPLOADS=false \
    CLINICALGPT_SHOWCASE_MAX_TOKENS=512 \
    CLINICALGPT_SHOWCASE_MOCK_FALLBACK=true \
    CLINICALGPT_EXECUTION_MODE=hf_router \
    CLINICALGPT_MODEL_PROFILE=remote_hf_router \
    CLINICALGPT_PERSISTENCE_ENABLED=false \
    CLINICALGPT_SEARCH_WEB_DEFAULT=false \
    CLINICALGPT_TRUST_PROXY_HEADERS=true \
    CLINICALGPT_RATE_LIMIT_RPM=20 \
    CLINICALGPT_LANCEDB_PATH=/tmp/lancedb_data

WORKDIR /app

COPY --from=builder --chown=0:0 /opt/venv /opt/venv
COPY --chown=0:0 models.toml LICENSE LICENSE-APACHE NOTICE THIRD_PARTY_NOTICES.md ./

USER 65532:65532

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["/usr/bin/python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=3)"]

ENTRYPOINT ["/usr/bin/python3", "-m", "uvicorn", "clinicalgpt.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
