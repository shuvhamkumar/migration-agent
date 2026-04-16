from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import networkx as nx

from migration_agent.analyzer.ast_parser import FileAnalysis, PythonASTParser

if TYPE_CHECKING:
    pass


class DependencyGraph:
    """
    Builds a directed import graph for a Python project.

    Nodes are relative module paths (e.g. 'app.routes.users').
    Edges point from importer → imported.
    """

    def __init__(self) -> None:
        self.graph: nx.DiGraph = nx.DiGraph()
        self.analyses: dict[str, FileAnalysis] = {}  # rel_path → analysis
        self._parser = PythonASTParser()

    # ── Build ─────────────────────────────────────────────────────────────────

    def build(self, project_root: Path) -> None:
        py_files = sorted(project_root.rglob("*.py"))
        py_files = [
            f
            for f in py_files
            if not any(
                part in f.parts
                for part in ("__pycache__", ".venv", "venv", "env", ".tox", "node_modules")
            )
        ]

        # First pass: parse all files
        for py_file in py_files:
            rel = py_file.relative_to(project_root)
            module_key = self._path_to_module(rel)
            analysis = self._parser.parse_file(py_file)
            self.analyses[str(rel)] = analysis
            self.graph.add_node(str(rel), module=module_key, analysis=analysis)

        # Second pass: resolve edges
        known_modules = {
            self.graph.nodes[n]["module"]: n for n in self.graph.nodes
        }
        for rel_path, analysis in self.analyses.items():
            for imp in analysis.imports:
                target_node = known_modules.get(imp.module)
                if target_node and target_node != rel_path:
                    self.graph.add_edge(rel_path, target_node)

    # ── Queries ───────────────────────────────────────────────────────────────

    def topological_order(self) -> list[str]:
        """
        Return files ordered so dependencies come before dependents.
        Falls back to DFS sort if a cycle exists.
        """
        try:
            return list(reversed(list(nx.topological_sort(self.graph))))
        except nx.NetworkXUnfeasible:
            # Cycle detected — use DFS order as best effort
            return list(nx.dfs_preorder_nodes(self.graph))

    def dependents(self, file_path: str) -> list[str]:
        """Files that import the given file."""
        return list(self.graph.predecessors(file_path))

    def dependencies(self, file_path: str) -> list[str]:
        """Files that the given file imports."""
        return list(self.graph.successors(file_path))

    def third_party_imports(self) -> dict[str, set[str]]:
        """Map of file → set of third-party packages it imports."""
        stdlib = self._stdlib_modules()
        result: dict[str, set[str]] = {}
        for rel_path, analysis in self.analyses.items():
            third_party = set()
            for imp in analysis.imports:
                top = imp.module.split(".")[0]
                if top and top not in stdlib and not self._is_local(top):
                    third_party.add(top)
            if third_party:
                result[rel_path] = third_party
        return result

    def summary(self) -> dict:
        return {
            "total_files": self.graph.number_of_nodes(),
            "total_imports": self.graph.number_of_edges(),
            "has_cycles": not nx.is_directed_acyclic_graph(self.graph),
            "entry_points": [
                n
                for n in self.graph.nodes
                if self.graph.in_degree(n) == 0
            ],
        }

    # ── Private ───────────────────────────────────────────────────────────────

    @staticmethod
    def _path_to_module(rel: Path) -> str:
        parts = list(rel.parts)
        if parts[-1] == "__init__.py":
            parts = parts[:-1]
        elif parts[-1].endswith(".py"):
            parts[-1] = parts[-1][:-3]
        return ".".join(parts)

    @staticmethod
    def _is_local(module: str) -> bool:
        return module.startswith(".")

    @staticmethod
    def _stdlib_modules() -> set[str]:
        import sys
        return sys.stdlib_module_names  # type: ignore[attr-defined]
