from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table
from rich import box

app = typer.Typer(
    name="migration-agent",
    help="Autonomous stateful code migration and refactoring agent.",
    add_completion=False,
    rich_markup_mode="rich",
)
console = Console()


def _get_config() -> "Config":  # type: ignore[name-defined]
    from migration_agent.config import Config
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        console.print(
            "[red]Error:[/red] ANTHROPIC_API_KEY environment variable is not set."
        )
        raise typer.Exit(1)
    return Config.from_env()


@app.command("run")
def run_migration(
    source: Path = typer.Argument(..., help="Path to the legacy codebase directory"),
    target: str = typer.Option(
        ..., "--target", "-t",
        help="Migration target key (e.g. flask-to-fastapi, python2-to-python3)",
    ),
    output: Path = typer.Option(
        Path("migration_output"), "--output", "-o",
        help="Output directory for migrated files and reports",
    ),
    max_iterations: int = typer.Option(
        8, "--max-iter", help="Maximum fix iterations per file"
    ),
    model: str = typer.Option(
        "claude-opus-4-5", "--model", help="Anthropic model to use"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Analyse only, no LLM calls"),
) -> None:
    """
    [bold]Run a full migration[/bold] on a legacy Python codebase.

    Example:
      migration-agent run ./my_flask_app --target flask-to-fastapi
    """
    from migration_agent.config import Config, MIGRATION_TARGETS
    from migration_agent.agent import MigrationAgent

    if not source.is_dir():
        console.print(f"[red]Error:[/red] {source} is not a directory.")
        raise typer.Exit(1)

    if target not in MIGRATION_TARGETS:
        valid = ", ".join(MIGRATION_TARGETS.keys())
        console.print(f"[red]Error:[/red] Unknown target '{target}'. Valid: {valid}")
        raise typer.Exit(1)

    config = _get_config()
    config.max_iterations = max_iterations
    config.model = model
    config.output_dir = output

    if dry_run:
        _dry_run_analysis(source)
        return

    agent = MigrationAgent(config)
    session = agent.run(source.resolve(), target)

    raise typer.Exit(0 if session.failed_files == 0 else 1)


@app.command("resume")
def resume_migration(
    session_id: str = typer.Argument(..., help="Session ID to resume"),
    source: Path = typer.Argument(..., help="Path to the original source directory"),
) -> None:
    """Resume an interrupted migration session."""
    from migration_agent.agent import MigrationAgent

    config = _get_config()
    agent = MigrationAgent(config)
    agent.resume(session_id, source.resolve())


@app.command("list")
def list_sessions() -> None:
    """List all migration sessions."""
    from migration_agent.config import Config
    from migration_agent.state.manager import StateManager

    config = Config.from_env()
    manager = StateManager(config.db_url)
    sessions = manager.list_sessions()

    if not sessions:
        console.print("[dim]No sessions found.[/dim]")
        return

    table = Table(title="Migration Sessions", box=box.ROUNDED)
    table.add_column("ID", style="dim", width=12)
    table.add_column("Source")
    table.add_column("Target")
    table.add_column("Status")
    table.add_column("Created")

    STATUS_COLOR = {
        "completed": "green",
        "partial": "yellow",
        "failed": "red",
        "running": "cyan",
        "pending": "dim",
    }

    for s in sessions:
        status = s["status"]
        color = STATUS_COLOR.get(status, "white")
        table.add_row(
            s["id"][:8] + "…",
            s["source_path"][-40:],
            s["migration_target"],
            f"[{color}]{status}[/{color}]",
            s["created_at"][:19],
        )

    console.print(table)


@app.command("inspect")
def inspect_session(
    session_id: str = typer.Argument(..., help="Session ID to inspect"),
) -> None:
    """Show detailed status of a migration session."""
    from migration_agent.config import Config
    from migration_agent.state.manager import StateManager
    from migration_agent.reporter.reporter import OutputReporter

    config = Config.from_env()
    manager = StateManager(config.db_url)
    session = manager.load_session(session_id)

    if session is None:
        console.print(f"[red]Session {session_id} not found.[/red]")
        raise typer.Exit(1)

    reporter = OutputReporter(config.output_dir)
    reporter.print_summary(session)


@app.command("targets")
def list_targets() -> None:
    """List all supported migration targets."""
    from migration_agent.config import MIGRATION_TARGETS

    table = Table(title="Supported Migration Targets", box=box.ROUNDED)
    table.add_column("Key", style="bold cyan")
    table.add_column("Description")
    table.add_column("From")
    table.add_column("To")

    for key, info in MIGRATION_TARGETS.items():
        table.add_row(
            key,
            info["description"],
            f"{info['source_framework']} {info.get('source_version', '')}",
            f"{info['target_framework']} {info.get('target_version', '')}",
        )
    console.print(table)


# ── Dry-run helper ─────────────────────────────────────────────────────────────

def _dry_run_analysis(source: Path) -> None:
    from migration_agent.analyzer.dependency_graph import DependencyGraph

    console.print("[yellow]Dry run — analysing without LLM calls[/yellow]\n")
    graph = DependencyGraph()
    graph.build(source)
    summary = graph.summary()

    console.print(f"Total Python files: [bold]{summary['total_files']}[/bold]")
    console.print(f"Import edges:       [bold]{summary['total_imports']}[/bold]")
    console.print(f"Cycles:             [bold]{'yes' if summary['has_cycles'] else 'no'}[/bold]")
    console.print(f"\nEntry points:")
    for ep in summary["entry_points"][:10]:
        console.print(f"  • {ep}")

    console.print("\nThird-party imports per file:")
    for fp, pkgs in list(graph.third_party_imports().items())[:15]:
        console.print(f"  {fp}: [dim]{', '.join(sorted(pkgs))}[/dim]")


if __name__ == "__main__":
    app()
