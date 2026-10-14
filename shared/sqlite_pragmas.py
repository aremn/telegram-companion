from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine


def configure_sqlite_pragmas_for_engine(sync_engine: Engine) -> None:
    if sync_engine.dialect.name != "sqlite":
        return

    @event.listens_for(sync_engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection: Any, connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")

            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA cache_size=-20000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA auto_vacuum=INCREMENTAL")
            cursor.execute("PRAGMA temp_store=MEMORY")
            cursor.execute("PRAGMA mmap_size=2147483648")
            cursor.execute("PRAGMA page_size=8192")
        finally:
            cursor.close()
