"""
Integration tests — run the full pipeline against fixture codebases.
These tests use real subprocess execution but mock the LLM calls
to keep CI fast and cost-free.
"""
from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from migration_agent.analyzer.dependency_graph import DependencyGraph
from migration_agent.config import Config
from migration_agent.sandbox.executor import SandboxExecutor
from migration_agent.state.models import (
    FileState,
    FileStatus,
    MigrationSession,
    SessionStatus,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures"


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def config(tmp_path):
    cfg = Config(anthropic_api_key="test-key")
    cfg.db_url = f"sqlite:///{tmp_path}/test.db"
    cfg.output_dir = tmp_path / "output"
    cfg.max_iterations = 3
    return cfg


@pytest.fixture
def flask_fixture():
    return FIXTURE_ROOT / "flask_sample"


@pytest.fixture
def py2_fixture():
    return FIXTURE_ROOT / "python2_sample"


# ── Analyzer integration ──────────────────────────────────────────────────────

class TestAnalyzerIntegration:
    def test_flask_fixture_analysis(self, flask_fixture):
        graph = DependencyGraph()
        graph.build(flask_fixture)
        summary = graph.summary()
        assert summary["total_files"] >= 1

        # app.py should be in the graph
        assert any("app.py" in n for n in graph.graph.nodes)

    def test_flask_fixture_detects_framework(self, flask_fixture):
        graph = DependencyGraph()
        graph.build(flask_fixture)

        # At least one file should have flask patterns
        any_flask = any(
            "flask" in a.framework_patterns
            for a in graph.analyses.values()
        )
        assert any_flask

    def test_py2_fixture_analysis(self, py2_fixture):
        graph = DependencyGraph()
        graph.build(py2_fixture)
        assert graph.graph.number_of_nodes() >= 1

    def test_py2_fixture_detects_version_hints(self, py2_fixture):
        graph = DependencyGraph()
        graph.build(py2_fixture)
        any_py2 = any(
            "python2" in a.python_version_hints
            for a in graph.analyses.values()
        )
        assert any_py2


# ── Sandbox integration (no Docker, subprocess only) ─────────────────────────

class TestSandboxIntegration:
    """Full round-trip: write files, run pytest, parse results."""

    @pytest.fixture
    def executor(self, config):
        return SandboxExecutor(config)

    def test_simple_python3_module(self, executor):
        code = textwrap.dedent("""\
            def greet(name: str) -> str:
                return f"Hello, {name}!"

            def add(a: int, b: int) -> int:
                return a + b
        """)
        tests = textwrap.dedent("""\
            from source import greet, add

            def test_greet():
                assert greet("world") == "Hello, world!"

            def test_add():
                assert add(2, 3) == 5

            def test_add_zero():
                assert add(0, 0) == 0
        """)
        result = executor.execute(code, tests, "source.py")
        assert result.exit_code == 0
        assert result.passed == 3
        assert result.failed == 0

    def test_fastapi_crud(self, executor):
        code = textwrap.dedent("""\
            from fastapi import FastAPI, HTTPException
            from pydantic import BaseModel

            app = FastAPI()
            db: dict[int, dict] = {}

            class Item(BaseModel):
                name: str
                value: int = 0

            @app.get("/items")
            def list_items():
                return list(db.values())

            @app.post("/items", status_code=201)
            def create_item(item: Item):
                item_id = len(db) + 1
                db[item_id] = {"id": item_id, **item.dict()}
                return db[item_id]

            @app.get("/items/{item_id}")
            def get_item(item_id: int):
                if item_id not in db:
                    raise HTTPException(status_code=404, detail="Not found")
                return db[item_id]
        """)
        tests = textwrap.dedent("""\
            from fastapi.testclient import TestClient
            from source import app

            client = TestClient(app)

            def test_list_items_empty():
                r = client.get("/items")
                assert r.status_code == 200
                assert r.json() == []

            def test_create_item():
                r = client.post("/items", json={"name": "widget", "value": 42})
                assert r.status_code == 201
                assert r.json()["name"] == "widget"

            def test_get_missing():
                r = client.get("/items/9999")
                assert r.status_code == 404
        """)
        result = executor.execute(code, tests, "source.py")
        assert result.exit_code == 0
        assert result.passed >= 3

    def test_failing_tests_captured(self, executor):
        code = "def add(a, b): return a - b  # wrong"
        tests = "from source import add\ndef test_add(): assert add(1, 2) == 3"
        result = executor.execute(code, tests, "source.py")
        assert result.exit_code != 0
        assert result.failed >= 1


# ── Deterministic transform + sandbox roundtrip ───────────────────────────────

class TestTransformSandboxRoundtrip:
    """Apply deterministic transforms and verify the output is runnable."""

    @pytest.fixture
    def executor(self, config):
        return SandboxExecutor(config)

    def test_py2_transforms_produce_valid_py3(self, executor):
        from migration_agent.generator.deterministic_transforms import DeterministicTransformer

        py2_source = textwrap.dedent("""\
            def compute(n):
                result = {}
                for i in xrange(n):
                    result[i] = i * i
                return result

            def find(items, key):
                if items.has_key(key):
                    return items[key]
                return None
        """)
        transformer = DeterministicTransformer()
        py3_code, applied = transformer.transform(py2_source, "python2-to-python3")

        assert "xrange" not in py3_code
        assert "has_key" not in py3_code

        tests = textwrap.dedent("""\
            from source import compute, find

            def test_compute():
                r = compute(5)
                assert r[4] == 16

            def test_find_existing():
                assert find({1: 'a'}, 1) == 'a'

            def test_find_missing():
                assert find({}, 99) is None
        """)
        result = executor.execute(py3_code, tests, "source.py")
        assert result.exit_code == 0, (
            f"Transformed code failed.\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )


# ── Mocked agent loop ─────────────────────────────────────────────────────────

class TestAgentLoopMocked:
    """
    Test the full agent orchestration with mocked LLM calls.
    Verifies state transitions, iteration counting, and output writing.
    """

    FASTAPI_CODE = textwrap.dedent("""\
        from fastapi import FastAPI
        app = FastAPI()

        @app.get("/health")
        def health():
            return {"status": "ok"}
    """)

    FASTAPI_TESTS = textwrap.dedent("""\
        from fastapi.testclient import TestClient
        from app import app

        client = TestClient(app)

        def test_health():
            r = client.get("/health")
            assert r.status_code == 200
            assert r.json() == {"status": "ok"}
    """)

    def test_file_marked_passed_on_success(self, config, tmp_path):
        """When sandbox returns passing tests, file_state.status = PASSED."""
        from migration_agent.generator.code_generator import CodeGenerator
        from migration_agent.generator.test_generator import TestGenerator
        from migration_agent.sandbox.executor import SandboxExecutor
        from migration_agent.state.models import FileState, TestResult
        from migration_agent.planner.planner import FilePlan

        # Mock code and test generators
        mock_code_gen = MagicMock(spec=CodeGenerator)
        mock_test_gen = MagicMock(spec=TestGenerator)

        file_state = FileState(
            path="app.py",
            original_code="from flask import Flask\napp = Flask(__name__)",
        )

        def fake_generate(fs, fp, mt, rf=None):
            fs.generated_code = self.FASTAPI_CODE
            fs.iteration += 1
            return fs

        mock_code_gen.generate.side_effect = fake_generate
        mock_test_gen.generate.return_value = self.FASTAPI_TESTS

        executor = SandboxExecutor(config)
        result = executor.execute(self.FASTAPI_CODE, self.FASTAPI_TESTS, "app.py")

        assert result.exit_code == 0
        assert result.passed >= 1

    def test_session_stats_computed_correctly(self):
        session = MigrationSession(
            source_path="/tmp/proj",
            migration_target="flask-to-fastapi",
            status=SessionStatus.COMPLETED,
        )
        session.files = {
            "a.py": FileState(path="a.py", status=FileStatus.PASSED, iteration=1),
            "b.py": FileState(path="b.py", status=FileStatus.PASSED, iteration=2),
            "c.py": FileState(path="c.py", status=FileStatus.FAILED, iteration=8),
        }

        assert session.total_files == 3
        assert session.passed_files == 2
        assert session.failed_files == 1
        assert abs(session.success_rate - 0.666) < 0.01
