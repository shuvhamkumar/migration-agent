#!/usr/bin/env python3
"""
Inspect a migration session stored in the SQLite DB.

Usage:
    python scripts/inspect_session.py <session-id>
    python scripts/inspect_session.py --list
    python scripts/inspect_session.py --last
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


def _get_manager():
    from migration_agent.config import Config
    from migration_agent.state.manager import StateManager
    return StateManager(Config.from_env().db_url)


def list_sessions() -> None:
    mgr = _get_manager()
    sessions = mgr.list_sessions()
    mgr.close()
    if not sessions:
        print("No sessions found.")
        return
    print(f"{'ID':>10}  {'Target':<22} {'Status':<12}  {'Created':<20}  Source")
    print("-" * 90)
    for s in sessions:
        print(
            f"{s['id'][:10]}  {s['migration_target']:<22} {s['status']:<12}  "
            f"{s['created_at'][:19]}  {s['source_path']}"
        )


def inspect_session(session_id: str) -> None:
    mgr = _get_manager()
    session = mgr.load_session(session_id)
    mgr.close()

    if session is None:
        print(f"Session {session_id!r} not found.")
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"Session {session.id}")
    print(f"{'='*60}")
    print(f"Source:   {session.source_path}")
    print(f"Target:   {session.migration_target}")
    print(f"Status:   {session.status.value}")
    print(f"Created:  {session.created_at}")
    print(f"Updated:  {session.updated_at}")
    print(f"\nFiles: {session.total_files} total  "
          f"({session.passed_files} passed / {session.failed_files} failed)")
    print(f"Success rate: {session.success_rate:.1%}")
    print()

    for path, fs in session.files.items():
        icon = {"passed": "✅", "failed": "❌", "skipped": "⏭", "pending": "⋯"}.get(
            fs.status.value, "?"
        )
        tr = fs.test_result
        test_str = f"  [{tr.passed}✓ {tr.failed}✗]" if tr else ""
        print(f"  {icon} {path:<40}  iter={fs.iteration}  conf={fs.confidence:.0%}{test_str}")
        if fs.error_log:
            for err in fs.error_log[-2:]:
                print(f"       ↳ {err}")

    if session.migration_plan:
        print(f"\nMigration order: {' → '.join(session.migration_plan)}")


def inspect_last() -> None:
    mgr = _get_manager()
    sessions = mgr.list_sessions()
    mgr.close()
    if not sessions:
        print("No sessions found.")
        return
    inspect_session(sessions[0]["id"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("session_id", nargs="?", help="Session ID to inspect")
    parser.add_argument("--list", "-l", action="store_true", help="List all sessions")
    parser.add_argument("--last", action="store_true", help="Inspect the most recent session")
    args = parser.parse_args()

    if args.list:
        list_sessions()
    elif args.last:
        inspect_last()
    elif args.session_id:
        inspect_session(args.session_id)
    else:
        parser.print_help()
