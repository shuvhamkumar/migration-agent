"""
Shared pytest fixtures for the migration-agent test suite.

Conventions:
  - Fixtures that spin up real infrastructure (SQLite, tmp dirs) use tmp_path.
  - Fixtures that touch the LLM API are never created here; those are always
    mocked at the test level via unittest.mock.patch.
  - Heavy stdlib imports are deferred inside fixtures to keep collection fast.
"""
from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Generator

import pytest


# ── Config ────────────────────────────────────────────────────────────────────

@pytest.fixture
def base_config(tmp_path: Path):
    """A Config instance wired to a temp directory — no real API key needed."""
    from migration_agent.config import Config

    cfg = Config(anthropic_api_key="test-key-not-real")
    cfg.db_url = f"sqlite:///{tmp_path / 'sessions.db'}"
    cfg.output_dir = tmp_path / "output"
    cfg.max_iterations = 3
    cfg.sandbox_timeout_seconds = 30
    cfg.model = "claude-opus-4-5"
    return cfg


# ── State helpers ─────────────────────────────────────────────────────────────

@pytest.fixture
def state_manager(base_config):
    """A StateManager backed by a fresh in-memory-ish SQLite DB."""
    from migration_agent.state.manager import StateManager

    mgr = StateManager(base_config.db_url)
    yield mgr
    mgr.close()


@pytest.fixture
def empty_session():
    """A brand-new MigrationSession with no files."""
    from migration_agent.state.models import MigrationSession

    return MigrationSession(
        source_path="/tmp/test_project",
        migration_target="flask-to-fastapi",
    )


@pytest.fixture
def populated_session():
    """A MigrationSession with a mix of passed / failed / skipped files."""
    from migration_agent.state.models import (
        FileState,
        FileStatus,
        LLMMessage,
        MigrationSession,
        SessionStatus,
        TestResult,
    )

    session = MigrationSession(
        source_path="/tmp/project",
        migration_target="flask-to-fastapi",
        status=SessionStatus.COMPLETED,
    )

    passed = FileState(
        path="app.py",
        status=FileStatus.PASSED,
        original_code="from flask import Flask\napp = Flask(__name__)",
        generated_code="from fastapi import FastAPI\napp = FastAPI()",
        iteration=2,
        confidence=0.92,
        test_result=TestResult(passed=4, failed=0, exit_code=0, duration=0.12),
    )
    passed.conversation_history = [
        LLMMessage(role="user", content="migrate this flask app"),
        LLMMessage(role="assistant", content="from fastapi import FastAPI\napp = FastAPI()"),
    ]

    failed = FileState(
        path="models.py",
        status=FileStatus.FAILED,
        original_code="class OldModel: pass",
        generated_code="class NewModel: pass",
        iteration=3,
        confidence=0.35,
        test_result=TestResult(passed=0, failed=2, exit_code=1),
        error_log=["iter1: ImportError: fastapi", "iter2: TypeError: wrong arg"],
    )

    skipped = FileState(
        path="legacy_compat.py",
        status=FileStatus.SKIPPED,
        original_code="# kept for backwards compat",
        confidence=0.1,
    )

    session.files = {
        "app.py": passed,
        "models.py": failed,
        "legacy_compat.py": skipped,
    }
    session.migration_plan = ["app.py", "models.py", "legacy_compat.py"]
    return session


# ── Source code fixtures ──────────────────────────────────────────────────────

@pytest.fixture
def flask_project(tmp_path: Path) -> Path:
    """
    A minimal Flask project on disk — suitable for full pipeline tests.
    Returns the project root path.
    """
    root = tmp_path / "flask_project"
    root.mkdir()

    (root / "app.py").write_text(textwrap.dedent("""\
        from flask import Flask, jsonify, request, abort

        app = Flask(__name__)
        _store: dict[int, dict] = {}
        _next_id = 1

        @app.route("/items", methods=["GET"])
        def list_items():
            return jsonify(list(_store.values()))

        @app.route("/items/<int:item_id>", methods=["GET"])
        def get_item(item_id: int):
            item = _store.get(item_id)
            if item is None:
                abort(404)
            return jsonify(item)

        @app.route("/items", methods=["POST"])
        def create_item():
            global _next_id
            data = request.get_json()
            if not data or "name" not in data:
                abort(400)
            item = {"id": _next_id, "name": data["name"]}
            _store[_next_id] = item
            _next_id += 1
            return jsonify(item), 201

        @app.route("/health")
        def health():
            return jsonify({"status": "ok"})
    """))

    (root / "utils.py").write_text(textwrap.dedent("""\
        def slugify(text: str) -> str:
            return text.lower().replace(" ", "-")

        def clamp(value: int, lo: int, hi: int) -> int:
            return max(lo, min(hi, value))
    """))

    (root / "requirements.txt").write_text("flask==2.3.3\n")
    return root


