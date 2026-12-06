FROM cgr.dev/chainguard/wolfi-base@sha256:f451ed0bb366a673c00f8c785c525714aee443096c7e2376b7b98aa0b74c88d7
# Refresh OpenSSL inherited from the pinned base; apk add alone retains vulnerable base packages.
RUN apk add --no-cache \
    openssl-4.0-libcrypto=4.0.4-r0 openssl-4.0-libssl=4.0.4-r0 \
    python-3.12 \
    && mkdir -p /usr/local/bin \
    && ln -sf /usr/bin/python3.12 /usr/local/bin/python \
    && ln -sf /usr/bin/python3.12 /usr/local/bin/python3

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONNOUSERSITE=1 \
    GRAPHITI_TELEMETRY_ENABLED=false \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

ARG INSTALL_SEMANTIC=0

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.12.13@sha256:b485bd65cc2cf1c9a93b3554012c9c3778cf7b1b5fd3d3096ce9e1226c97e1e6,source=/uv,target=/bin/uv \
    if [ "$INSTALL_SEMANTIC" = "1" ]; then \
        uv sync --frozen --no-dev --no-install-project --no-editable --no-cache --extra semantic; \
    else \
        uv sync --frozen --no-dev --no-install-project --no-editable --no-cache; \
    fi
COPY app ./app
RUN --mount=from=ghcr.io/astral-sh/uv:0.12.13@sha256:b485bd65cc2cf1c9a93b3554012c9c3778cf7b1b5fd3d3096ce9e1226c97e1e6,source=/uv,target=/bin/uv \
    if [ "$INSTALL_SEMANTIC" = "1" ]; then \
        uv sync --frozen --no-dev --no-editable --no-cache --extra semantic; \
    else \
        uv sync --frozen --no-dev --no-editable --no-cache; \
    fi

USER 65534:65534

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--limit-concurrency", "32", "--timeout-keep-alive", "5"]
