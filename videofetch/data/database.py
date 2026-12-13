"""SQLite persistence for download history and application settings."""
from __future__ import annotations
import sqlite3
from pathlib import Path
from typing import Any

class DownloadDatabase:
    """Small SQLite repository; each operation uses its own connection."""
    def __init__(self, database_path: str | Path) -> None:
        self.path = Path(database_path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()
    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection
    def initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("""CREATE TABLE IF NOT EXISTS downloads (
                download_id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT,
                download_type TEXT NOT NULL, quality TEXT NOT NULL, output_dir TEXT NOT NULL,
                filepath TEXT, state TEXT NOT NULL, error TEXT, error_type TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            connection.execute("""CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY, value TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    def save_download(self, record: Any) -> None:
        result = getattr(record, "result", None)
        values = (record.download_id, record.url, getattr(result, "title", None) if result else None,
            record.download_type, record.quality, record.output_dir,
            getattr(result, "filepath", None) if result else None,
            getattr(record.state, "value", str(record.state)), record.error, record.error_type)
        with self._connect() as connection:
            connection.execute("""INSERT INTO downloads
                (download_id,url,title,download_type,quality,output_dir,filepath,state,error,error_type)
                VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(download_id) DO UPDATE SET
                title=excluded.title, filepath=excluded.filepath, state=excluded.state,
                error=excluded.error, error_type=excluded.error_type, updated_at=CURRENT_TIMESTAMP""", values)
    def list_downloads(self, limit: int = 500) -> list[dict[str, Any]]:
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM downloads ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]
    def delete_download(self, download_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM downloads WHERE download_id=?", (download_id,))
            return cursor.rowcount > 0
    def clear_history(self) -> int:
        with self._connect() as connection:
            return connection.execute("DELETE FROM downloads").rowcount
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._connect() as connection:
            row = connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default
    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as connection:
            connection.execute("""INSERT INTO settings(key,value) VALUES(?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP""", (key, value))
