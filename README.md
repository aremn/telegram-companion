# Telegram companion

R&D prototype of a stateful conversational agent on Gemini with an async Python backend. It explores which techniques make a conversation with an AI feel human. The agent remembers people, plans its own actions and can write first.

## How it works

```mermaid
flowchart LR
    U[Telegram message] --> H[Handler]
    H --> P[(PostgreSQL)]
    P --> W[Reply worker]
    W --> M[Gemini]
    M -->|call_tool| T[Memory, profile, message and web search]
    T --> M
    M -->|return_response| A[Validated actions]
    A --> U
    B[Task and persona workers] --> P
```

- **Actions are typed.** The model cannot return free text. Each step is either tool calls or a list built from 16 Pydantic action types: text, voice, reaction, edit, wait, schedule a task and others. Unknown or incomplete actions are rejected.
- **Replies are separate from messages.** Handlers save messages and workers answer them, so several quick messages can get one reply.
- **Workers claim work atomically.** Two processes that overlap during a restart do not answer the same message or send the same scheduled one twice. Tests run them in parallel on PostgreSQL.
- **The model cannot change routing.** It may save user preferences, but not the ones that choose the target chat or the files the bot reads.
- **Memory has layers.** Recent dialogue, saved facts, episodes and a user profile are fetched by tools when the model needs them.
- **The relationship changes.** After each exchange a small model scores closeness, trust and affection. One message moves a stranger by at most one point up. The scores decide the stage, and each stage unlocks new quests.
- **Bot-to-bot mode** runs two instances against each other to expose loops and repetition without real users. Only the accounts in `ADMIN_TELEGRAM_IDS` can start it.

Python 3.13, aiogram, SQLAlchemy, PostgreSQL, Alembic, Gemini and Streamlit.

## Run

Copy `.env.example` to `.env` and fill in the bot token, Gemini key, database password and admin password.

```sh
docker compose up --build
```

Migrations run before the bot starts and also add the quests. A database made by an earlier version already has the tables: run `alembic stamp 0001` once, or `alembic stamp 0002` if you had also run `seed_quests.py`.

The bot uses five Gemini models, listed in [`bot/llm/models.py`](bot/llm/models.py). It checks them at startup and does not start if Google has shut one down. The admin panel is at `http://localhost:8501`.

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

- A scheduled message is sent at most once. If the process dies while sending it, it is not repeated.
- If scoring an exchange fails, the reply is still sent, the error is logged and the scores stay as they were.
- Personas and prompts are in Russian.
- The bundled personas are demo characters. They say they are an AI when asked.
