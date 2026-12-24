FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STREAMLIT_SERVER_PORT=8501 \
    STREAMLIT_BROWSER_GATHERUSAGESTATS=false

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra admin --no-install-project

COPY . .

RUN uv sync --frozen --no-dev --extra admin

EXPOSE 8501

CMD ["uv", "run", "--no-sync", "streamlit", "run", "admin/app/streamlit_app.py", "--server.port=8501", "--server.headless=true"]
