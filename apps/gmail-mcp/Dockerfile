FROM ghcr.io/astral-sh/uv:0.13.10 AS uv
FROM python:3.12.16-slim-bookworm
WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
COPY --from=gmail_read . ./gmail_read/
COPY grants.py server.py read_tools.py write_tools.py reconcile.py ./
USER 10002:10002
CMD ["/app/.venv/bin/python", "-B", "server.py"]
