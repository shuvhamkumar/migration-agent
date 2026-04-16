from __future__ import annotations

import json
from pathlib import Path

import pytest

from migration_agent.reporter.reporter import OutputReporter
from migration_agent.state.models import (
    FileState,
    FileStatus,
    MigrationSession,
    SessionStatus,
    TestResult,
)


@pytest.fixture
def output_dir(tmp_path) -> Path:
    d = tmp_path / "output"
    d.mkdir()
    return d


@pytest.fixture
def session() -> MigrationSession:
    s = MigrationSession(
        source_path="/tmp/project",
        migration_target="flask-to-fastapi",
        status=SessionStatus.COMPLETED,
    )

    passed_file = FileState(
        path="app.py",
        status=FileStatus.PASSED,
        original_code="from flask import Flask\napp = Flask(__name__)",
        generated_code="from fastapi import FastAPI\napp = FastAPI()",
        iteration=2,
        confidence=0.9,
        test_result=TestResult(passed=5, failed=0, exit_code=0),
    )

    failed_file = FileState(
        path="models.py",
        status=FileStatus.FAILED,
        original_code="class Old: pass",
        generated_code="class New: pass",
        iteration=8,
        confidence=0.4,
        error_log=["TypeError: something went wrong"],
        test_result=TestResult(passed=0, failed=2, exit_code=1),
    )

    skipped_file = FileState(
        path="legacy.py",
        status=FileStatus.SKIPPED,
        original_code="# legacy code",
    )

    s.files = {
        "app.py": passed_file,
        "models.py": failed_file,
        "legacy.py": skipped_file,
    }
    return s


class TestOutputReporter:
    def test_write_migrated_files(self, output_dir, session, tmp_path):
        source_root = tmp_path / "source"
        source_root.mkdir()
        (source_root / "app.py").write_text("original app")
        (source_root / "models.py").write_text("original models")
        (source_root / "legacy.py").write_text("# legacy code")

        reporter = OutputReporter(output_dir)
        report_path = reporter.write_outputs(session, source_root)

        # Migrated files should exist
        assert (output_dir / "migrated" / "app.py").exists()
        assert (output_dir / "migrated" / "models.py").exists()

        # Passed file should have generated content
        content = (output_dir / "migrated" / "app.py").read_text()
        assert "FastAPI" in content

    def test_generates_diffs(self, output_dir, session, tmp_path):
        source_root = tmp_path / "source"
        source_root.mkdir()
        (source_root / "legacy.py").write_text("# legacy code")

        reporter = OutputReporter(output_dir)
        reporter.write_outputs(session, source_root)

        diffs_dir = output_dir / "diffs"
        assert diffs_dir.exists()
        diff_files = list(diffs_dir.glob("*.diff"))
        assert len(diff_files) >= 1

    def test_diff_contains_changes(self, output_dir, session, tmp_path):
        source_root = tmp_path / "source"
        source_root.mkdir()
        (source_root / "legacy.py").write_text("# legacy code")

        reporter = OutputReporter(output_dir)
        reporter.write_outputs(session, source_root)

        diff_file = output_dir / "diffs" / "app.py.diff"
        assert diff_file.exists()
        diff_content = diff_file.read_text()
        assert "---" in diff_content
        assert "+++" in diff_content
        assert "Flask" in diff_content or "FastAPI" in diff_content

    def test_generates_markdown_report(self, output_dir, session, tmp_path):
        source_root = tmp_path / "source"
        source_root.mkdir()
        (source_root / "legacy.py").write_text("# legacy code")

        reporter = OutputReporter(output_dir)
        report_path = reporter.write_outputs(session, source_root)

        assert report_path.exists()
        content = report_path.read_text()
        assert "# Migration Report" in content
        assert "flask-to-fastapi" in content

    def test_generates_json_summary(self, output_dir, session, tmp_path):
        source_root = tmp_path / "source"
        source_root.mkdir()
        (source_root / "legacy.py").write_text("# legacy code")

        reporter = OutputReporter(output_dir)
        reporter.write_outputs(session, source_root)

        summary_path = output_dir / "summary.json"
        assert summary_path.exists()
        data = json.loads(summary_path.read_text())
        assert "success_rate" in data
        assert "total_files" in data
        assert data["total_files"] == 3

    def test_report_includes_success_rate(self, output_dir, session, tmp_path):
        source_root = tmp_path / "source"
        source_root.mkdir()
        (source_root / "legacy.py").write_text("# legacy code")

        reporter = OutputReporter(output_dir)
        report_path = reporter.write_outputs(session, source_root)
        content = report_path.read_text()

        # 1/2 non-skipped files passed = 33% or similar
        assert "%" in content

    def test_unified_diff_format(self, output_dir, session, tmp_path):
        reporter = OutputReporter(output_dir)
        diff = reporter._unified_diff(
            "line1\nline2\n",
            "line1\nline2_modified\n",
            "original.py",
            "migrated.py",
        )
        assert "---" in diff
        assert "+++" in diff
        assert "-line2" in diff
        assert "+line2_modified" in diff

    def test_skipped_files_copied(self, output_dir, session, tmp_path):
        source_root = tmp_path / "source"
        source_root.mkdir()
        original_content = "# This is the legacy file"
        (source_root / "legacy.py").write_text(original_content)

        reporter = OutputReporter(output_dir)
        reporter.write_outputs(session, source_root)

        skipped_dest = output_dir / "migrated" / "legacy.py"
        assert skipped_dest.exists()
        assert skipped_dest.read_text() == original_content
