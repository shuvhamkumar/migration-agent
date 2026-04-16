from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

# ── SQLAlchemy ORM (imported lazily to allow use without sqlalchemy) ─────────

def _make_orm_base():
    try:
        from sqlalchemy import JSON, Column, DateTime, String
        from sqlalchemy.orm import DeclarativeBase

        class Base(DeclarativeBase):
            pass

        class SessionRow(Base):
            __tablename__ = "sessions"
            id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
            created_at = Column(DateTime, default=datetime.utcnow)
            updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
            source_path = Column(String, nullable=False)
            migration_target = Column(String, nullable=False)
            status = Column(String, default="pending")
            state_json = Column(JSON, default=dict)

        return Base, SessionRow
    except Exception:
        return None, None


Base, SessionRow = _make_orm_base()


# ── Plain-dataclass domain models (no Pydantic required) ─────────────────────

class FileStatus(str, Enum):
    PENDING = "pending"
    ANALYZING = "analyzing"
    GENERATING = "generating"
    TESTING = "testing"
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


class SessionStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    PARTIAL = "partial"


@dataclass
class TestResult:
    passed: int = 0
    failed: int = 0
    errors: int = 0
    duration: float = 0.0
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    failures: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class LLMMessage:
    role: str  # "user" | "assistant"
    content: str


@dataclass
class FileState:
    path: str
    status: FileStatus = FileStatus.PENDING
    iteration: int = 0
    original_code: str = ""
    generated_code: str = ""
    generated_tests: str = ""
    test_result: TestResult | None = None
    conversation_history: list[LLMMessage] = field(default_factory=list)
    error_log: list[str] = field(default_factory=list)
    confidence: float = 1.0


# ── Serialisation helpers for JSON persistence ────────────────────────────────

def _to_dict(obj: Any) -> Any:
    """Recursively convert dataclass instances to plain dicts for JSON storage."""
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, list):
        return [_to_dict(i) for i in obj]
    if isinstance(obj, dict):
        return {k: _to_dict(v) for k, v in obj.items()}
    if hasattr(obj, "__dataclass_fields__"):
        return {k: _to_dict(getattr(obj, k)) for k in obj.__dataclass_fields__}
    return obj


def _file_state_from_dict(d: dict) -> FileState:
    history = [LLMMessage(**m) for m in d.get("conversation_history", [])]
    tr_data = d.get("test_result")
    tr = TestResult(**tr_data) if tr_data else None
    return FileState(
        path=d["path"],
        status=FileStatus(d.get("status", "pending")),
        iteration=d.get("iteration", 0),
        original_code=d.get("original_code", ""),
        generated_code=d.get("generated_code", ""),
        generated_tests=d.get("generated_tests", ""),
        test_result=tr,
        conversation_history=history,
        error_log=d.get("error_log", []),
        confidence=d.get("confidence", 1.0),
    )


@dataclass
class MigrationSession:
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)
    source_path: str = ""
    migration_target: str = ""
    status: SessionStatus = SessionStatus.PENDING
    files: dict[str, FileState] = field(default_factory=dict)
    migration_plan: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def total_files(self) -> int:
        return len(self.files)

    @property
    def passed_files(self) -> int:
        return sum(1 for f in self.files.values() if f.status == FileStatus.PASSED)

    @property
    def failed_files(self) -> int:
        return sum(1 for f in self.files.values() if f.status == FileStatus.FAILED)

    @property
    def success_rate(self) -> float:
        if not self.total_files:
            return 0.0
        return self.passed_files / self.total_files

    def model_dump(self, mode: str = "python") -> dict:
        """Serialise to a plain dict suitable for JSON storage."""
        return _to_dict(self)

    @classmethod
    def model_load(cls, d: dict) -> "MigrationSession":
        """Deserialise from a plain dict (as stored in the DB)."""
        files = {k: _file_state_from_dict(v) for k, v in d.get("files", {}).items()}
        created = d.get("created_at")
        updated = d.get("updated_at")
        return cls(
            id=d["id"],
            created_at=datetime.fromisoformat(created) if isinstance(created, str) else (created or datetime.utcnow()),
            updated_at=datetime.fromisoformat(updated) if isinstance(updated, str) else (updated or datetime.utcnow()),
            source_path=d.get("source_path", ""),
            migration_target=d.get("migration_target", ""),
            status=SessionStatus(d.get("status", "pending")),
            files=files,
            migration_plan=d.get("migration_plan", []),
            stats=d.get("stats", {}),
        )
