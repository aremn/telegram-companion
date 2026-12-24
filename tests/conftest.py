import os
import secrets

os.environ.setdefault("TELEGRAM_BOT_TOKEN", f"{123456789}:{secrets.token_urlsafe(27)}")
os.environ.setdefault("GEMINI_API_KEY", secrets.token_urlsafe(32))
os.environ.setdefault("DB_URL", "sqlite+aiosqlite:///:memory:")
