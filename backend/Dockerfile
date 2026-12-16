FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv
WORKDIR /app/backend
COPY backend/pyproject.toml ./
RUN uv sync --no-dev --no-install-project
COPY backend/app ./app
COPY frontend /app/frontend
RUN useradd --system --uid 10001 cmms && mkdir -p /data/files && chown cmms /data/files
USER cmms
EXPOSE 8710
CMD ["uv", "run", "--no-dev", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8710", "--proxy-headers"]
