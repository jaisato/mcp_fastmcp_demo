# syntax=docker/dockerfile:1.7
# Imagen multi-stage:
#   base    -> sistema + usuario no-root
#   deps    -> venv con dependencias de runtime (uv.lock congelado)
#   dev     -> + dependencias de desarrollo/test; el código se monta por bind mount
#   runtime -> imagen de producción mínima (por defecto)
ARG PYTHON_IMAGE=python:3.12-slim-trixie

FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:${PATH}" \
    PYTHONPATH=/workspace
# pandoc -> DOCX; pango/harfbuzz -> WeasyPrint (PDF); curl -> HEALTHCHECK
# upgrade: la imagen oficial se reconstruye con retraso respecto a las actualizaciones de seguridad
# de Debian, y el job de Trivy falla ante cualquier CVE alta o crítica que ya tenga parche.
# OS_PATCH_DAY: los workflows pasan la fecha del día. Al cambiar, Buildx descarta la caché de esta
# capa y vuelve a aplicar los parches; sin ella, la caché de GHA reutilizaba la capa de apt durante
# semanas y el Trivy del nightly fallaba por CVE de curl que Debian ya había corregido (15-10-2026).
ARG OS_PATCH_DAY=unset
RUN echo "parches del SO: ${OS_PATCH_DAY}" \
    && apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl pandoc \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /bin/
ARG UID=10001
ARG GID=10001
RUN groupadd --gid "${GID}" app \
    && useradd --uid "${UID}" --gid "${GID}" --create-home --shell /bin/bash app \
    && mkdir -p /data /workspace \
    && chown app:app /data /workspace
WORKDIR /workspace

FROM base AS deps
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev

FROM deps AS dev
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project
COPY --chown=app:app . .
USER app
EXPOSE 8080
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--reload"]

FROM base AS runtime
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="repopulse" \
      org.opencontainers.image.description="Informes de ingeniería desde GitHub vía MCP, REST y panel web" \
      org.opencontainers.image.source="https://github.com/jaisato/mcp_fastmcp_demo" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
ENV APP_VERSION=${VERSION}
COPY --from=deps /opt/venv /opt/venv
COPY --chown=app:app alembic.ini pyproject.toml ./
COPY --chown=app:app migrations ./migrations
COPY --chown=app:app app ./app
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["curl", "-fsS", "http://127.0.0.1:8080/health"]
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips=*", "--no-server-header"]
