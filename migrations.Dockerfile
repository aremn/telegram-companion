FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra migrations --no-install-project

COPY shared/ ./shared/
COPY alembic/ ./alembic/
COPY alembic.ini ./

CMD ["uv", "run", "--no-sync", "alembic", "upgrade", "head"]
