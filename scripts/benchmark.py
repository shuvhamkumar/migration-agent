#!/usr/bin/env python3
"""
Benchmark the migration agent against a curated list of open-source Flask
projects cloned from GitHub.

Usage:
    python scripts/benchmark.py --target flask-to-fastapi
    python scripts/benchmark.py --target python2-to-python3 --max-iter 5
    python scripts/benchmark.py --list-repos

The script:
  1. Clones each benchmark repo to a temp directory
  2. Runs the agent (max 3 iterations by default for speed)
  3. Collects pass/fail/success-rate per repo
  4. Prints a table and writes results/benchmark_<timestamp>.json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path

# Add project root to path so we can import migration_agent without install
sys.path.insert(0, str(Path(__file__).parent.parent))

# ── Benchmark targets ─────────────────────────────────────────────────────────

FLASK_REPOS = [
    {
        "name": "flask-todo-api",
        "url": "https://github.com/mjhea0/flask-todo-api",
        "commit": None,  # None = latest main
    },
    {
        "name": "flask-restful-example",
        "url": "https://github.com/twintproject/twint",
        "commit": None,
    },
    # Add more repos here as you build your benchmark suite
]

PY2_REPOS: list[dict] = []   # Add Python 2 repos here


@dataclass
class RepoResult:
    name: str
    url: str
    target: str
    total_files: int
    passed_files: int
    failed_files: int
    success_rate: float
    avg_iterations: float
    duration_seconds: float
    error: str = ""


def clone_repo(url: str, commit: str | None, dest: Path) -> bool:
    """Shallow-clone a repo to dest. Returns True on success."""
    try:
        subprocess.run(
            ["git", "clone", "--depth=1", url, str(dest)],
            check=True,
            capture_output=True,
            timeout=120,
        )
        if commit:
            subprocess.run(
                ["git", "checkout", commit],
                cwd=str(dest),
                check=True,
                capture_output=True,
            )
        return True
    except Exception as exc:
        print(f"  Clone failed: {exc}")
        return False


def run_benchmark(
    repos: list[dict],
    migration_target: str,
    max_iterations: int,
    model: str,
) -> list[RepoResult]:
    from migration_agent.agent import MigrationAgent
    from migration_agent.config import Config

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        print("[error] ANTHROPIC_API_KEY not set")
        sys.exit(1)

    cfg = Config(
        anthropic_api_key=api_key,
        model=model,
        max_iterations=max_iterations,
    )

    results: list[RepoResult] = []

    for repo in repos:
        print(f"\n{'='*60}")
        print(f"Benchmarking: {repo['name']}")
        print(f"  URL: {repo['url']}")
        print(f"  Target: {migration_target}")
        print(f"{'='*60}")

        result = RepoResult(
            name=repo["name"],
            url=repo["url"],
            target=migration_target,
            total_files=0,
            passed_files=0,
            failed_files=0,
            success_rate=0.0,
            avg_iterations=0.0,
            duration_seconds=0.0,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            repo_path = Path(tmpdir) / repo["name"]
            cfg.output_dir = Path(tmpdir) / f"output_{repo['name']}"

            if not clone_repo(repo["url"], repo.get("commit"), repo_path):
                result.error = "Clone failed"
                results.append(result)
                continue

            start = time.time()
            try:
                agent = MigrationAgent(cfg)
                session = agent.run(repo_path, migration_target)

                total_iters = sum(f.iteration for f in session.files.values())
                n = max(session.total_files, 1)

                result.total_files = session.total_files
                result.passed_files = session.passed_files
                result.failed_files = session.failed_files
                result.success_rate = session.success_rate
                result.avg_iterations = total_iters / n
                result.duration_seconds = round(time.time() - start, 1)

                print(f"\nResult: {session.passed_files}/{session.total_files} files passed "
                      f"({session.success_rate:.0%}) in {result.duration_seconds}s")

            except Exception as exc:
                result.error = str(exc)[:200]
                result.duration_seconds = round(time.time() - start, 1)
                print(f"  [error] {exc}")

        results.append(result)

    return results


def print_table(results: list[RepoResult]) -> None:
    print("\n")
    print("=" * 80)
    print(f"{'Repo':<25} {'Target':<20} {'Files':>6} {'Passed':>7} {'Rate':>6} {'Avg Iter':>9}")
    print("-" * 80)
    for r in results:
        status = r.error or f"{r.success_rate:.0%}"
        print(
            f"{r.name:<25} {r.target:<20} {r.total_files:>6} "
            f"{r.passed_files:>7} {status:>6} {r.avg_iterations:>9.1f}"
        )
    print("=" * 80)

    if results:
        overall = sum(r.success_rate for r in results if not r.error) / max(
            sum(1 for r in results if not r.error), 1
        )
        print(f"\nOverall success rate: {overall:.1%}")


def write_json(results: list[RepoResult], output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    out_file = output_dir / f"benchmark_{ts}.json"
    out_file.write_text(
        json.dumps([asdict(r) for r in results], indent=2)
    )
    return out_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark the migration agent")
    parser.add_argument(
        "--target",
        default="flask-to-fastapi",
        choices=["flask-to-fastapi", "python2-to-python3", "requests-to-httpx"],
    )
    parser.add_argument("--max-iter", type=int, default=3)
    parser.add_argument("--model", default="claude-opus-4-5")
    parser.add_argument("--output-dir", type=Path, default=Path("results"))
    parser.add_argument("--list-repos", action="store_true")
    args = parser.parse_args()

    if args.list_repos:
        print("Flask repos:")
        for r in FLASK_REPOS:
            print(f"  {r['name']:30} {r['url']}")
        print("\nPython 2 repos:")
        for r in PY2_REPOS:
            print(f"  {r['name']:30} {r['url']}")
        return

    repos = FLASK_REPOS if "flask" in args.target else PY2_REPOS

    if not repos:
        print(f"No repos configured for target '{args.target}'.")
        print("Add entries to FLASK_REPOS or PY2_REPOS in this script.")
        sys.exit(0)

    print(f"Running benchmark: {len(repos)} repos, target={args.target}, max_iter={args.max_iter}")
    results = run_benchmark(repos, args.target, args.max_iter, args.model)
    print_table(results)
    out = write_json(results, args.output_dir)
    print(f"\nResults written to: {out}")


if __name__ == "__main__":
    main()
