from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import anthropic

from migration_agent.config import Config, MIGRATION_TARGETS
from migration_agent.generator.deterministic_transforms import DeterministicTransformer
from migration_agent.state.models import FileState, LLMMessage

if TYPE_CHECKING:
    from migration_agent.planner.planner import FilePlan


SYSTEM_PROMPT = """You are an elite Python engineer performing automated code migrations.
Your job is to transform the given source file to the target framework/version.

Rules:
1. Return ONLY the complete transformed Python source code — no explanations, no markdown fences.
2. Preserve all business logic exactly. Do not add or remove functionality.
3. Keep all existing comments and docstrings (updating them only if they reference old APIs).
4. Use modern, idiomatic patterns for the target framework.
5. If the file cannot be transformed (e.g. it has no relevant patterns), return it unchanged.
6. Ensure all imports are correct for the target framework.
7. For FastAPI migrations: use async def for route handlers, use Pydantic models for request bodies,
   use Depends() for dependency injection, use HTTPException for error responses.
8. For Python 3 migrations: use f-strings, pathlib, dataclasses, type hints where appropriate.
"""


class CodeGenerator:
    """
    Transforms a source file using a combination of deterministic AST rewrites
    and LLM-powered structural transformation.
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self.client = anthropic.Anthropic(api_key=config.anthropic_api_key)
        self.transformer = DeterministicTransformer()

    def generate(
        self,
        file_state: FileState,
        file_plan: "FilePlan",
        migration_target: str,
        related_files: dict[str, str] | None = None,
    ) -> FileState:
        """
        Produce migrated code for the given file. Updates file_state in place.
        On first call, applies deterministic transforms then calls the LLM.
        On subsequent calls (retries), feeds back the error context.
        """
        target_info = MIGRATION_TARGETS.get(migration_target, {})

        # First iteration: apply deterministic transforms as a pre-pass
        if file_state.iteration == 0:
            pre_transformed, det_applied = self.transformer.transform(
                file_state.original_code, migration_target
            )
        else:
            # On retries, use whatever we last generated
            pre_transformed = file_state.generated_code
            det_applied = []

        # Build the LLM conversation
        if file_state.iteration == 0:
            # Fresh conversation
            user_msg = self._build_initial_prompt(
                original=file_state.original_code,
                pre_transformed=pre_transformed,
                deterministic_applied=det_applied,
                file_plan=file_plan,
                target_info=target_info,
                related_files=related_files or {},
            )
            file_state.conversation_history = [LLMMessage(role="user", content=user_msg)]
        else:
            # Retry — the conversation history already has the prior exchange
            # and the feedback agent has appended the error context
            pass  # conversation_history already updated by ErrorFeedbackAgent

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

        generated_code = response.content[0].text.strip()
        # Strip accidental markdown fences
        if generated_code.startswith("```python"):
            generated_code = generated_code[9:]
        if generated_code.startswith("```"):
            generated_code = generated_code[3:]
        if generated_code.endswith("```"):
            generated_code = generated_code[:-3]
        generated_code = generated_code.strip()

        # Append assistant reply to conversation history
        file_state.conversation_history.append(
            LLMMessage(role="assistant", content=generated_code)
        )
        file_state.generated_code = generated_code
        file_state.iteration += 1

        return file_state

    # ── Prompt builders ────────────────────────────────────────────────────────

    def _build_initial_prompt(
        self,
        original: str,
        pre_transformed: str,
        deterministic_applied: list[str],
        file_plan: "FilePlan",
        target_info: dict,
        related_files: dict[str, str],
    ) -> str:
        parts = [
            f"## Migration task",
            f"Source framework: {target_info.get('source_framework', 'unknown')} "
            f"{target_info.get('source_version', '')}",
            f"Target framework: {target_info.get('target_framework', 'unknown')} "
            f"{target_info.get('target_version', '')}",
            "",
            f"## File: {file_plan.path}",
            f"Detected patterns: {', '.join(file_plan.patterns_found) or 'none'}",
            f"Migration notes: {file_plan.migration_notes}",
            "",
        ]

        if deterministic_applied:
            parts += [
                "## Pre-applied deterministic transforms",
                ", ".join(deterministic_applied),
                "The code below already has these applied — do NOT revert them.",
                "",
            ]

        if related_files:
            parts.append("## Related files (for context, do NOT return these)")
            for path, code in list(related_files.items())[:3]:
                parts += [f"### {path}", "```python", code[:500], "```", ""]

        parts += [
            "## Source code to transform",
            "```python",
            pre_transformed if deterministic_applied else original,
            "```",
            "",
            "Return ONLY the fully transformed Python source. No explanations.",
        ]

        return "\n".join(parts)
