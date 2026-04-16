from __future__ import annotations

import anthropic

from migration_agent.config import Config, MIGRATION_TARGETS
from migration_agent.state.models import FileState

SYSTEM_PROMPT = """You are an expert Python test engineer. Given a migrated Python source file,
generate a comprehensive pytest test suite for it.

Rules:
1. Return ONLY the complete Python test file — no explanations, no markdown fences.
2. Import the module under test correctly.
3. Test all public functions and class methods.
4. For FastAPI apps: use fastapi.testclient.TestClient to make HTTP requests.
5. For utility modules: test edge cases including empty inputs, None, type errors.
6. Use pytest fixtures for shared setup.
7. Use descriptive test names: test_<function>_<scenario>.
8. Avoid external network calls or file system writes in tests.
9. If the file defines a Flask/FastAPI app object, test it through the test client.
10. Each test must be self-contained and independent.
"""


class TestGenerator:
    """Generates a pytest test file for a given migrated source file."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.client = anthropic.Anthropic(api_key=config.anthropic_api_key)

    def generate(
        self,
        file_state: FileState,
        migration_target: str,
        existing_tests: str = "",
    ) -> str:
        """
        Returns generated test source code as a string.
        If existing_tests are provided (from the original codebase), adapts them.
        """
        target_info = MIGRATION_TARGETS.get(migration_target, {})
        prompt = self._build_prompt(file_state, target_info, existing_tests)

        response = self.client.messages.create(
            model=self.config.model,
            max_tokens=4096,
            temperature=0.1,  # low temp for tests — we want correctness
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )

        test_code = response.content[0].text.strip()
        # Strip markdown fences
        for fence in ("```python", "```"):
            if test_code.startswith(fence):
                test_code = test_code[len(fence):]
        if test_code.endswith("```"):
            test_code = test_code[:-3]

        return test_code.strip()

    # ── Private ───────────────────────────────────────────────────────────────

    def _build_prompt(
        self,
        file_state: FileState,
        target_info: dict,
        existing_tests: str,
    ) -> str:
        parts = [
            f"## Target framework: {target_info.get('target_framework', 'python3')}",
            f"## File: {file_state.path}",
            "",
            "## Migrated source code to test:",
            "```python",
            file_state.generated_code,
            "```",
        ]

        if existing_tests:
            parts += [
                "",
                "## Existing tests from the original codebase (adapt these):",
                "```python",
                existing_tests[:2000],
                "```",
            ]

        parts += [
            "",
            "Generate a complete pytest test file for the migrated code above.",
            "Return ONLY Python code.",
        ]

        return "\n".join(parts)

    def _get_module_import_path(self, file_path: str) -> str:
        """Convert relative file path to Python import path."""
        path = file_path.replace("/", ".").replace("\\", ".")
        if path.endswith(".py"):
            path = path[:-3]
        if path.endswith(".__init__"):
            path = path[:-9]
        return path
