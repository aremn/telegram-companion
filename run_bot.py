import argparse
import os
from pathlib import Path

from dotenv import load_dotenv


def _build_db_url(value: str) -> str:
    if "://" in value:
        return value
    path = Path(value)
    if path.suffix.lower() != ".db":
        path = path.with_suffix(".db")
    if not path.is_absolute():
        path = Path("var") / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+aiosqlite:///{path.as_posix()}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch companion bot")
    parser.add_argument("-male", action="store_true", help="Use male persona variant")
    parser.add_argument("-female", action="store_true", help="Use female persona variant")
    parser.add_argument("-self-chat", action="store_true", help="Enable self-chat mode")
    parser.add_argument("-db", "-bd", dest="db", help="Database name/path or full DB URL")
    parser.add_argument("-env", dest="env_file", help="Path to .env file")
    args = parser.parse_args()

    if args.male and args.female:
        raise SystemExit("Choose either -male or -female, not both")

    if args.env_file:
        env_path = Path(args.env_file)
    elif args.male:
        env_path = Path(".env.male")
    elif args.female:
        env_path = Path(".env.female")
    else:
        env_path = Path(".env")

    if env_path.exists():
        load_dotenv(env_path, override=True)
        print(f"Loaded env from: {env_path}")
    else:
        load_dotenv(override=True)
        print(f"Warning: {env_path} not found, using default .env")

    if args.male:
        os.environ["BOT_PERSONA_VARIANT"] = "male"
    elif args.female:
        os.environ["BOT_PERSONA_VARIANT"] = "female"

    if args.self_chat:
        os.environ["BOT_SELF_CHAT_MODE"] = "true"

    if args.db:
        os.environ["DB_URL"] = _build_db_url(args.db)

    from bot.bot.main import run as run_bot

    run_bot()


if __name__ == "__main__":
    main()
