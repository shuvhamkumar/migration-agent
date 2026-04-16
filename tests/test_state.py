from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from migration_agent.state.manager import StateManager
from migration_agent.state.models import (
    FileState,
    FileStatus,
    LLMMessage,
    MigrationSession,
    SessionStatus,
    TestResult,
)


@pytest.fixture
def manager(tmp_path):
    db_path = tmp_path / "test.db"
    return StateManager(f"sqlite:///{db_path}")


@pytest.fixture
def session():
    return MigrationSession(
        source_path="/tmp/my_project",
        migration_target="flask-to-fastapi",
    )


class TestStateManager:
    def test_create_and_load_session(self, manager, session):
        manager.create_session(session)
        loaded = manager.load_session(session.id)
        assert loaded is not None
        assert loaded.id == session.id
        assert loaded.migration_target == "flask-to-fastapi"

    def test_load_nonexistent_returns_none(self, manager):
        result = manager.load_session("nonexistent-id-xyz")
        assert result is None

    def test_save_session_updates_status(self, manager, session):
        manager.create_session(session)
        session.status = SessionStatus.RUNNING
        manager.save_session(session)
        loaded = manager.load_session(session.id)
        assert loaded.status == SessionStatus.RUNNING

    def test_update_file_state(self, manager, session):
        manager.create_session(session)
        file_state = FileState(
            path="app.py",
            original_code="from flask import Flask",
            status=FileStatus.PENDING,
        )
        session.files["app.py"] = file_state
        manager.update_file_state(session, "app.py", file_state)

        loaded = manager.load_session(session.id)
        assert "app.py" in loaded.files
        assert loaded.files["app.py"].path == "app.py"

    def test_mark_file_status(self, manager, session):
        file_state = FileState(path="app.py")
        session.files["app.py"] = file_state
        manager.create_session(session)
        manager.mark_file_status(session, "app.py", FileStatus.PASSED)
        loaded = manager.load_session(session.id)
        assert loaded.files["app.py"].status == FileStatus.PASSED

    def test_list_sessions(self, manager):
        s1 = MigrationSession(source_path="/a", migration_target="flask-to-fastapi")
        s2 = MigrationSession(source_path="/b", migration_target="python2-to-python3")
        manager.create_session(s1)
        manager.create_session(s2)
        sessions = manager.list_sessions()
        ids = [s["id"] for s in sessions]
        assert s1.id in ids
        assert s2.id in ids

    def test_session_persists_conversation_history(self, manager, session):
        file_state = FileState(path="app.py")
        file_state.conversation_history = [
            LLMMessage(role="user", content="migrate this"),
            LLMMessage(role="assistant", content="done"),
        ]
        session.files["app.py"] = file_state
        manager.create_session(session)

        loaded = manager.load_session(session.id)
        history = loaded.files["app.py"].conversation_history
        assert len(history) == 2
        assert history[0].role == "user"
        assert history[1].content == "done"

    def test_roundtrip_test_result(self, manager, session):
        file_state = FileState(path="app.py")
        file_state.test_result = TestResult(passed=3, failed=1, exit_code=1)
        session.files["app.py"] = file_state
        manager.create_session(session)

        loaded = manager.load_session(session.id)
        tr = loaded.files["app.py"].test_result
        assert tr is not None
        assert tr.passed == 3
        assert tr.failed == 1


class TestMigrationSessionModel:
    def test_success_rate_zero_files(self):
        s = MigrationSession()
        assert s.success_rate == 0.0

    def test_success_rate_partial(self):
        s = MigrationSession()
        s.files["a.py"] = FileState(path="a.py", status=FileStatus.PASSED)
        s.files["b.py"] = FileState(path="b.py", status=FileStatus.FAILED)
        assert s.success_rate == 0.5

    def test_success_rate_all_passed(self):
        s = MigrationSession()
        for i in range(4):
            s.files[f"f{i}.py"] = FileState(path=f"f{i}.py", status=FileStatus.PASSED)
        assert s.success_rate == 1.0

    def test_passed_failed_counts(self):
        s = MigrationSession()
        s.files["a.py"] = FileState(path="a.py", status=FileStatus.PASSED)
        s.files["b.py"] = FileState(path="b.py", status=FileStatus.PASSED)
        s.files["c.py"] = FileState(path="c.py", status=FileStatus.FAILED)
        assert s.passed_files == 2
        assert s.failed_files == 1

    def test_model_dump_roundtrip(self):
        s = MigrationSession(source_path="/tmp/x", migration_target="flask-to-fastapi")
        fs = FileState(path="app.py", iteration=3, confidence=0.75)
        fs.conversation_history = [LLMMessage(role="user", content="hello")]
        fs.test_result = TestResult(passed=2, failed=0, exit_code=0)
        s.files["app.py"] = fs

        dumped = s.model_dump()
        restored = MigrationSession.model_load(dumped)

        assert restored.source_path == "/tmp/x"
        assert restored.files["app.py"].iteration == 3
        assert restored.files["app.py"].confidence == 0.75
        assert restored.files["app.py"].conversation_history[0].role == "user"
        assert restored.files["app.py"].test_result.passed == 2

    def test_file_state_default_values(self):
        fs = FileState(path="x.py")
        assert fs.iteration == 0
        assert fs.status == FileStatus.PENDING
        assert fs.conversation_history == []
        assert fs.error_log == []

    def test_test_result_defaults(self):
        tr = TestResult()
        assert tr.passed == 0
        assert tr.exit_code == -1
        assert tr.failures == []
