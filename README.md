# Telegram companion

Stateful Telegram agent with conversation history, long-term memory, tool calls, background workers and a Streamlit admin panel.

Python, aiogram, SQLAlchemy, PostgreSQL and Gemini. Optional OpenAI and Replicate integrations provide additional media features.

## Run

Install Docker with Compose. Copy `.env.example` to `.env` and fill in the bot token, Gemini key, database password and admin password.

```sh
docker compose up --build
```

Migrations run before the bot starts. The admin panel is available at `http://localhost:8501`.

For local development, use Python 3.13 and uv:

```sh
uv sync --extra bot --extra admin --extra migrations --extra dev
uv run alembic upgrade head
uv run python run_bot.py
uv run python run_admin.py
```

Set `DB_URL` to your local PostgreSQL connection URL when running outside Docker.

## Code

- `bot/bot/`: Telegram handlers, workers and conversation logic.
- `bot/llm/`: model clients, prompts, response schemas and tools.
- `shared/`: database models, settings, persona and storage.
- `alembic/`: database migrations.
- `admin/`: conversation and task administration.

Runtime messages, memory files and media stay in the database and `var/`. They are excluded from Git.

```sh
uv run ruff check .
uv run ruff format --check .
uv run python -m unittest -v test_reset
```
