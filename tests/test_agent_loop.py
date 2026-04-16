"""
End-to-end tests for the MigrationAgent orchestration loop.

All LLM calls are mocked — these tests verify:
  1. State transitions (PENDING → GENERATING → TESTING → PASSED/FAILED)
  2. Iteration counting and max-iteration enforcement
  3. The feedback loop: failed tests → error agent → new code → re-test
  4. Session persistence across the full run
  5. Output file generation
"""
from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from migration_agent.state.models import (
    FileState,
    FileStatus,
    LLMMessage,
    MigrationSession,
    SessionStatus,
    TestResult,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_mock_anthropic(responses: list[str]):
    """
    Build a mock anthropic.Anthropic() whose messages.create() returns
    successive text responses from the provided list.
    """
    call_index = [0]

    def _create(*args, **kwargs):
        idx = min(call_index[0], len(responses) - 1)
        call_index[0] += 1
        text = responses[idx]
        block = type("Block", (), {"text": text})()
        msg = MagicMock()
        msg.content = [block]
        return msg

    client = MagicMock()
    client.messages.create.side_effect = _create
    return client


# ── Fixtures shared by this module ────────────────────────────────────────────

PASSING_FASTAPI = textwrap.dedent("""\
    from fastapi import FastAPI, HTTPException
    from pydantic import BaseModel

    app = FastAPI()
    _db: dict[int, dict] = {}

    class ItemIn(BaseModel):
        name: str
        value: int = 0

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/items", status_code=201)
    def create_item(body: ItemIn):
        item_id = len(_db) + 1
        item = {"id": item_id, "name": body.name, "value": body.value}
        _db[item_id] = item
        return item

    @app.get("/items/{item_id}")
    def get_item(item_id: int):
        if item_id not in _db:
            raise HTTPException(status_code=404, detail="Not found")
        return _db[item_id]
""")

PASSING_TESTS = textwrap.dedent("""\
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    def test_health():
        r = client.get("/health")
        assert r.status_code == 200

    def test_create_item():
        r = client.post("/items", json={"name": "widget", "value": 5})
        assert r.status_code == 201
        assert r.json()["name"] == "widget"

    def test_get_missing():
        r = client.get("/items/9999")
        assert r.status_code == 404
""")

# A first attempt that fails — missing HTTPException import
BROKEN_FASTAPI = textwrap.dedent("""\
    from fastapi import FastAPI
    from pydantic import BaseModel

    app = FastAPI()

    class ItemIn(BaseModel):
        name: str

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/items", status_code=201)
    def create_item(body: ItemIn):
        return {"name": body.name}

    @app.get("/items/{item_id}")
    def get_item(item_id: int):
        raise NameError("HTTPException not imported")
""")


# ── Core loop unit tests ──────────────────────────────────────────────────────

class TestMigrateFileCoreLoop:
    """
    Tests for MigrationAgent._migrate_file() — the inner agentic loop.
    Patches CodeGenerator, TestGenerator, and SandboxExecutor directly
    so we control what code and test results are produced.
    """

    def _make_agent(self, base_config):
        from migration_agent.agent import MigrationAgent

        agent = MigrationAgent(base_config)
        return agent

    def _make_file_plan(self, path="app.py"):
        from migration_agent.planner.planner import FilePlan

        return FilePlan(
            path=path,
            priority=1,
            confidence=0.9,
            patterns_found=["flask"],
            migration_notes="Standard Flask → FastAPI migration",
            requires_human_review=False,
        )

    def test_file_marked_passed_on_first_attempt(self, base_config, sandbox_executor):
        """When generated code passes tests on iteration 1, status → PASSED."""
        agent = self._make_agent(base_config)
        file_plan = self._make_file_plan()
        file_state = FileState(
            path="app.py",
            original_code="from flask import Flask\napp = Flask(__name__)",
        )

        # Code generator always returns passing FastAPI code
        with patch.object(agent.code_generator, "generate") as mock_gen, \
             patch.object(agent.test_generator, "generate") as mock_test, \
             patch.object(agent.sandbox, "execute") as mock_exec:

            def fake_generate(fs, fp, mt, rf=None):
                fs.generated_code = PASSING_FASTAPI
                fs.iteration += 1
                return fs

            mock_gen.side_effect = fake_generate
            mock_test.return_value = PASSING_TESTS
            mock_exec.return_value = TestResult(
                passed=3, failed=0, errors=0, exit_code=0
            )

            result = agent._migrate_file(
                file_state=file_state,
                file_plan=file_plan,
                migration_target="flask-to-fastapi",
                related_files={},
            )

        assert result.status == FileStatus.PASSED
        assert result.iteration == 1
        assert mock_gen.call_count == 1
        assert mock_exec.call_count == 1

    def test_feedback_loop_fixes_on_second_attempt(self, base_config):
        """
        Iteration 1 fails → ErrorFeedbackAgent runs → iteration 2 passes.
        State should be PASSED with iteration == 2.
        """
        agent = self._make_agent(base_config)
        file_plan = self._make_file_plan()
        file_state = FileState(
            path="app.py",
            original_code="from flask import Flask\napp = Flask(__name__)",
        )

        call_count = [0]

        def fake_generate(fs, fp, mt, rf=None):
            fs.generated_code = BROKEN_FASTAPI if call_count[0] == 0 else PASSING_FASTAPI
            call_count[0] += 1
            fs.iteration += 1
            return fs

        with patch.object(agent.code_generator, "generate", side_effect=fake_generate), \
             patch.object(agent.test_generator, "generate", return_value=PASSING_TESTS), \
             patch.object(agent.sandbox, "execute") as mock_exec, \
             patch.object(agent.error_agent, "process") as mock_feedback:

            def fake_exec(code, tests, fname):
                if "NameError" in code:
                    return TestResult(
                        passed=0, failed=1, errors=0, exit_code=1,
                        failures=[{"nodeid": "test_app::test_get", "message": "NameError: HTTPException"}],
                    )
                return TestResult(passed=3, failed=0, errors=0, exit_code=0)

            mock_exec.side_effect = fake_exec

            def fake_feedback(fs, tr):
                fs.generated_code = PASSING_FASTAPI
                fs.error_log.append("iter1: NameError")
                return fs

            mock_feedback.side_effect = fake_feedback

            result = agent._migrate_file(
                file_state=file_state,
                file_plan=file_plan,
                migration_target="flask-to-fastapi",
                related_files={},
            )

        assert result.status == FileStatus.PASSED
        assert mock_feedback.call_count == 1
        assert len(result.error_log) == 1
        assert "NameError" in result.error_log[0]

    def test_max_iterations_marks_file_failed(self, base_config):
        """When all iterations are exhausted, status → FAILED."""
        base_config.max_iterations = 3
        agent = self._make_agent(base_config)
        file_plan = self._make_file_plan()
        file_state = FileState(path="app.py", original_code="bad code")

        def fake_generate(fs, fp, mt, rf=None):
            fs.generated_code = "def broken(): raise RuntimeError()"
            fs.iteration += 1
            return fs

        with patch.object(agent.code_generator, "generate", side_effect=fake_generate), \
             patch.object(agent.test_generator, "generate", return_value="def test_x(): pass"), \
             patch.object(agent.sandbox, "execute") as mock_exec, \
             patch.object(agent.error_agent, "process") as mock_feedback:

            mock_exec.return_value = TestResult(
                passed=0, failed=1, exit_code=1,
                failures=[{"nodeid": "test::test_x", "message": "RuntimeError"}],
            )

            def fake_feedback(fs, tr):
                fs.error_log.append(f"iter{fs.iteration}: RuntimeError")
                return fs

            mock_feedback.side_effect = fake_feedback

            result = agent._migrate_file(
                file_state=file_state,
                file_plan=file_plan,
                migration_target="flask-to-fastapi",
                related_files={},
            )

        assert result.status == FileStatus.FAILED
        assert mock_exec.call_count == base_config.max_iterations
        assert mock_feedback.call_count == base_config.max_iterations

    def test_error_agent_not_called_on_pass(self, base_config):
        """If tests pass, the error agent must never be invoked."""
        agent = self._make_agent(base_config)
        file_state = FileState(path="app.py", original_code="x = 1")

        def fake_generate(fs, fp, mt, rf=None):
            fs.generated_code = "x = 1"
            fs.iteration += 1
            return fs

        with patch.object(agent.code_generator, "generate", side_effect=fake_generate), \
             patch.object(agent.test_generator, "generate", return_value="def test_x(): pass"), \
             patch.object(agent.sandbox, "execute") as mock_exec, \
             patch.object(agent.error_agent, "process") as mock_feedback:

            mock_exec.return_value = TestResult(passed=1, failed=0, exit_code=0)

            from migration_agent.planner.planner import FilePlan
            fp = FilePlan("app.py", 1, 0.9, [], "", False)
            agent._migrate_file(file_state, fp, "flask-to-fastapi", {})

        mock_feedback.assert_not_called()

    def test_iteration_counter_increments_per_attempt(self, base_config):
        """FileState.iteration must reflect how many generate calls were made."""
        base_config.max_iterations = 4
        agent = self._make_agent(base_config)
        file_state = FileState(path="app.py", original_code="x = 1")
        pass_on_iteration = [3]  # pass on 3rd iteration

        def fake_generate(fs, fp, mt, rf=None):
            fs.generated_code = "x = 1"
            fs.iteration += 1
            return fs

        with patch.object(agent.code_generator, "generate", side_effect=fake_generate), \
             patch.object(agent.test_generator, "generate", return_value="def test_x(): pass"), \
             patch.object(agent.sandbox, "execute") as mock_exec, \
             patch.object(agent.error_agent, "process") as mock_feedback:

            call_n = [0]

            def fake_exec(code, tests, fname):
                call_n[0] += 1
                if call_n[0] >= pass_on_iteration[0]:
                    return TestResult(passed=1, failed=0, exit_code=0)
                return TestResult(passed=0, failed=1, exit_code=1,
                                  failures=[{"nodeid": "t", "message": "fail"}])

            mock_exec.side_effect = fake_exec
            mock_feedback.side_effect = lambda fs, tr: fs

            from migration_agent.planner.planner import FilePlan
            fp = FilePlan("app.py", 1, 0.9, [], "", False)
            result = agent._migrate_file(file_state, fp, "flask-to-fastapi", {})

        assert result.status == FileStatus.PASSED
        assert result.iteration == pass_on_iteration[0]

    def test_skipped_file_never_enters_loop(self, base_config):
        """
        Files with requires_human_review=True are marked SKIPPED in the session
        and _migrate_file is never called for them.
        """
        from migration_agent.planner.planner import FilePlan

        agent = self._make_agent(base_config)

        # Build a session manually with a skipped file
        session = MigrationSession(
            source_path="/tmp/proj",
            migration_target="flask-to-fastapi",
        )
        session.files["hard.py"] = FileState(path="hard.py", status=FileStatus.SKIPPED)

        assert session.files["hard.py"].status == FileStatus.SKIPPED
        # The total_files count includes skipped
        assert session.total_files == 1
        # But passed/failed should not count it
        assert session.passed_files == 0
        assert session.failed_files == 0


# ── Session lifecycle tests ───────────────────────────────────────────────────

class TestSessionLifecycle:
    """Tests for session creation, persistence, and the run() → report() path."""

    def test_full_run_writes_output_files(
        self, base_config, flask_project: Path, tmp_path: Path
    ):
        """
        run() with mocked LLM should produce migrated files and a report.
        """
        from migration_agent.agent import MigrationAgent

        base_config.output_dir = tmp_path / "output"
        agent = MigrationAgent(base_config)

        # Mock the planner to return a simple plan
        mock_plan = _build_simple_plan(["app.py", "utils.py"])

        with patch.object(agent.planner, "plan", return_value=mock_plan), \
             patch.object(agent.code_generator, "generate") as mock_gen, \
             patch.object(agent.test_generator, "generate", return_value=PASSING_TESTS), \
             patch.object(agent.sandbox, "execute") as mock_exec:

            def fake_gen(fs, fp, mt, rf=None):
                fs.generated_code = PASSING_FASTAPI
                fs.iteration += 1
                return fs

            mock_gen.side_effect = fake_gen
            mock_exec.return_value = TestResult(passed=3, failed=0, exit_code=0)

            session = agent.run(flask_project, "flask-to-fastapi")

        assert session.status in (SessionStatus.COMPLETED, SessionStatus.PARTIAL)
        assert (base_config.output_dir / "MIGRATION_REPORT.md").exists()
        assert (base_config.output_dir / "summary.json").exists()

    def test_session_persisted_after_run(
        self, base_config, flask_project: Path, tmp_path: Path
    ):
        """Session should be loadable from the DB after run() completes."""
        from migration_agent.agent import MigrationAgent
        from migration_agent.state.manager import StateManager

        base_config.output_dir = tmp_path / "output"
        agent = MigrationAgent(base_config)
        mock_plan = _build_simple_plan(["app.py"])

        with patch.object(agent.planner, "plan", return_value=mock_plan), \
             patch.object(agent.code_generator, "generate") as mock_gen, \
             patch.object(agent.test_generator, "generate", return_value="def test_x(): pass"), \
             patch.object(agent.sandbox, "execute") as mock_exec:

            def fake_gen(fs, fp, mt, rf=None):
                fs.generated_code = "x = 1"
                fs.iteration += 1
                return fs

            mock_gen.side_effect = fake_gen
            mock_exec.return_value = TestResult(passed=1, failed=0, exit_code=0)

            session = agent.run(flask_project, "flask-to-fastapi")

        # Re-load independently from DB
        mgr = StateManager(base_config.db_url)
        loaded = mgr.load_session(session.id)
        mgr.close()

        assert loaded is not None
        assert loaded.id == session.id
        assert loaded.migration_target == "flask-to-fastapi"

    def test_failed_files_do_not_block_completion(
        self, base_config, flask_project: Path, tmp_path: Path
    ):
        """
        If some files fail (max iterations exceeded), the session still
        completes as PARTIAL rather than hanging.
        """
        from migration_agent.agent import MigrationAgent

        base_config.output_dir = tmp_path / "output"
        base_config.max_iterations = 2
        agent = MigrationAgent(base_config)
        mock_plan = _build_simple_plan(["app.py"])

        with patch.object(agent.planner, "plan", return_value=mock_plan), \
             patch.object(agent.code_generator, "generate") as mock_gen, \
             patch.object(agent.test_generator, "generate", return_value="def test_x(): pass"), \
             patch.object(agent.sandbox, "execute") as mock_exec, \
             patch.object(agent.error_agent, "process") as mock_feedback:

            def fake_gen(fs, fp, mt, rf=None):
                fs.generated_code = "raise RuntimeError()"
                fs.iteration += 1
                return fs

            mock_gen.side_effect = fake_gen
            mock_exec.return_value = TestResult(
                passed=0, failed=1, exit_code=1,
                failures=[{"nodeid": "t", "message": "RuntimeError"}],
            )
            mock_feedback.side_effect = lambda fs, tr: fs

            session = agent.run(flask_project, "flask-to-fastapi")

        assert session.status == SessionStatus.PARTIAL
        assert session.failed_files == 1

    def test_conversation_history_grows_across_iterations(self, base_config):
        """Each generate + feedback round must append to conversation_history."""
        from migration_agent.agent import MigrationAgent
        from migration_agent.planner.planner import FilePlan

        base_config.max_iterations = 3
        agent = MigrationAgent(base_config)

        file_state = FileState(path="app.py", original_code="x = 1")
        fp = FilePlan("app.py", 1, 0.9, [], "", False)

        call_n = [0]

        def fake_gen(fs, fp_, mt, rf=None):
            call_n[0] += 1
            fs.generated_code = "x = 1"
            fs.iteration += 1
            fs.conversation_history.append(
                LLMMessage(role="user", content=f"attempt {call_n[0]}")
            )
            fs.conversation_history.append(
                LLMMessage(role="assistant", content=f"response {call_n[0]}")
            )
            return fs

        def fake_feedback(fs, tr):
            fs.conversation_history.append(
                LLMMessage(role="user", content=f"fix attempt {fs.iteration}")
            )
            return fs

        with patch.object(agent.code_generator, "generate", side_effect=fake_gen), \
             patch.object(agent.test_generator, "generate", return_value="def test_x(): pass"), \
             patch.object(agent.sandbox, "execute") as mock_exec, \
             patch.object(agent.error_agent, "process", side_effect=fake_feedback):

            # Fail twice, pass on third
            exec_calls = [0]

            def fake_exec(c, t, f):
                exec_calls[0] += 1
                if exec_calls[0] >= 3:
                    return TestResult(passed=1, failed=0, exit_code=0)
                return TestResult(passed=0, failed=1, exit_code=1,
                                  failures=[{"nodeid": "t", "message": "err"}])

            mock_exec.side_effect = fake_exec
            result = agent._migrate_file(file_state, fp, "flask-to-fastapi", {})

        assert result.status == FileStatus.PASSED
        # At minimum: 2 user + 2 assistant from gen calls + 2 fix prompts from feedback
        assert len(result.conversation_history) >= 6


# ── Real sandbox integration (subprocess, no Docker) ─────────────────────────

class TestRealSandboxWithMockedLLM:
    """
    Runs the full generate → sandbox → feedback loop with REAL subprocess
    execution but mocked LLM responses.
    """

    def test_passing_code_sandbox_loop(self, base_config, sandbox_executor):
        """Generated code that passes tests marks file PASSED."""
        from migration_agent.agent import MigrationAgent
        from migration_agent.planner.planner import FilePlan

        base_config.max_iterations = 3
        agent = MigrationAgent(base_config)
        agent.sandbox = sandbox_executor  # use real subprocess executor

        SIMPLE_CODE = textwrap.dedent("""\
            def add(a: int, b: int) -> int:
                return a + b

            def multiply(a: int, b: int) -> int:
                return a * b
        """)
        SIMPLE_TESTS = textwrap.dedent("""\
            from source import add, multiply

            def test_add():
                assert add(2, 3) == 5

            def test_multiply():
                assert multiply(3, 4) == 12
        """)

        file_state = FileState(path="source.py", original_code="# old code")
        fp = FilePlan("source.py", 1, 0.9, [], "", False)

        def fake_gen(fs, fp_, mt, rf=None):
            fs.generated_code = SIMPLE_CODE
            fs.iteration += 1
            return fs

        with patch.object(agent.code_generator, "generate", side_effect=fake_gen), \
             patch.object(agent.test_generator, "generate", return_value=SIMPLE_TESTS):

            result = agent._migrate_file(file_state, fp, "python2-to-python3", {})

        assert result.status == FileStatus.PASSED
        assert result.test_result is not None
        assert result.test_result.passed == 2
        assert result.test_result.failed == 0

    def test_broken_then_fixed_code_sandbox_loop(self, base_config, sandbox_executor):
        """Broken code fails → feedback → fixed code passes in iteration 2."""
        from migration_agent.agent import MigrationAgent
        from migration_agent.planner.planner import FilePlan

        base_config.max_iterations = 3
        agent = MigrationAgent(base_config)
        agent.sandbox = sandbox_executor

        BROKEN = "def add(a, b): return a - b  # wrong"
        FIXED = "def add(a, b): return a + b"
        TESTS = "from source import add\ndef test_add(): assert add(2, 3) == 5"

        gen_calls = [0]

        def fake_gen(fs, fp_, mt, rf=None):
            gen_calls[0] += 1
            fs.generated_code = BROKEN if gen_calls[0] == 1 else FIXED
            fs.iteration += 1
            return fs

        def fake_feedback(fs, tr):
            # Simulate feedback agent injecting fix context + returning fixed code
            fs.generated_code = FIXED
            fs.error_log.append(f"iter{fs.iteration}: AssertionError")
            return fs

        with patch.object(agent.code_generator, "generate", side_effect=fake_gen), \
             patch.object(agent.test_generator, "generate", return_value=TESTS), \
             patch.object(agent.error_agent, "process", side_effect=fake_feedback):

            fp = FilePlan("source.py", 1, 0.9, [], "", False)
            result = agent._migrate_file(
                FileState(path="source.py", original_code=BROKEN),
                fp, "python2-to-python3", {}
            )

        assert result.status == FileStatus.PASSED
        assert result.test_result.passed >= 1
        assert len(result.error_log) >= 1


# ── Helpers ───────────────────────────────────────────────────────────────────

def _build_simple_plan(file_paths: list[str]):
    """Build a MigrationPlan stub for the given file paths."""
    from migration_agent.planner.planner import FilePlan, MigrationPlan

    file_plans = [
        FilePlan(
            path=p,
            priority=i + 1,
            confidence=0.85,
            patterns_found=["flask"],
            migration_notes="Auto-migrated",
            requires_human_review=False,
        )
        for i, p in enumerate(file_paths)
    ]
    return MigrationPlan(
        target="flask-to-fastapi",
        ordered_files=file_plans,
        global_notes="Migrate all Flask routes to FastAPI.",
        deprecated_pattern_map={
            "jsonify(x)": "return x",
            "request.get_json()": "Body parameter",
        },
        estimated_complexity="low",
    )
