from __future__ import annotations

import json
import re
from dataclasses import dataclass

import anthropic

from migration_agent.analyzer.dependency_graph import DependencyGraph
from migration_agent.config import Config, MIGRATION_TARGETS


@dataclass
class FilePlan:
    path: str
    priority: int          # lower = migrate first
    confidence: float      # 0.0 (complex) – 1.0 (trivial)
    patterns_found: list[str]
    migration_notes: str
    requires_human_review: bool


@dataclass
class MigrationPlan:
    target: str
    ordered_files: list[FilePlan]
    global_notes: str
    deprecated_pattern_map: dict[str, str]   # old pattern → new pattern
    estimated_complexity: str               # "low" | "medium" | "high"


class MigrationPlanner:
    """
    Uses the LLM to analyse the dependency graph and produce
    a prioritised, annotated migration plan.
    """

    SYSTEM_PROMPT = """You are an expert software architect specialising in Python
codebase migrations. You receive a JSON description of a Python project's structure,
dependency graph, and detected framework patterns. You output a structured JSON
migration plan.

Always respond with ONLY valid JSON matching this schema:
{
  "global_notes": "string",
  "estimated_complexity": "low|medium|high",
  "deprecated_pattern_map": {"old_pattern": "new_equivalent"},
  "files": [
    {
      "path": "relative/path.py",
      "priority": 1,
      "confidence": 0.85,
      "patterns_found": ["pattern1"],
      "migration_notes": "specific notes for this file",
      "requires_human_review": false
    }
  ]
}
Priority 1 = migrate first (no dependencies that haven't been migrated yet).
Confidence 1.0 = fully automatable, 0.0 = needs human.
Files with requires_human_review=true will be skipped by the agent."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.client = anthropic.Anthropic(api_key=config.anthropic_api_key)

    def plan(self, graph: DependencyGraph, migration_target: str) -> MigrationPlan:
        target_info = MIGRATION_TARGETS.get(migration_target, {})
        project_summary = self._build_project_summary(graph, target_info)

        message = self.client.messages.create(
            model=self.config.model,
            max_tokens=4096,
            temperature=self.config.temperature,
            system=self.SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"Migration target: {migration_target}\n"
                        f"Target description: {target_info.get('description', '')}\n\n"
                        f"Project analysis:\n{json.dumps(project_summary, indent=2)}"
                    ),
                }
            ],
        )

        raw = message.content[0].text
        plan_data = self._parse_json_response(raw)
        return self._to_domain(plan_data, migration_target, graph)

    # ── Private ───────────────────────────────────────────────────────────────

    def _build_project_summary(
        self, graph: DependencyGraph, target_info: dict
    ) -> dict:
        topo = graph.topological_order()
        third_party = graph.third_party_imports()
        summary = graph.summary()

        files_info = []
        for rel_path, analysis in graph.analyses.items():
            files_info.append(
                {
                    "path": rel_path,
                    "framework_patterns": analysis.framework_patterns,
                    "python_version_hints": analysis.python_version_hints,
                    "imports": [i.module for i in analysis.imports[:20]],
                    "function_count": len(analysis.functions),
                    "class_count": len(analysis.classes),
                    "uses_async": analysis.uses_async,
                    "third_party_deps": list(third_party.get(rel_path, set())),
                    "topo_position": topo.index(rel_path) if rel_path in topo else 999,
                    "parse_error": analysis.parse_error or None,
                }
            )

        return {
            "graph_summary": summary,
            "files": files_info,
            "source_framework": target_info.get("source_framework"),
            "target_framework": target_info.get("target_framework"),
        }

    def _parse_json_response(self, raw: str) -> dict:
        # Strip markdown fences if present
        raw = re.sub(r"```json\s*", "", raw)
        raw = re.sub(r"```\s*", "", raw)
        return json.loads(raw.strip())

    def _to_domain(
        self, data: dict, migration_target: str, graph: DependencyGraph
    ) -> MigrationPlan:
        file_plans = []
        for f in data.get("files", []):
            file_plans.append(
                FilePlan(
                    path=f["path"],
                    priority=f.get("priority", 99),
                    confidence=float(f.get("confidence", 0.5)),
                    patterns_found=f.get("patterns_found", []),
                    migration_notes=f.get("migration_notes", ""),
                    requires_human_review=f.get("requires_human_review", False),
                )
            )
        # Sort by priority then topological order
        topo = graph.topological_order()
        file_plans.sort(
            key=lambda fp: (
                fp.priority,
                topo.index(fp.path) if fp.path in topo else 999,
            )
        )

        return MigrationPlan(
            target=migration_target,
            ordered_files=file_plans,
            global_notes=data.get("global_notes", ""),
            deprecated_pattern_map=data.get("deprecated_pattern_map", {}),
            estimated_complexity=data.get("estimated_complexity", "medium"),
        )
