from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

import anthropic

from migration_agent.config import Config
from migration_agent.state.models import FileState, LLMMessage, TestResult

if TYPE_CHECKING:
    pass


class ErrorCategory(str, Enum):
    IMPORT_ERROR = "import_error"
    SYNTAX_ERROR = "syntax_error"
    TYPE_ERROR = "type_error"
    ATTRIBUTE_ERROR = "attribute_error"
    ASSERTION_ERROR = "assertion_error"
    RUNTIME_ERROR = "runtime_error"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"


@dataclass
class ParsedError:
    category: ErrorCategory
    message: str
    file_line: int | None
    test_name: str
    traceback: str
    suggested_fix: str = ""


SYSTEM_PROMPT = """You are a senior Python engineer diagnosing test failures in migrated code.

You will receive:
1. The previously generated (failing) Python code
2. The test suite that failed
3. The structured error output

Your task: return a NEW, corrected version of the source code (not the tests) that fixes
all the failures.

Rules:
- Return ONLY the complete corrected Python source code. No markdown fences. No explanations.
- Fix ALL failures in one pass if possible.
- Do not remove or change business logic. Only fix the errors.
- If an import is wrong, fix it. If an API signature is wrong, fix it.
- The test suite is the ground truth — make the code satisfy the tests.
"""


class ErrorFeedbackAgent:
    """
    Parses test failures, classifies them, and constructs a targeted
    LLM prompt to fix the code. Updates the conversation history so
    the CodeGenerator can use it on the next iteration.
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self.client = anthropic.Anthropic(api_key=config.anthropic_api_key)

    def process(self, file_state: FileState, test_result: TestResult) -> FileState:
        """
        Parse the failures, build a fix prompt, call the LLM, and
        update file_state.generated_code with the fixed version.
        """
        parsed_errors = self._parse_errors(test_result)
        fix_prompt = self._build_fix_prompt(file_state, test_result, parsed_errors)

        # Append the error context to the conversation history
        file_state.conversation_history.append(
            LLMMessage(role="user", content=fix_prompt)
        )

        messages = [
            {"role": m.role, "content": m.content}
            for m in file_state.conversation_history
        ]

        response = self.client.messages.create(
            model=self.config.model,
            max_tokens=self.config.max_tokens,
            temperature=self.config.temperature,
            system=SYSTEM_PROMPT,
            messages=messages,
        )

        fixed_code = response.content[0].text.strip()
        # Strip accidental fences
        fixed_code = re.sub(r"^```python\s*", "", fixed_code)
        fixed_code = re.sub(r"^```\s*", "", fixed_code)
        fixed_code = re.sub(r"\s*```$", "", fixed_code)
        fixed_code = fixed_code.strip()

        file_state.conversation_history.append(
            LLMMessage(role="assistant", content=fixed_code)
        )
        file_state.generated_code = fixed_code

        error_summary = self._summarize_errors(parsed_errors)
        file_state.error_log.append(
            f"Iteration {file_state.iteration} errors: {error_summary}"
        )

        return file_state

    # ── Error parsing ─────────────────────────────────────────────────────────

    def _parse_errors(self, result: TestResult) -> list[ParsedError]:
        errors: list[ParsedError] = []

        for failure in result.failures:
            message = failure.get("message", "")
            nodeid = failure.get("nodeid", "")
            category = self._classify_error(message)
            line = self._extract_line_number(message)
            errors.append(
                ParsedError(
                    category=category,
                    message=message[:500],
                    file_line=line,
                    test_name=nodeid,
                    traceback=message,
                )
            )

        # Also check raw stderr for syntax errors (which prevent collection)
        if result.stderr and "SyntaxError" in result.stderr:
            errors.append(
                ParsedError(
                    category=ErrorCategory.SYNTAX_ERROR,
                    message=result.stderr[:500],
                    file_line=self._extract_line_number(result.stderr),
                    test_name="<syntax>",
                    traceback=result.stderr,
                )
            )

        if result.stderr and "ModuleNotFoundError" in result.stderr:
            errors.append(
                ParsedError(
                    category=ErrorCategory.IMPORT_ERROR,
                    message=result.stderr[:300],
                    file_line=None,
                    test_name="<import>",
                    traceback=result.stderr,
                )
            )

        return errors

    def _classify_error(self, message: str) -> ErrorCategory:
        mapping = {
            "ImportError": ErrorCategory.IMPORT_ERROR,
            "ModuleNotFoundError": ErrorCategory.IMPORT_ERROR,
            "SyntaxError": ErrorCategory.SYNTAX_ERROR,
            "TypeError": ErrorCategory.TYPE_ERROR,
            "AttributeError": ErrorCategory.ATTRIBUTE_ERROR,
            "AssertionError": ErrorCategory.ASSERTION_ERROR,
        }
        for keyword, category in mapping.items():
            if keyword in message:
                return category
        return ErrorCategory.UNKNOWN

    def _extract_line_number(self, text: str) -> int | None:
        m = re.search(r"line (\d+)", text)
        if m:
            return int(m.group(1))
        return None

    # ── Prompt construction ───────────────────────────────────────────────────

    def _build_fix_prompt(
        self,
        file_state: FileState,
        result: TestResult,
        parsed_errors: list[ParsedError],
    ) -> str:
        error_lines = []
        for e in parsed_errors[:5]:  # limit to 5 errors
            error_lines.append(
                f"[{e.category.value}] in {e.test_name}:\n{e.message[:300]}"
            )

        parts = [
            f"## The code you generated FAILED with {result.failed} test failures "
            f"and {result.errors} errors.",
            "",
            "## Failures:",
            "\n\n".join(error_lines) if error_lines else result.stderr[:600],
            "",
            "## Stdout from test run:",
            result.stdout[-1000:] if result.stdout else "(empty)",
            "",
            f"## This is iteration {file_state.iteration}/{self.config.max_iterations}.",
            "Return the COMPLETE corrected source code. Fix all errors above.",
        ]

        return "\n".join(parts)

    def _summarize_errors(self, errors: list[ParsedError]) -> str:
        if not errors:
            return "no errors parsed"
        cats = [e.category.value for e in errors]
        return ", ".join(dict.fromkeys(cats))  # unique, ordered
