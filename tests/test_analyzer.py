from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from migration_agent.analyzer.ast_parser import PythonASTParser
from migration_agent.analyzer.dependency_graph import DependencyGraph


# ── AST Parser ────────────────────────────────────────────────────────────────

class TestPythonASTParser:
    def setup_method(self):
        self.parser = PythonASTParser()

    def _write_temp(self, tmp_path: Path, code: str) -> Path:
        f = tmp_path / "sample.py"
        f.write_text(textwrap.dedent(code))
        return f

    def test_parses_imports(self, tmp_path):
        code = """\
            import os
            from pathlib import Path
            from flask import Flask, request
        """
        f = self._write_temp(tmp_path, code)
        analysis = self.parser.parse_file(f)
        modules = {i.module for i in analysis.imports}
        assert "os" in modules
        assert "pathlib" in modules
        assert "flask" in modules

    def test_parses_functions(self, tmp_path):
        code = """\
            def greet(name: str) -> str:
                return f"Hello {name}"

            async def fetch(url: str) -> bytes:
                ...
        """
        f = self._write_temp(tmp_path, code)
        analysis = self.parser.parse_file(f)
        names = {fn.name for fn in analysis.functions}
        assert "greet" in names
        assert "fetch" in names

    def test_detects_async(self, tmp_path):
        code = """\
            async def handler():
                await some_call()
        """
        f = self._write_temp(tmp_path, code)
        analysis = self.parser.parse_file(f)
        assert analysis.uses_async is True

    def test_detects_flask_patterns(self, tmp_path):
        code = """\
            from flask import Flask
            app = Flask(__name__)

            @app.route('/hello')
            def hello():
                return 'hi'
        """
        f = self._write_temp(tmp_path, code)
        analysis = self.parser.parse_file(f)
        assert "flask" in analysis.framework_patterns

    def test_detects_python2_patterns(self, tmp_path):
        code = """\
            print "hello world"
            for k, v in d.iteritems():
                pass
        """
        f = self._write_temp(tmp_path, code)
        analysis = self.parser.parse_file(f)
        assert "python2" in analysis.python_version_hints

    def test_parses_classes(self, tmp_path):
        code = """\
            class Foo(Base):
                def __init__(self):
                    pass

                def method(self) -> int:
                    return 42
        """
        f = self._write_temp(tmp_path, code)
        analysis = self.parser.parse_file(f)
        assert len(analysis.classes) == 1
        cls = analysis.classes[0]
        assert cls.name == "Foo"
        assert "Base" in cls.bases
        assert any(m.name == "method" for m in cls.methods)

    def test_handles_syntax_error_gracefully(self, tmp_path):
        f = tmp_path / "bad.py"
        f.write_text("def broken(:\n    pass")
        analysis = self.parser.parse_file(f)
        assert analysis.parse_error != ""

    def test_all_imported_modules(self, tmp_path):
        code = """\
            import os.path
            from collections import defaultdict
        """
        f = self._write_temp(tmp_path, code)
        analysis = self.parser.parse_file(f)
        modules = analysis.all_imported_modules
        assert "os" in modules
        assert "collections" in modules


# ── Dependency Graph ──────────────────────────────────────────────────────────

class TestDependencyGraph:
    def test_builds_from_directory(self, tmp_path):
        (tmp_path / "utils.py").write_text("def helper(): pass")
        (tmp_path / "main.py").write_text("from utils import helper")

        graph = DependencyGraph()
        graph.build(tmp_path)

        assert graph.graph.number_of_nodes() == 2

    def test_topological_order(self, tmp_path):
        (tmp_path / "a.py").write_text("X = 1")
        (tmp_path / "b.py").write_text("from a import X")

        graph = DependencyGraph()
        graph.build(tmp_path)
        order = graph.topological_order()

        # a.py (no deps) should come before b.py
        assert order.index("a.py") < order.index("b.py")

    def test_skips_pycache(self, tmp_path):
        pycache = tmp_path / "__pycache__"
        pycache.mkdir()
        (pycache / "cached.py").write_text("pass")
        (tmp_path / "real.py").write_text("pass")

        graph = DependencyGraph()
        graph.build(tmp_path)

        nodes = list(graph.graph.nodes)
        assert not any("__pycache__" in n for n in nodes)

    def test_summary(self, tmp_path):
        (tmp_path / "a.py").write_text("pass")
        (tmp_path / "b.py").write_text("pass")

        graph = DependencyGraph()
        graph.build(tmp_path)
        summary = graph.summary()

        assert summary["total_files"] == 2
        assert "has_cycles" in summary

    def test_third_party_imports(self, tmp_path):
        (tmp_path / "app.py").write_text("import flask\nimport requests")

        graph = DependencyGraph()
        graph.build(tmp_path)
        tp = graph.third_party_imports()

        assert "app.py" in tp
        assert "flask" in tp["app.py"]
        assert "requests" in tp["app.py"]
