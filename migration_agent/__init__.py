"""
migration-agent — Autonomous stateful code migration and refactoring agent.

Quick-start
-----------
>>> from migration_agent import MigrationAgent, Config
>>> cfg = Config.from_env()
>>> agent = MigrationAgent(cfg)
>>> session = agent.run(Path("./my_flask_app"), "flask-to-fastapi")
>>> print(f"Success rate: {session.success_rate:.0%}")
"""
from __future__ import annotations

from migration_agent.agent import MigrationAgent
from migration_agent.config import Config, MIGRATION_TARGETS
from migration_agent.state.models import (
    FileState,
    FileStatus,
    MigrationSession,
    SessionStatus,
    TestResult,
)

__all__ = [
    "MigrationAgent",
    "Config",
    "MIGRATION_TARGETS",
    "MigrationSession",
    "FileState",
    "FileStatus",
    "SessionStatus",
    "TestResult",
]

__version__ = "0.1.0"
