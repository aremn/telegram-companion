# Telegram companion

R&D prototype of a stateful conversational agent on Gemini with an async Python backend. It explores which techniques make a conversation with an AI feel human. The agent remembers people, plans its own actions and can write first.

## How it works

```mermaid
flowchart LR
    U[Telegram message] --> H[Handler]
    H --> P[(PostgreSQL)]
    P --> W[Reply worker]
    W --> M[Gemini]
    M -->|call_tool| T[Memory, profile, message search]
    T --> M
    M -->|return_response| A[Validated actions]
    A --> U
    B[Task and persona workers] --> P
```

- **Actions are typed.** The model cannot return free text. Each step is either tool calls or a list built from 16 Pydantic action types: text, voice, reaction, edit, wait, schedule a task and others. Unknown or incomplete actions are rejected.
- **Replies are separate from messages.** Handlers save messages and workers answer them, so several quick messages can get one reply.
- **Memory has layers.** Recent dialogue, saved facts, episodes and a user profile are fetched by tools when the model needs them.
- **Bot-to-bot mode** runs two instances against each other to expose loops and repetition without real users.

Python 3.13, aiogram, SQLAlchemy, PostgreSQL, Alembic, Gemini and Streamlit. OpenAI and Replicate are optional and add media features.

## Run

Copy `.env.example` to `.env` and fill in the bot token, Gemini key, database password and admin password.

```sh
docker compose up --build
```

Migrations run before the bot starts. The admin panel is at `http://localhost:8501`.

For local development with [uv](https://docs.astral.sh/uv/), set `DB_URL` to your database:

```sh
uv sync --extra bot --extra admin --extra migrations --extra dev
uv run alembic upgrade head
uv run python run_bot.py
uv run pytest
```

## Code

| Path | Contents |
| --- | --- |
| `bot/bot/` | Telegram handlers, workers and conversation logic |
| `bot/llm/` | Model clients, prompts, action schemas and tools |
| `shared/` | Database models, settings, personas and storage |
| `alembic/` | Migrations |
| `admin/` | Conversation and task administration |

## Limits

- Run one bot process. Workers do not lock tasks, so a second process could send the same scheduled message twice.
- Personas and prompts are in Russian.
- The bundled personas are demo characters. They say they are an AI when asked.
