from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class FunctionInfo:
    name: str
    args: list[str]
    return_annotation: str
    decorators: list[str]
    is_async: bool
    line_start: int
    line_end: int
    docstring: str = ""


@dataclass
class ClassInfo:
    name: str
    bases: list[str]
    methods: list[FunctionInfo]
    decorators: list[str]
    line_start: int
    line_end: int


@dataclass
class ImportInfo:
    module: str
    names: list[str]  # empty means "import module"
    alias: str = ""
    is_from: bool = False


@dataclass
class FileAnalysis:
    path: str
    imports: list[ImportInfo] = field(default_factory=list)
    functions: list[FunctionInfo] = field(default_factory=list)
    classes: list[ClassInfo] = field(default_factory=list)
    global_vars: list[str] = field(default_factory=list)
    uses_async: bool = False
    python_version_hints: list[str] = field(default_factory=list)
    framework_patterns: list[str] = field(default_factory=list)
    raw_source: str = ""
    parse_error: str = ""

    @property
    def all_imported_modules(self) -> set[str]:
        modules: set[str] = set()
        for imp in self.imports:
            top = imp.module.split(".")[0]
            modules.add(top)
        return modules


class PythonASTParser:
    """Analyse a Python source file using the stdlib ast module."""

    # Patterns that indicate specific frameworks / problems
    FLASK_PATTERNS = [
        r"from flask",
        r"import flask",
        r"Flask\(__name__\)",
        r"@app\.route",
        r"request\.json",
        r"jsonify\(",
        r"make_response\(",
    ]
    PYTHON2_PATTERNS = [
        r"\bprint\s+['\"]",
        r"\bprint\s+[^(]",
        r"\.iteritems\(\)",
        r"\.itervalues\(\)",
        r"\.iterkeys\(\)",
        r"\bunicode\(",
        r"\bbasestring\b",
        r"\.has_key\(",
        r"raise\s+\w+,\s",
        r"except\s+\w+,\s+\w+:",
        r"exec\s+['\"]",
        r"<>\s",
    ]
    REQUESTS_PATTERNS = [
        r"import requests",
        r"from requests",
        r"requests\.get\(",
        r"requests\.post\(",
    ]

    def parse_file(self, file_path: Path) -> FileAnalysis:
        analysis = FileAnalysis(path=str(file_path))
        try:
            source = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            analysis.parse_error = str(exc)
            return analysis

        analysis.raw_source = source
        self._detect_patterns(source, analysis)

        try:
            tree = ast.parse(source, filename=str(file_path))
        except SyntaxError as exc:
            analysis.parse_error = str(exc)
            return analysis

        self._extract_imports(tree, analysis)
        self._extract_functions(tree, analysis)
        self._extract_classes(tree, analysis)
        self._extract_globals(tree, analysis)
        analysis.uses_async = self._has_async(tree)
        return analysis

    # ── Extraction helpers ────────────────────────────────────────────────────

    def _extract_imports(self, tree: ast.Module, analysis: FileAnalysis) -> None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    analysis.imports.append(
                        ImportInfo(
                            module=alias.name,
                            names=[],
                            alias=alias.asname or "",
                            is_from=False,
                        )
                    )
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = [alias.name for alias in node.names]
                analysis.imports.append(
                    ImportInfo(module=module, names=names, is_from=True)
                )

    def _extract_functions(self, tree: ast.Module, analysis: FileAnalysis) -> None:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # Skip methods — they'll be captured under their class
                if self._is_method(node, tree):
                    continue
                info = self._parse_function(node)
                analysis.functions.append(info)

    def _extract_classes(self, tree: ast.Module, analysis: FileAnalysis) -> None:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases = []
                for base in node.bases:
                    bases.append(ast.unparse(base))
                methods = []
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        methods.append(self._parse_function(item))
                decorators = [ast.unparse(d) for d in node.decorator_list]
                analysis.classes.append(
                    ClassInfo(
                        name=node.name,
                        bases=bases,
                        methods=methods,
                        decorators=decorators,
                        line_start=node.lineno,
                        line_end=node.end_lineno or node.lineno,
                    )
                )

    def _extract_globals(self, tree: ast.Module, analysis: FileAnalysis) -> None:
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        analysis.global_vars.append(target.id)

    def _parse_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> FunctionInfo:
        args = [arg.arg for arg in node.args.args]
        ret = ast.unparse(node.returns) if node.returns else ""
        decorators = [ast.unparse(d) for d in node.decorator_list]
        docstring = ast.get_docstring(node) or ""
        return FunctionInfo(
            name=node.name,
            args=args,
            return_annotation=ret,
            decorators=decorators,
            is_async=isinstance(node, ast.AsyncFunctionDef),
            line_start=node.lineno,
            line_end=node.end_lineno or node.lineno,
            docstring=docstring,
        )

    def _has_async(self, tree: ast.Module) -> bool:
        for node in ast.walk(tree):
            if isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor)):
                return True
        return False

    def _is_method(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef, tree: ast.Module
    ) -> bool:
        for parent in ast.walk(tree):
            if isinstance(parent, ast.ClassDef):
                for item in parent.body:
                    if item is node:
                        return True
        return False

    def _detect_patterns(self, source: str, analysis: FileAnalysis) -> None:
        for pattern in self.FLASK_PATTERNS:
            if re.search(pattern, source):
                analysis.framework_patterns.append("flask")
                break

        for pattern in self.PYTHON2_PATTERNS:
            if re.search(pattern, source):
                analysis.python_version_hints.append("python2")
                break

        for pattern in self.REQUESTS_PATTERNS:
            if re.search(pattern, source):
                analysis.framework_patterns.append("requests")
                break
