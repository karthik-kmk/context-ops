FROM ghcr.io/astral-sh/uv:0.13.10 AS uv

FROM python:3.12.16-slim-bookworm AS base
ENV PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
RUN groupadd --gid 10001 contextops \
    && useradd --uid 10001 --gid 10001 --create-home contextops

FROM base AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1
COPY pyproject.toml uv.lock ./
COPY src/ ./src/

FROM build AS development
COPY tests/ ./tests/
RUN uv sync --locked --no-editable \
    && chown contextops:contextops /app
USER contextops
CMD ["pytest"]

FROM development AS parser-development
USER root
RUN UV_HTTP_TIMEOUT=120 UV_CONCURRENT_DOWNLOADS=4 uv sync --locked --no-editable --extra ingestion-parser
USER contextops

FROM build AS runtime-build
RUN uv sync --locked --no-dev --no-editable

FROM build AS ingestion-build
RUN UV_HTTP_TIMEOUT=120 UV_CONCURRENT_DOWNLOADS=4 uv sync --locked --no-dev --no-editable --extra ingestion-parser

FROM base AS ingestion-runtime
COPY --from=ingestion-build /app/.venv /app/.venv
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
RUN install -d -o contextops -g contextops -m 0700 /var/lib/contextops/documents
USER contextops

FROM ingestion-runtime AS retrieval-runtime
EXPOSE 8000
CMD ["uvicorn", "contextops.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]

FROM base AS runtime
COPY --from=runtime-build /app/.venv /app/.venv
RUN install -d -o contextops -g contextops -m 0700 /var/lib/contextops/documents
USER contextops
EXPOSE 8000
CMD ["uvicorn", "contextops.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
