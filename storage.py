from __future__ import annotations

from contextlib import closing
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PendingVerification:
    chat_id: int
    user_id: int
    welcome_message_id: int | None
    chat_title: str
    created_at: int


class PendingStorage:
    """Хранилище ожидающих проверки пользователей и ID приветственных сообщений."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS pending_verifications (
                        chat_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        welcome_message_id INTEGER,
                        chat_title TEXT NOT NULL,
                        created_at INTEGER NOT NULL,
                        PRIMARY KEY (chat_id, user_id)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS verified_users (
                        chat_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        verified_at INTEGER NOT NULL,
                        PRIMARY KEY (chat_id, user_id)
                    )
                    """
                )

    def is_verified(self, chat_id: int, user_id: int) -> bool:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM verified_users
                WHERE chat_id = ? AND user_id = ?
                """,
                (chat_id, user_id),
            ).fetchone()
        return row is not None

    def mark_verified(self, chat_id: int, user_id: int) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO verified_users (chat_id, user_id, verified_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(chat_id, user_id) DO UPDATE SET
                        verified_at = excluded.verified_at
                    """,
                    (chat_id, user_id, int(time.time())),
                )

    def unmark_verified(self, chat_id: int, user_id: int) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "DELETE FROM verified_users WHERE chat_id = ? AND user_id = ?",
                    (chat_id, user_id),
                )

    def upsert(
        self,
        chat_id: int,
        user_id: int,
        welcome_message_id: int | None,
        chat_title: str,
    ) -> int | None:
        """Сохраняет новую запись и возвращает старый welcome_message_id (если был)."""
        with closing(self._connect()) as conn:
            with conn:
                row = conn.execute(
                    """
                    SELECT welcome_message_id
                    FROM pending_verifications
                    WHERE chat_id = ? AND user_id = ?
                    """,
                    (chat_id, user_id),
                ).fetchone()
                old_msg_id = row["welcome_message_id"] if row else None

                conn.execute(
                    """
                    INSERT INTO pending_verifications (chat_id, user_id, welcome_message_id, chat_title, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(chat_id, user_id) DO UPDATE SET
                        welcome_message_id = excluded.welcome_message_id,
                        chat_title = excluded.chat_title,
                        created_at = excluded.created_at
                    """,
                    (chat_id, user_id, welcome_message_id, chat_title, int(time.time())),
                )
                return old_msg_id

    def get(self, chat_id: int, user_id: int) -> PendingVerification | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT chat_id, user_id, welcome_message_id, chat_title, created_at
                FROM pending_verifications
                WHERE chat_id = ? AND user_id = ?
                """,
                (chat_id, user_id),
            ).fetchone()
        if not row:
            return None
        return PendingVerification(
            chat_id=row["chat_id"],
            user_id=row["user_id"],
            welcome_message_id=row["welcome_message_id"],
            chat_title=row["chat_title"],
            created_at=row["created_at"],
        )

    def get_latest_for_user(self, user_id: int) -> PendingVerification | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT chat_id, user_id, welcome_message_id, chat_title, created_at
                FROM pending_verifications
                WHERE user_id = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        if not row:
            return None
        return PendingVerification(
            chat_id=row["chat_id"],
            user_id=row["user_id"],
            welcome_message_id=row["welcome_message_id"],
            chat_title=row["chat_title"],
            created_at=row["created_at"],
        )

    def pop(self, chat_id: int, user_id: int) -> PendingVerification | None:
        with closing(self._connect()) as conn:
            with conn:
                row = conn.execute(
                    """
                    SELECT chat_id, user_id, welcome_message_id, chat_title, created_at
                    FROM pending_verifications
                    WHERE chat_id = ? AND user_id = ?
                    """,
                    (chat_id, user_id),
                ).fetchone()
                if not row:
                    return None
                conn.execute(
                    "DELETE FROM pending_verifications WHERE chat_id = ? AND user_id = ?",
                    (chat_id, user_id),
                )
        return PendingVerification(
            chat_id=row["chat_id"],
            user_id=row["user_id"],
            welcome_message_id=row["welcome_message_id"],
            chat_title=row["chat_title"],
            created_at=row["created_at"],
        )
