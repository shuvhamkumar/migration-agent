from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from migration_agent.state.models import (
    FileState,
    FileStatus,
    MigrationSession,
    SessionStatus,
)


class StateManager:
    """
    Persists migration sessions to SQLite so runs survive crashes/restarts.
    Uses stdlib sqlite3 directly — no SQLAlchemy required at runtime.
    """

    def __init__(self, db_url: str) -> None:
        import sqlite3

        if db_url.startswith("sqlite:///"):
            db_path = db_url[len("sqlite:///"):]
        else:
            db_path = db_url

        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db_path = db_path
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._migrate_schema()

    def _migrate_schema(self) -> None:
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                source_path TEXT NOT NULL,
                migration_target TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                state_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        self._conn.commit()

    def create_session(self, session: MigrationSession) -> MigrationSession:
        now = datetime.utcnow().isoformat()
        self._conn.execute(
            """
            INSERT INTO sessions (id, source_path, migration_target, status, state_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session.id,
                session.source_path,
                session.migration_target,
                session.status.value,
                json.dumps(session.model_dump()),
                now,
                now,
            ),
        )
        self._conn.commit()
        return session

    def load_session(self, session_id: str) -> MigrationSession | None:
        row = self._conn.execute(
            "SELECT state_json FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None:
            return None
        data = json.loads(row["state_json"])
        return MigrationSession.model_load(data)

    def save_session(self, session: MigrationSession) -> None:
        now = datetime.utcnow().isoformat()
        session.updated_at = datetime.utcnow()
        self._conn.execute(
            """
            UPDATE sessions
            SET status = ?, state_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                session.status.value,
                json.dumps(session.model_dump()),
                now,
                session.id,
            ),
        )
        self._conn.commit()

    def list_sessions(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT id, source_path, migration_target, status, created_at FROM sessions ORDER BY created_at DESC"
        ).fetchall()
        return [
            {
                "id": r["id"],
                "source_path": r["source_path"],
                "migration_target": r["migration_target"],
                "status": r["status"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def update_file_state(
        self, session: MigrationSession, file_path: str, file_state: FileState
    ) -> None:
        session.files[file_path] = file_state
        self.save_session(session)

    def mark_file_status(
        self, session: MigrationSession, file_path: str, status: FileStatus
    ) -> None:
        if file_path in session.files:
            session.files[file_path].status = status
            self.save_session(session)

    def close(self) -> None:
        self._conn.close()
