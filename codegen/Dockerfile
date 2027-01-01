FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# inLUMEN's agents library (packages/agents), passed as the `agents` build
# context by docker-compose. Only its source is copied, not local virtualenvs.
COPY --from=agents pyproject.toml README.md /packages/agents/
COPY --from=agents src /packages/agents/src
COPY pyproject.toml uv.lock README.md /app/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY app /app/app
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

EXPOSE 8010

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010"]
