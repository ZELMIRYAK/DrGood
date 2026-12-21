from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class ConsultationStorage:
    """Simple SQLite store for user consultations and follow-up dialogue history."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS consultations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    consultation_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    model_used TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (consultation_id) REFERENCES consultations(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_consultations_user
                    ON consultations(user_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_messages_consultation
                    ON messages(consultation_id, id ASC);
                """
            )

    def start_consultation(self, user_id: int, summary: str) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO consultations (user_id, summary, created_at) VALUES (?, ?, ?)",
                (user_id, summary, now),
            )
            return int(cursor.lastrowid)

    def add_message(
        self,
        consultation_id: int,
        role: str,
        text: str,
        model_used: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO messages (consultation_id, role, text, model_used, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (consultation_id, role, text, model_used, now),
            )

    def get_latest_consultation_id(self, user_id: int) -> int | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM consultations WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
            return int(row["id"]) if row else None

    def get_consultation_summary(self, consultation_id: int) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT summary FROM consultations WHERE id = ?",
                (consultation_id,),
            ).fetchone()
            return str(row["summary"]) if row else None

    def get_history(self, consultation_id: int, limit: int = 12) -> list[dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, text FROM ("
                "  SELECT id, role, text FROM messages "
                "  WHERE consultation_id = ? ORDER BY id DESC LIMIT ?"
                ") ORDER BY id ASC",
                (consultation_id, limit),
            ).fetchall()
            return [{"role": str(r["role"]), "text": str(r["text"])} for r in rows]

    def get_recent_consultations(self, user_id: int, limit: int = 5) -> list[dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, summary, created_at FROM consultations "
                "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
            return [
                {
                    "id": str(r["id"]),
                    "summary": str(r["summary"]),
                    "created_at": str(r["created_at"]),
                }
                for r in rows
            ]
