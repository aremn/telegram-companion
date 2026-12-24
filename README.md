# Telegram companion

R&D prototype of a stateful conversational agent on Gemini with an async Python backend. It explores which techniques make a conversation with an AI feel human. The agent remembers people, plans its own actions and can write first.

## How it works

```mermaid
flowchart LR
    U[Telegram message] --> H[Handler]
    H --> P[(PostgreSQL)]
    P --> W[Reply worker]
    W --> M[Gemini]
    M -->|lookups| T[Older messages and web search]
    T --> M
    M -->|actions| A[Validated actions]
    A --> U
    B[Task and persona workers] --> P
```

- **Actions are typed.** The model cannot return free text. Each step is either a request to look something up or a list built from 18 Pydantic action types: text, voice, reaction, edit, wait, schedule a task, remember a fact and others. Unknown or incomplete actions are rejected.
- **Replies are separate from messages.** Handlers save messages and workers answer them, so several quick messages can get one reply.
- **Workers claim work atomically.** Two processes that overlap during a restart do not answer the same message or send the same scheduled one twice. Tests run them in parallel on PostgreSQL.
- **The model cannot change routing.** It may save user preferences, but not the ones that choose the target chat or the files the bot reads.
- **Memory has layers.** The last 60 messages, saved facts and events are always in the context. Older messages are searched only when the user refers to them. Saving something is an action next to the reply, so it adds no extra request.
- **Lookups are part of the answer schema, not declared functions.** With declared functions `gemini-3-flash-preview` searched the web even in reply to "bye". As a variant of the structured answer, in 18 live replies it searched only when asked about the weather, and the others took 0.7 to 1.5 seconds.
- **The relationship changes.** After each exchange a small model scores closeness, trust and affection. One message moves a stranger by at most one point up. The scores decide the stage, and each stage unlocks new quests.
- **Bot-to-bot mode** runs two instances against each other to expose loops and repetition without real users. Only the accounts in `ADMIN_TELEGRAM_IDS` can start it.

Python 3.13, aiogram, SQLAlchemy, PostgreSQL, Alembic, Gemini and Streamlit.

## Which techniques work

[`evals/techniques.py`](evals/techniques.py) takes one technique out of the prompt and lets both versions answer the same 12 conversations, twice each. A judge model reads the two without knowing which is which, in both orders, and says where the bot seems more like a person.

| Compared with the full bot | Judge prefers the full bot | Wins, draws, losses | p | Replies with a question |
| --- | --- | --- | --- | --- |
| The same bot again (control) | 46% | 6, 10, 8 | 0.79 | 26% |
| No style rules | 69% | 14, 5, 5 | 0.06 | 56% |
| No persona | 21% | 2, 6, 16 | 0.001 | 27% |
| No current activity | 48% | 8, 7, 9 | 1.00 | 33% |

- The control is close to a draw, so the judge does not prefer a version by itself.
- Style rules halve the number of questions, from 56% to 27% of replies. The judge probably likes that, but 24 pairs are too few to be sure.
- What the persona "does right now" makes no difference that the judge can see.
- **The persona makes the bot seem less human.** Which part of it costs the most is not measured yet. One part stays whatever the score: asked "are you a bot?", the version with the persona admits it and the version without it denies it. That question is in only 2 of the 24 pairs, so it does not explain the result.

One chat model, one judge model, no human raters. The conversations are short, in Russian, and the user's lines are fixed. All replies are in [`evals/results.json`](evals/results.json).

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
| `evals/` | The comparison of techniques |
| `admin/` | Conversation and task administration |

## Limits

- A scheduled message is sent at most once. If the process dies while sending it, it is not repeated.
- When the bot stops, it finishes the replies in progress. After a crash an unfinished reply is not repeated: the user gets an answer to the next message. Messages sent while the bot was off are skipped.
- If scoring an exchange fails, the reply is still sent, the error is logged and the scores stay as they were.
- Personas and prompts are in Russian.
- The bundled personas are demo characters. They say they are an AI when asked.
