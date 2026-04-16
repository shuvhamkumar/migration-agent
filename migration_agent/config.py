from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Config:
    """Central configuration for the migration agent."""

    # LLM settings
    anthropic_api_key: str = ""
    model: str = "claude-opus-4-5"
    max_tokens: int = 8192
    temperature: float = 0.2

    # Agent loop settings
    max_iterations: int = 8
    iteration_timeout_seconds: int = 120

    # Sandbox settings
    sandbox_image: str = "migration-agent-sandbox:latest"
    sandbox_timeout_seconds: int = 90
    sandbox_memory_limit: str = "512m"
    sandbox_cpu_quota: int = 50000  # 50% of one CPU

    # State persistence
    db_url: str = field(
        default_factory=lambda: f"sqlite:///{Path.home()}/.migration_agent/sessions.db"
    )

    # Output
    output_dir: Path = field(default_factory=lambda: Path("migration_output"))

    def __post_init__(self):
        if not self.anthropic_api_key:
            self.anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if isinstance(self.output_dir, str):
            self.output_dir = Path(self.output_dir)

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
            model=os.environ.get("MA_MODEL", "claude-opus-4-5"),
            max_iterations=int(os.environ.get("MA_MAX_ITERATIONS", "8")),
            sandbox_timeout_seconds=int(os.environ.get("MA_SANDBOX_TIMEOUT", "90")),
            db_url=os.environ.get(
                "MA_DB_URL",
                f"sqlite:///{Path.home()}/.migration_agent/sessions.db",
            ),
        )


# Supported migration targets
MIGRATION_TARGETS = {
    "flask-to-fastapi": {
        "source_framework": "flask",
        "target_framework": "fastapi",
        "source_version": "2.x",
        "target_version": "0.111.x",
        "description": "Migrate Flask REST APIs to FastAPI with async support",
    },
    "python2-to-python3": {
        "source_framework": "python2",
        "target_framework": "python3",
        "source_version": "2.7",
        "target_version": "3.11",
        "description": "Modernise Python 2.7 code to Python 3.11",
    },
    "sync-to-async": {
        "source_framework": "django-sync",
        "target_framework": "django-async",
        "source_version": "3.x",
        "target_version": "5.x",
        "description": "Migrate synchronous Django views to async",
    },
    "requests-to-httpx": {
        "source_framework": "requests",
        "target_framework": "httpx",
        "source_version": "2.x",
        "target_version": "0.27.x",
        "description": "Replace requests with httpx for async HTTP",
    },
}
