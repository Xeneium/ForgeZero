# ForgeZero Phase 1 CPU-Only Sandbox Image
# Base image pinned to verified sha256 digest from Docker Desktop build/inspect.
ARG BASE_IMAGE=python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
FROM ${BASE_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Install exact pinned verification tools matching uv.lock (no GPU/CUDA packages, no secrets)
RUN pip install --no-cache-dir "pytest==9.2.0" "ruff==0.17.7" \
    && useradd --uid 65532 --create-home --home-dir /tmp --shell /usr/sbin/nologin sandbox

WORKDIR /workspace
USER 65532:65532