@pytest.fixture
def python2_project(tmp_path: Path) -> Path:
    """
    A minimal Python-2-style project on disk.
    Returns the project root path.
    """
    root = tmp_path / "py2_project"
    root.mkdir()

    (root / "script.py").write_text(textwrap.dedent("""\
        def compute_squares(n):
            return [x * x for x in xrange(n)]

        def merge_dicts(a, b):
            result = {}
            for k, v in a.iteritems():
                result[k] = v
            for k, v in b.iteritems():
                result[k] = v
            return result

        def find(items, key):
            if items.has_key(key):
                return items[key]
            return None

        def describe(obj):
            if isinstance(obj, basestring):
                return unicode(obj).encode('utf-8')
            return str(obj)

        class Processor(object):
            def __init__(self, name):
                self.name = unicode(name)
                self._cache = {}

            def process(self, key, value):
                if self._cache.has_key(key):
                    print "Cache hit:", key
                    return self._cache[key]
                self._cache[key] = value * 2
                return self._cache[key]
    """))

    return root


# ── Sandbox helper ────────────────────────────────────────────────────────────

@pytest.fixture
def sandbox_executor(base_config):
    """
    A SandboxExecutor with Docker disabled (always uses subprocess fallback).
    Suitable for all tests that don't specifically test Docker behaviour.
    """
    import migration_agent.sandbox.executor as exec_mod
    original = exec_mod.DOCKER_AVAILABLE
    exec_mod.DOCKER_AVAILABLE = False

    from migration_agent.sandbox.executor import SandboxExecutor

    executor = SandboxExecutor(base_config)
    yield executor

    exec_mod.DOCKER_AVAILABLE = original


# ── LLM mock helpers ──────────────────────────────────────────────────────────

class MockAnthropicResponse:
    """Minimal stand-in for anthropic.types.Message."""

    def __init__(self, text: str) -> None:
        self.content = [type("Block", (), {"text": text})()]
        self.usage = type("Usage", (), {"input_tokens": 100, "output_tokens": 200})()


def make_mock_llm(responses: list[str]):
    """
    Return a callable mock that replaces ``anthropic.Anthropic().messages.create``.
    Each call pops the next response from the list; the last response repeats.
    """
    from unittest.mock import MagicMock

    call_index = [0]

    def _create(*args, **kwargs):
        idx = min(call_index[0], len(responses) - 1)
        call_index[0] += 1
        return MockAnthropicResponse(responses[idx])

    mock_client = MagicMock()
    mock_client.messages.create.side_effect = _create
    return mock_client


FASTAPI_MIGRATED = textwrap.dedent("""\
    from fastapi import FastAPI, HTTPException
    from pydantic import BaseModel

    app = FastAPI()
    _store: dict[int, dict] = {}
    _next_id = 1

    class ItemIn(BaseModel):
        name: str

    @app.get("/items")
    def list_items():
        return list(_store.values())

    @app.get("/items/{item_id}")
    def get_item(item_id: int):
        item = _store.get(item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Not found")
        return item

    @app.post("/items", status_code=201)
    def create_item(body: ItemIn):
        global _next_id
        item = {"id": _next_id, "name": body.name}
        _store[_next_id] = item
        _next_id += 1
        return item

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

    def test_create_and_get_item():
        r = client.post("/items", json={"name": "widget"})
        assert r.status_code == 201
        item_id = r.json()["id"]
        r2 = client.get(f"/items/{item_id}")
        assert r2.status_code == 200
        assert r2.json()["name"] == "widget"

    def test_get_missing_item():
        r = client.get("/items/99999")
        assert r.status_code == 404

    def test_list_items():
        r = client.get("/items")
        assert r.status_code == 200
        assert isinstance(r.json(), list)
""")
