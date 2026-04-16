from __future__ import annotations

import pytest

from migration_agent.config import Config
from migration_agent.sandbox.executor import SandboxExecutor


@pytest.fixture
def config(tmp_path):
    cfg = Config()
    cfg.sandbox_timeout_seconds = 30
    return cfg


@pytest.fixture
def executor(config):
    return SandboxExecutor(config)


PASSING_CODE = """\
def add(a: int, b: int) -> int:
    return a + b

def multiply(a: int, b: int) -> int:
    return a * b
"""

PASSING_TESTS = """\
from source import add, multiply

def test_add_positive():
    assert add(1, 2) == 3

def test_add_zero():
    assert add(0, 5) == 5

def test_multiply():
    assert multiply(3, 4) == 12
"""

FAILING_CODE = """\
def add(a: int, b: int) -> int:
    return a - b  # Bug: subtraction instead of addition
"""

FAILING_TESTS = """\
from source import add

def test_add():
    assert add(1, 2) == 3
"""

SYNTAX_ERROR_CODE = """\
def broken(:
    pass
"""

IMPORT_ERROR_TESTS = """\
from nonexistent_module import something

def test_something():
    assert something() == 42
"""

FASTAPI_CODE = """\
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI()

class Item(BaseModel):
    name: str
    value: int = 0

items = {}

@app.get("/items/{item_id}")
def get_item(item_id: int):
    if item_id not in items:
        raise HTTPException(status_code=404, detail="Not found")
    return items[item_id]

@app.post("/items")
def create_item(item: Item):
    item_id = len(items) + 1
    items[item_id] = item.dict()
    return {**items[item_id], "id": item_id}
"""

FASTAPI_TESTS = """\
from fastapi.testclient import TestClient
from source import app

client = TestClient(app)

def test_create_item():
    response = client.post("/items", json={"name": "widget", "value": 10})
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "widget"
    assert data["value"] == 10

def test_get_missing_item():
    response = client.get("/items/9999")
    assert response.status_code == 404

def test_get_created_item():
    create = client.post("/items", json={"name": "gadget", "value": 5})
    item_id = create.json()["id"]
    get = client.get(f"/items/{item_id}")
    assert get.status_code == 200
    assert get.json()["name"] == "gadget"
"""


class TestSandboxExecutor:
    def test_passing_tests_return_exit_code_zero(self, executor):
        result = executor.execute(PASSING_CODE, PASSING_TESTS, "source.py")
        assert result.exit_code == 0
        assert result.passed >= 3
        assert result.failed == 0

    def test_failing_tests_return_nonzero_exit(self, executor):
        result = executor.execute(FAILING_CODE, FAILING_TESTS, "source.py")
        assert result.exit_code != 0
        assert result.failed >= 1

    def test_syntax_error_captured(self, executor):
        trivial_tests = "def test_nothing(): pass"
        result = executor.execute(SYNTAX_ERROR_CODE, trivial_tests, "source.py")
        # Either exit_code != 0 or errors > 0
        assert result.exit_code != 0 or result.errors > 0

    def test_fastapi_routes_tested(self, executor):
        result = executor.execute(FASTAPI_CODE, FASTAPI_TESTS, "source.py")
        assert result.exit_code == 0, (
            f"FastAPI tests failed.\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
        assert result.passed >= 3

    def test_result_contains_stdout(self, executor):
        result = executor.execute(PASSING_CODE, PASSING_TESTS, "source.py")
        # stdout should contain pytest output
        assert isinstance(result.stdout, str)

    def test_result_contains_duration(self, executor):
        result = executor.execute(PASSING_CODE, PASSING_TESTS, "source.py")
        assert isinstance(result.duration, float)

    def test_empty_code_handled(self, executor):
        result = executor.execute("", "def test_nothing(): pass", "source.py")
        # Should not crash the executor
        assert isinstance(result.exit_code, int)

    def test_timeout_handled(self, config):
        config.sandbox_timeout_seconds = 2
        executor = SandboxExecutor(config)
        infinite_code = "import time\ntime.sleep(999)"
        tests = "from source import *\ndef test_x(): pass"
        result = executor.execute(infinite_code, tests, "source.py")
        # Either timeout error in stderr or nonzero exit
        assert result.exit_code != 0 or "timeout" in result.stderr.lower() or "Timeout" in result.stderr
