from __future__ import annotations

import json
import os
import tarfile
import tempfile
import time
from io import BytesIO
from pathlib import Path
from typing import Any

from migration_agent.config import Config
from migration_agent.state.models import TestResult

try:
    import docker
    from docker.errors import ContainerError, ImageNotFound, NotFound
    DOCKER_AVAILABLE = True
except ImportError:
    DOCKER_AVAILABLE = False


SANDBOX_DOCKERFILE = """
FROM python:3.11-slim

WORKDIR /workspace

# Install test dependencies
RUN pip install --no-cache-dir \\
    pytest==8.2.0 \\
    pytest-json-report==1.5.0 \\
    pytest-asyncio==0.23.7 \\
    fastapi==0.111.0 \\
    httpx==0.27.0 \\
    pydantic==2.7.0 \\
    hypothesis==6.100.0

# No network access during tests (enforced by docker run --network=none)
CMD ["pytest", "--tb=short", "--json-report", "--json-report-file=/workspace/report.json", "-q"]
"""

FALLBACK_TEST_RUNNER = """
Runs tests in a subprocess (no Docker). Used for dev/CI without Docker daemon.
"""


class SandboxExecutor:
    """
    Executes generated code + tests inside an isolated Docker container.
    Falls back to subprocess execution if Docker is unavailable.
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self._client: Any = None
        self._docker_ready = False

        if DOCKER_AVAILABLE:
            try:
                self._client = docker.from_env()
                self._client.ping()
                self._docker_ready = True
                self._ensure_image()
            except Exception:
                self._docker_ready = False

    def execute(
        self,
        generated_code: str,
        test_code: str,
        source_file_name: str,
    ) -> TestResult:
        """
        Run the test suite against the generated code.
        Returns a structured TestResult with pass/fail counts and raw output.
        """
        if self._docker_ready:
            return self._run_in_docker(generated_code, test_code, source_file_name)
        return self._run_in_subprocess(generated_code, test_code, source_file_name)

    # ── Docker execution ──────────────────────────────────────────────────────

    def _run_in_docker(
        self, generated_code: str, test_code: str, source_file_name: str
    ) -> TestResult:
        archive = self._build_tar_archive(generated_code, test_code, source_file_name)

        container = self._client.containers.create(
            image=self.config.sandbox_image,
            command=[
                "pytest",
                "--tb=short",
                "--json-report",
                "--json-report-file=/workspace/report.json",
                "-q",
                "/workspace/",
            ],
            working_dir="/workspace",
            network_disabled=True,  # No outbound network
            mem_limit=self.config.sandbox_memory_limit,
            cpu_quota=self.config.sandbox_cpu_quota,
            read_only=False,
            security_opt=["no-new-privileges"],
        )

        try:
            container.put_archive("/workspace", archive)
            container.start()
            exit_code = container.wait(timeout=self.config.sandbox_timeout_seconds)["StatusCode"]
            stdout = container.logs(stdout=True, stderr=False).decode("utf-8", errors="replace")
            stderr = container.logs(stdout=False, stderr=True).decode("utf-8", errors="replace")

            # Try to fetch the JSON report
            report_data = self._fetch_json_report(container)
            return self._parse_result(exit_code, stdout, stderr, report_data)

        except Exception as exc:
            return TestResult(
                exit_code=1,
                stderr=f"Sandbox error: {exc}",
                stdout="",
            )
        finally:
            try:
                container.remove(force=True)
            except Exception:
                pass

    def _fetch_json_report(self, container: Any) -> dict | None:
        try:
            bits, _ = container.get_archive("/workspace/report.json")
            buf = BytesIO()
            for chunk in bits:
                buf.write(chunk)
            buf.seek(0)
            with tarfile.open(fileobj=buf) as tar:
                member = tar.getmembers()[0]
                f = tar.extractfile(member)
                if f:
                    return json.loads(f.read().decode("utf-8"))
        except Exception:
            pass
        return None

    def _build_tar_archive(
        self, generated_code: str, test_code: str, source_file_name: str
    ) -> bytes:
        buf = BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for name, content in [
                (source_file_name, generated_code),
                (f"test_{source_file_name}", test_code),
            ]:
                encoded = content.encode("utf-8")
                info = tarfile.TarInfo(name=name)
                info.size = len(encoded)
                tar.addfile(info, BytesIO(encoded))
        return buf.getvalue()

    # ── Subprocess fallback ───────────────────────────────────────────────────

    @staticmethod
    def _pytest_available() -> bool:
        """Check whether pytest is importable in the current interpreter."""
        import importlib.util
        return importlib.util.find_spec("pytest") is not None

    def _run_in_subprocess(
        self, generated_code: str, test_code: str, source_file_name: str
    ) -> TestResult:
        import subprocess
        import sys

        if not self._pytest_available():
            return TestResult(
                exit_code=1,
                stderr=(
                    "pytest is not installed in this Python environment. "
                    f"Run: {sys.executable} -m pip install pytest pytest-json-report"
                ),
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            (tmp / source_file_name).write_text(generated_code, encoding="utf-8")
            test_file = tmp / f"test_{source_file_name}"
            test_file.write_text(test_code, encoding="utf-8")
            report_file = tmp / "report.json"

            # Use sys.executable so we always get the same Python that launched us
            cmd = [
                sys.executable, "-m", "pytest",
                str(test_file),
                "--tb=short",
                "--json-report",
                f"--json-report-file={report_file}",
                "-q",
            ]

            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(tmp),
                    capture_output=True,
                    text=True,
                    timeout=self.config.sandbox_timeout_seconds,
                )
                report_data = None
                if report_file.exists():
                    report_data = json.loads(report_file.read_text())
                return self._parse_result(
                    proc.returncode, proc.stdout, proc.stderr, report_data
                )
            except subprocess.TimeoutExpired:
                return TestResult(
                    exit_code=1,
                    stderr=f"Test execution timed out after {self.config.sandbox_timeout_seconds}s",
                )
            except Exception as exc:
                return TestResult(exit_code=1, stderr=str(exc))

    # ── Result parsing ────────────────────────────────────────────────────────

    def _parse_result(
        self,
        exit_code: int,
        stdout: str,
        stderr: str,
        report: dict | None,
    ) -> TestResult:
        result = TestResult(
            exit_code=exit_code,
            stdout=stdout[:10_000],
            stderr=stderr[:5_000],
        )

        if report:
            summary = report.get("summary", {})
            result.passed = summary.get("passed", 0)
            result.failed = summary.get("failed", 0)
            result.errors = summary.get("error", 0)
            result.duration = report.get("duration", 0.0)

            failures = []
            for test in report.get("tests", []):
                if test.get("outcome") in ("failed", "error"):
                    failures.append(
                        {
                            "nodeid": test.get("nodeid", ""),
                            "message": test.get("call", {}).get("longrepr", ""),
                        }
                    )
            result.failures = failures
        else:
            # Parse from stdout as fallback
            import re
            m = re.search(r"(\d+) passed", stdout)
            if m:
                result.passed = int(m.group(1))
            m = re.search(r"(\d+) failed", stdout)
            if m:
                result.failed = int(m.group(1))
            m = re.search(r"(\d+) error", stdout)
            if m:
                result.errors = int(m.group(1))

        return result

    # ── Image management ──────────────────────────────────────────────────────

    def _ensure_image(self) -> None:
        try:
            self._client.images.get(self.config.sandbox_image)
        except ImageNotFound:
            self._build_image()

    def _build_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dockerfile = Path(tmpdir) / "Dockerfile"
            dockerfile.write_text(SANDBOX_DOCKERFILE)
            self._client.images.build(
                path=str(tmpdir),
                tag=self.config.sandbox_image,
                rm=True,
            )
