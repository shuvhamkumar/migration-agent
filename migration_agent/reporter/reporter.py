from __future__ import annotations

import difflib
import json
import shutil
from datetime import datetime
from pathlib import Path

from jinja2 import Template

from migration_agent.state.models import FileStatus, MigrationSession

REPORT_TEMPLATE = """# Migration Report
**Session ID:** {{ session.id }}
**Generated:** {{ now }}
**Source:** `{{ session.source_path }}`
**Migration target:** `{{ session.migration_target }}`

---

## Summary
| Metric | Value |
|--------|-------|
| Total files | {{ session.total_files }} |
| Passed | {{ session.passed_files }} ✅ |
| Failed | {{ session.failed_files }} ❌ |
| Skipped | {{ skipped }} ⏭ |
| Success rate | {{ "%.1f"|format(session.success_rate * 100) }}% |
| Total iterations | {{ total_iterations }} |
| Avg iterations / file | {{ "%.1f"|format(avg_iterations) }} |

---

## File Results
{% for path, file in session.files.items() %}
### `{{ path }}`
- **Status:** {{ file.status.value }}
- **Iterations used:** {{ file.iteration }}
- **Confidence:** {{ "%.0f"|format(file.confidence * 100) }}%
{% if file.test_result %}
- **Tests:** {{ file.test_result.passed }} passed / {{ file.test_result.failed }} failed
{% endif %}
{% if file.error_log %}
- **Errors encountered:** {{ file.error_log | length }}
{% endif %}
{% endfor %}

---

## Files requiring human review
{% set review_files = [] %}
{% for path, file in session.files.items() %}
{% if file.status == 'failed' %}
- `{{ path }}` — {{ file.error_log[-1] if file.error_log else 'unknown error' }}
{% endif %}
{% endfor %}
{% if not review_files %}
All files were migrated successfully.
{% endif %}
"""


class OutputReporter:
    """
    Writes the migrated files to the output directory,
    generates unified diffs, and produces a Markdown report.
    """

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir

    def write_outputs(self, session: MigrationSession, source_root: Path) -> Path:
        """
        Write all migrated files to output_dir/migrated/ and all diffs to output_dir/diffs/.
        Returns the path to the generated report.
        """
        migrated_dir = self.output_dir / "migrated"
        diffs_dir = self.output_dir / "diffs"
        migrated_dir.mkdir(parents=True, exist_ok=True)
        diffs_dir.mkdir(parents=True, exist_ok=True)

        for rel_path, file_state in session.files.items():
            if file_state.status not in (FileStatus.PASSED, FileStatus.FAILED):
                continue

            # Write migrated file
            out_file = migrated_dir / rel_path
            out_file.parent.mkdir(parents=True, exist_ok=True)

            code = (
                file_state.generated_code
                if file_state.generated_code
                else file_state.original_code
            )
            out_file.write_text(code, encoding="utf-8")

            # Write diff
            diff = self._unified_diff(
                file_state.original_code,
                code,
                f"original/{rel_path}",
                f"migrated/{rel_path}",
            )
            diff_file = diffs_dir / (rel_path.replace("/", "__") + ".diff")
            diff_file.write_text(diff, encoding="utf-8")

        # Copy unchanged files (skipped)
        for rel_path, file_state in session.files.items():
            if file_state.status == FileStatus.SKIPPED:
                src = source_root / rel_path
                dst = migrated_dir / rel_path
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.exists():
                    shutil.copy2(src, dst)

        # Write report
        report_path = self.write_report(session)

        # Write machine-readable summary
        summary_path = self.output_dir / "summary.json"
        summary_path.write_text(
            json.dumps(self._build_summary(session), indent=2), encoding="utf-8"
        )

        return report_path

    def write_report(self, session: MigrationSession) -> Path:
        total_iters = sum(f.iteration for f in session.files.values())
        n_files = max(session.total_files, 1)
        skipped = sum(
            1 for f in session.files.values() if f.status == FileStatus.SKIPPED
        )

        template = Template(REPORT_TEMPLATE)
        rendered = template.render(
            session=session,
            now=datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
            total_iterations=total_iters,
            avg_iterations=total_iters / n_files,
            skipped=skipped,
        )

        report_path = self.output_dir / "MIGRATION_REPORT.md"
        report_path.write_text(rendered, encoding="utf-8")
        return report_path

    def print_summary(self, session: MigrationSession) -> None:
        from rich.console import Console
        from rich.table import Table
        from rich import box

        console = Console()
        table = Table(
            title="Migration Summary",
            box=box.ROUNDED,
            show_header=True,
            header_style="bold cyan",
        )
        table.add_column("File", style="dim", no_wrap=True)
        table.add_column("Status")
        table.add_column("Iterations", justify="right")
        table.add_column("Tests", justify="right")

        STATUS_STYLE = {
            FileStatus.PASSED: "[green]✅ passed[/green]",
            FileStatus.FAILED: "[red]❌ failed[/red]",
            FileStatus.SKIPPED: "[yellow]⏭ skipped[/yellow]",
            FileStatus.PENDING: "[dim]pending[/dim]",
        }

        for rel_path, fs in session.files.items():
            tests = ""
            if fs.test_result:
                p, f = fs.test_result.passed, fs.test_result.failed
                tests = f"[green]{p}✓[/green] [red]{f}✗[/red]"
            table.add_row(
                rel_path,
                STATUS_STYLE.get(fs.status, fs.status.value),
                str(fs.iteration),
                tests,
            )

        console.print(table)
        console.print(
            f"\n[bold]Success rate:[/bold] "
            f"{session.success_rate:.0%}  "
            f"({session.passed_files}/{session.total_files} files)"
        )
        console.print(f"[bold]Output:[/bold] {self.output_dir}")

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _unified_diff(self, original: str, migrated: str, from_name: str, to_name: str) -> str:
        diff = difflib.unified_diff(
            original.splitlines(keepends=True),
            migrated.splitlines(keepends=True),
            fromfile=from_name,
            tofile=to_name,
        )
        return "".join(diff)

    def _build_summary(self, session: MigrationSession) -> dict:
        return {
            "session_id": session.id,
            "migration_target": session.migration_target,
            "status": session.status.value,
            "success_rate": session.success_rate,
            "total_files": session.total_files,
            "passed_files": session.passed_files,
            "failed_files": session.failed_files,
        }
