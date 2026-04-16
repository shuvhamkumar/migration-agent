from __future__ import annotations

import pytest

from migration_agent.feedback.error_agent import ErrorCategory, ErrorFeedbackAgent, ParsedError
from migration_agent.state.models import FileState, TestResult


class TestErrorParsing:
    """Test error classification and parsing without calling the LLM."""

    def setup_method(self):
        # Use a partial agent for parsing-only tests (no API key needed)
        from migration_agent.config import Config
        self.config = Config(anthropic_api_key="dummy")
        self.agent = ErrorFeedbackAgent(self.config)

    def _make_result(self, failures=None, stderr="", stdout="", exit_code=1) -> TestResult:
        return TestResult(
            failures=failures or [],
            stderr=stderr,
            stdout=stdout,
            exit_code=exit_code,
        )

    def test_classifies_import_error(self):
        result = self._make_result(
            failures=[{"nodeid": "test_app.py::test_x", "message": "ModuleNotFoundError: No module named 'flask'"}]
        )
        errors = self.agent._parse_errors(result)
        assert any(e.category == ErrorCategory.IMPORT_ERROR for e in errors)

    def test_classifies_type_error(self):
        result = self._make_result(
            failures=[{"nodeid": "test_app.py::test_x", "message": "TypeError: expected str, got int"}]
        )
        errors = self.agent._parse_errors(result)
        assert any(e.category == ErrorCategory.TYPE_ERROR for e in errors)

    def test_classifies_attribute_error(self):
        result = self._make_result(
            failures=[{"nodeid": "test_app.py::test_x", "message": "AttributeError: 'NoneType' has no attribute 'json'"}]
        )
        errors = self.agent._parse_errors(result)
        assert any(e.category == ErrorCategory.ATTRIBUTE_ERROR for e in errors)

    def test_classifies_assertion_error(self):
        result = self._make_result(
            failures=[{"nodeid": "test_app.py::test_x", "message": "AssertionError: assert 5 == 3"}]
        )
        errors = self.agent._parse_errors(result)
        assert any(e.category == ErrorCategory.ASSERTION_ERROR for e in errors)

    def test_catches_syntax_error_from_stderr(self):
        result = self._make_result(
            stderr="SyntaxError: invalid syntax (app.py, line 12)"
        )
        errors = self.agent._parse_errors(result)
        assert any(e.category == ErrorCategory.SYNTAX_ERROR for e in errors)

    def test_catches_module_not_found_from_stderr(self):
        result = self._make_result(
            stderr="ModuleNotFoundError: No module named 'fastapi'"
        )
        errors = self.agent._parse_errors(result)
        assert any(e.category == ErrorCategory.IMPORT_ERROR for e in errors)

    def test_extracts_line_number(self):
        result = self._make_result(
            failures=[{"nodeid": "test.py::test_x", "message": "Error at line 42: something failed"}]
        )
        errors = self.agent._parse_errors(result)
        assert any(e.file_line == 42 for e in errors)

    def test_empty_failures_returns_empty_list(self):
        result = self._make_result()
        errors = self.agent._parse_errors(result)
        assert errors == []

    def test_build_fix_prompt_contains_iteration(self):
        file_state = FileState(path="app.py", generated_code="x = 1")
        file_state.iteration = 3
        result = self._make_result(
            failures=[{"nodeid": "test.py::test_x", "message": "AssertionError: assert 1 == 2"}]
        )
        errors = self.agent._parse_errors(result)
        prompt = self.agent._build_fix_prompt(file_state, result, errors)
        assert "3" in prompt

    def test_build_fix_prompt_contains_failure_info(self):
        file_state = FileState(path="app.py", generated_code="x = 1")
        result = self._make_result(
            failures=[{"nodeid": "test.py::test_foo", "message": "AssertionError: assert 5 == 3"}],
            failed=1,
            errors=0,
        )
        errors = self.agent._parse_errors(result)
        prompt = self.agent._build_fix_prompt(file_state, result, errors)
        assert "AssertionError" in prompt or "assert" in prompt.lower()

    def test_summarize_errors(self):
        errors = [
            ParsedError(ErrorCategory.IMPORT_ERROR, "msg", None, "t1", "tb"),
            ParsedError(ErrorCategory.TYPE_ERROR, "msg2", None, "t2", "tb2"),
            ParsedError(ErrorCategory.IMPORT_ERROR, "msg3", None, "t3", "tb3"),
        ]
        summary = self.agent._summarize_errors(errors)
        assert "import_error" in summary
        assert "type_error" in summary
        # import_error should appear only once despite two occurrences
        assert summary.count("import_error") == 1
