from __future__ import annotations

import time
from pathlib import Path

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn

from migration_agent.analyzer.ast_parser import PythonASTParser
from migration_agent.analyzer.dependency_graph import DependencyGraph
from migration_agent.config import Config
from migration_agent.feedback.error_agent import ErrorFeedbackAgent
from migration_agent.generator.code_generator import CodeGenerator
from migration_agent.generator.test_generator import TestGenerator
from migration_agent.planner.planner import MigrationPlan, MigrationPlanner
from migration_agent.reporter.reporter import OutputReporter
from migration_agent.sandbox.executor import SandboxExecutor
from migration_agent.state.manager import StateManager
from migration_agent.state.models import (
    FileState,
    FileStatus,
    MigrationSession,
    SessionStatus,
)

console = Console()


class MigrationAgent:
    """
    The top-level orchestrator.

    For each file in the migration plan:
      1. Generate migrated code (CodeGenerator)
      2. Generate tests (TestGenerator)
      3. Execute in sandbox (SandboxExecutor)
      4. If tests fail → ErrorFeedbackAgent → back to step 1
      5. Repeat up to config.max_iterations
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self.state_manager = StateManager(config.db_url)
        self.planner = MigrationPlanner(config)
        self.code_generator = CodeGenerator(config)
        self.test_generator = TestGenerator(config)
        self.sandbox = SandboxExecutor(config)
        self.error_agent = ErrorFeedbackAgent(config)

    # ── Public API ─────────────────────────────────────────────────────────────

    def run(self, source_path: Path, migration_target: str) -> MigrationSession:
        """
        Run a full migration from source_path using the given migration_target key.
        Returns the completed MigrationSession.
        """
        session = self._init_session(source_path, migration_target)
        console.rule(f"[bold cyan]Migration Agent — {migration_target}[/bold cyan]")
        console.print(f"Session ID: [dim]{session.id}[/dim]")
        console.print(f"Source:     {source_path}")
        console.print()

        # ── Step 1: Analyse ───────────────────────────────────────────────────
        console.print("[bold]Step 1/4[/bold] Analysing codebase...")
        graph = DependencyGraph()
        graph.build(source_path)
        summary = graph.summary()
        console.print(
            f"  Found {summary['total_files']} Python files, "
            f"{'has cycles' if summary['has_cycles'] else 'no cycles'} in import graph"
        )

        # ── Step 2: Plan ──────────────────────────────────────────────────────
        console.print("[bold]Step 2/4[/bold] Building migration plan with LLM...")
        plan = self.planner.plan(graph, migration_target)
        console.print(
            f"  Complexity: [yellow]{plan.estimated_complexity}[/yellow]  |  "
            f"Files to migrate: {len(plan.ordered_files)}"
        )
        console.print(f"  {plan.global_notes[:120]}..." if len(plan.global_notes) > 120 else f"  {plan.global_notes}")

        # Populate session.files from plan
        for file_plan in plan.ordered_files:
            rel_path = file_plan.path
            original_code = ""
            try:
                original_code = (source_path / rel_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
            session.files[rel_path] = FileState(
                path=rel_path,
                original_code=original_code,
                confidence=file_plan.confidence,
                status=(
                    FileStatus.SKIPPED
                    if file_plan.requires_human_review
                    else FileStatus.PENDING
                ),
            )

        session.migration_plan = [fp.path for fp in plan.ordered_files]
        session.status = SessionStatus.RUNNING
        self.state_manager.save_session(session)

        # ── Step 3: Migrate (the agentic loop) ───────────────────────────────
        console.print(f"[bold]Step 3/4[/bold] Running agentic migration loop...\n")
        migrateable = [fp for fp in plan.ordered_files if not fp.requires_human_review]

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            for file_plan in migrateable:
                task = progress.add_task(
                    f"[cyan]{file_plan.path}[/cyan]", total=None
                )
                file_state = session.files[file_plan.path]

                # Load related files (direct dependencies) for context
                related_files = self._load_related_files(
                    source_path, graph, file_plan.path
                )

                file_state = self._migrate_file(
                    file_state=file_state,
                    file_plan=file_plan,
                    migration_target=migration_target,
                    related_files=related_files,
                    progress=progress,
                    task=task,
                )
                session.files[file_plan.path] = file_state
                self.state_manager.save_session(session)
                progress.remove_task(task)

                icon = "✅" if file_state.status == FileStatus.PASSED else "❌"
                iters = f"({file_state.iteration} iter)"
                console.print(f"  {icon} {file_plan.path} {iters}")

        # ── Step 4: Report ────────────────────────────────────────────────────
        console.print(f"\n[bold]Step 4/4[/bold] Writing outputs...")
        session.status = (
            SessionStatus.COMPLETED
            if session.failed_files == 0
            else SessionStatus.PARTIAL
        )
        self.state_manager.save_session(session)

        reporter = OutputReporter(self.config.output_dir)
        report_path = reporter.write_outputs(session, source_path)
        reporter.print_summary(session)
        console.print(f"\nReport: {report_path}")

        return session

    def resume(self, session_id: str, source_path: Path) -> MigrationSession:
        """Resume a previously interrupted session."""
        session = self.state_manager.load_session(session_id)
        if session is None:
            raise ValueError(f"Session {session_id} not found")

        console.print(f"[yellow]Resuming session {session_id}[/yellow]")
        pending = [
            path
            for path, fs in session.files.items()
            if fs.status in (FileStatus.PENDING, FileStatus.FAILED)
        ]
        console.print(f"  {len(pending)} files remaining")

        # Re-build graph for related-file context
        graph = DependencyGraph()
        graph.build(source_path)
        plan = self.planner.plan(graph, session.migration_target)
        plan_map = {fp.path: fp for fp in plan.ordered_files}

        for path in pending:
            file_state = session.files[path]
            file_plan = plan_map.get(path)
            if file_plan is None:
                continue
            related = self._load_related_files(source_path, graph, path)
            file_state = self._migrate_file(
                file_state=file_state,
                file_plan=file_plan,
                migration_target=session.migration_target,
                related_files=related,
            )
            session.files[path] = file_state
            self.state_manager.save_session(session)

        session.status = (
            SessionStatus.COMPLETED
            if session.failed_files == 0
            else SessionStatus.PARTIAL
        )
        self.state_manager.save_session(session)

        reporter = OutputReporter(self.config.output_dir)
        reporter.write_outputs(session, source_path)
        reporter.print_summary(session)
        return session

    # ── Core migration loop ────────────────────────────────────────────────────

    def _migrate_file(
        self,
        file_state: FileState,
        file_plan,
        migration_target: str,
        related_files: dict[str, str],
        progress=None,
        task=None,
    ) -> FileState:
        file_state.status = FileStatus.GENERATING

        for iteration in range(self.config.max_iterations):
            # ── Generate code ──────────────────────────────────────────────
            if progress and task is not None:
                progress.update(
                    task,
                    description=(
                        f"[cyan]{file_plan.path}[/cyan] "
                        f"[dim]iter {iteration + 1}/{self.config.max_iterations} — generating[/dim]"
                    ),
                )

            if iteration == 0 or not file_state.generated_code:
                file_state = self.code_generator.generate(
                    file_state, file_plan, migration_target, related_files
                )
            # On later iterations, ErrorFeedbackAgent has already updated generated_code

            # ── Generate tests ─────────────────────────────────────────────
            if progress and task is not None:
                progress.update(
                    task,
                    description=(
                        f"[cyan]{file_plan.path}[/cyan] "
                        f"[dim]iter {iteration + 1} — generating tests[/dim]"
                    ),
                )

            test_code = self.test_generator.generate(file_state, migration_target)
            file_state.generated_tests = test_code
            file_state.status = FileStatus.TESTING

            # ── Run in sandbox ─────────────────────────────────────────────
            if progress and task is not None:
                progress.update(
                    task,
                    description=(
                        f"[cyan]{file_plan.path}[/cyan] "
                        f"[dim]iter {iteration + 1} — running tests[/dim]"
                    ),
                )

            source_file_name = Path(file_plan.path).name
            test_result = self.sandbox.execute(
                file_state.generated_code,
                test_code,
                source_file_name,
            )
            file_state.test_result = test_result

            # ── Evaluate ───────────────────────────────────────────────────
            if test_result.exit_code == 0 and test_result.failed == 0 and test_result.errors == 0:
                file_state.status = FileStatus.PASSED
                return file_state

            # Tests failed — run feedback agent to fix
            if progress and task is not None:
                progress.update(
                    task,
                    description=(
                        f"[cyan]{file_plan.path}[/cyan] "
                        f"[dim]iter {iteration + 1} — {test_result.failed}f/{test_result.errors}e — fixing[/dim]"
                    ),
                )

            file_state = self.error_agent.process(file_state, test_result)

        # Max iterations reached
        file_state.status = FileStatus.FAILED
        return file_state

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _init_session(self, source_path: Path, migration_target: str) -> MigrationSession:
        session = MigrationSession(
            source_path=str(source_path),
            migration_target=migration_target,
            status=SessionStatus.PENDING,
        )
        return self.state_manager.create_session(session)

    def _load_related_files(
        self, source_root: Path, graph: DependencyGraph, file_path: str
    ) -> dict[str, str]:
        related: dict[str, str] = {}
        for dep in graph.dependencies(file_path)[:3]:
            full_path = source_root / dep
            if full_path.exists():
                try:
                    code = full_path.read_text(encoding="utf-8", errors="replace")
                    related[dep] = code[:1500]  # trim for context budget
                except OSError:
                    pass
        return related
