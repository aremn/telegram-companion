FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential python3-dev \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY pyproject.toml uv.lock* README.md ./
RUN uv sync --frozen --no-dev --extra migrations --no-install-project

COPY shared/ ./shared/
COPY alembic/ ./alembic/
COPY alembic.ini ./

CMD ["uv", "run", "--no-sync", "alembic", "upgrade", "head"]
