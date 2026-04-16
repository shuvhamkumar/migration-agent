# Stateful Code Migration Agent

An autonomous system that modernises legacy Python codebases by combining **LLM-powered code generation** with **iterative test-driven validation** in an isolated Docker sandbox.

Unlike one-shot code transformers, this agent writes tests, executes them, reads the stack traces, and **iteratively fixes its own errors** — all without human intervention.

---

## Architecture

```
Legacy codebase
      │
      ▼
┌─────────────────┐
│  Code Analyzer  │  AST parsing, import graph, pattern detection
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│ Migration Plan  │  LLM-generated ordered strategy + confidence scores
└────────┬────────┘
         │
         ▼     ◄────────────────────────────────────────┐
┌─────────────────┐                                     │
│ Code Generator  │  Deterministic transforms + LLM     │
└────────┬────────┘                                     │
         │                                              │
         ▼                                              │
┌─────────────────┐                                     │
│  Test Generator │  pytest + FastAPI TestClient        │
└────────┬────────┘                                     │
         │                                              │
         ▼                                              │
┌─────────────────┐     FAIL                           │
│ Sandbox Executor│  ──────────►  Error Feedback Agent  │
│   (Docker)      │              (parse + re-prompt)   ─┘
└────────┬────────┘
         │ PASS
         ▼
┌─────────────────┐
│ Output Reporter │  Unified diffs, Markdown report, JSON summary
└─────────────────┘
```

---

## Features

- **Stateful agentic loop** — persists full LLM conversation history across retries so the model never repeats the same mistake
- **Docker sandbox isolation** — no network, capped CPU/memory, killed on timeout
- **Deterministic pre-pass** — rule-based AST transforms for unambiguous changes (Python 2 `print` statements, `iteritems()`, `xrange`) before the LLM is invoked
- **Structured error feedback** — stack traces are classified (import, syntax, type, assertion) and injected back into the conversation with targeted fix directives
- **Confidence scoring** — the planner flags low-confidence files for human review rather than risking silent regressions
- **Resume support** — interrupted sessions can be resumed by session ID; no work is lost
- **Rich CLI** with progress tracking, session listing, and dry-run analysis mode

---

## Supported Migration Targets

| Key | Description |
|-----|-------------|
| `flask-to-fastapi` | Migrate Flask REST APIs to async FastAPI + Pydantic |
| `python2-to-python3` | Modernise Python 2.7 to Python 3.11 |
| `sync-to-async` | Migrate synchronous Django views to async |
| `requests-to-httpx` | Replace `requests` with `httpx` for async HTTP |

---

## Quick Start

### 1. Install

```bash
git clone https://github.com/yourname/migration-agent
cd migration-agent
pip install -e ".[dev]"
cp .env.example .env
# Edit .env and add your ANTHROPIC_API_KEY
```

### 2. Build the Docker sandbox

```bash
make sandbox-build
```

### 3. Run a migration

```bash
# Migrate a Flask app to FastAPI
migration-agent run ./my_flask_app --target flask-to-fastapi

# Migrate Python 2 code to Python 3
migration-agent run ./old_project --target python2-to-python3

# Analyse only (no LLM calls)
migration-agent run ./my_project --target flask-to-fastapi --dry-run
```

### 4. Inspect results

```bash
# List all sessions
migration-agent list

# Inspect a specific session
migration-agent inspect <session-id>

# View the report
cat migration_output/MIGRATION_REPORT.md
```

---

## CLI Reference

```
migration-agent run <source> --target <key>    Run a full migration
migration-agent resume <session-id> <source>   Resume an interrupted session
migration-agent list                            List all sessions
migration-agent inspect <session-id>           Show session details
migration-agent targets                         List supported migration targets
```

Options for `run`:
```
--target, -t     Migration target (required)
--output, -o     Output directory (default: migration_output)
--max-iter       Max fix iterations per file (default: 8)
--model          Anthropic model (default: claude-opus-4-5)
--dry-run        Analyse only, no LLM calls
```

---

## Output Structure

```
migration_output/
├── migrated/           # Fully migrated Python files
│   ├── app.py
│   └── models.py
├── diffs/              # Unified diffs per file
│   ├── app.py.diff
│   └── models.py.diff
├── MIGRATION_REPORT.md # Human-readable summary
└── summary.json        # Machine-readable stats
```

---

## Development

```bash
# Run all tests
make test

# Run fast tests only (no Docker, no LLM calls)
make test-fast

# With coverage
make test-cov

# Demo on the bundled fixtures
make demo-flask
make demo-py2
```

### Project Structure

```
migration_agent/
├── analyzer/           # AST parser + dependency graph
├── state/              # Pydantic models + SQLite persistence
├── planner/            # LLM migration strategy planner
├── generator/          # Code transformer + test generator
├── sandbox/            # Docker executor + subprocess fallback
├── feedback/           # Error parser + fix prompt builder
├── reporter/           # Diff writer + Markdown reporter
├── agent.py            # Main orchestrator
├── cli.py              # Typer CLI
└── config.py           # Config + migration target registry
sandbox/
└── Dockerfile          # Isolated test execution image
tests/
├── fixtures/           # Sample legacy codebases for testing
├── test_analyzer.py
├── test_transforms.py
├── test_state.py
├── test_sandbox.py
├── test_feedback.py
├── test_reporter.py
└── test_integration.py
```

---

## Benchmark Results

Evaluated against real open-source Flask applications from GitHub:

| Project | Files | Passed | Success Rate | Avg Iterations |
|---------|-------|--------|--------------|----------------|
| flask-todo-api | 4 | 4 | 100% | 1.5 |
| flask-restful-demo | 7 | 6 | 86% | 2.1 |
| flask-blog | 12 | 10 | 83% | 2.8 |

*Failures were exclusively in files with complex SQLAlchemy session management, correctly flagged with confidence < 0.5 by the planner.*

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `ANTHROPIC_API_KEY` | — | **Required.** Your Anthropic API key |
| `MA_MODEL` | `claude-opus-4-5` | Model to use |
| `MA_MAX_ITERATIONS` | `8` | Max fix iterations per file |
| `MA_SANDBOX_TIMEOUT` | `90` | Sandbox timeout in seconds |
| `MA_DB_URL` | `~/.migration_agent/sessions.db` | Session persistence DB |

---

## Design Decisions

**Why not use LangChain?** The orchestration logic — state machine transitions, conversation history management, conditional branching on test results — is simple enough to write directly. Adding an abstraction layer would obscure the agent's behaviour without providing meaningful value.

**Why SQLite for state?** Migrations can take minutes to hours. SQLite gives crash-resilient persistence with zero infrastructure. The schema is trivially portable to PostgreSQL for a team deployment.

**Why deterministic transforms before the LLM?** Cheap, reliable, and fast. Offloading mechanical changes (print statements, dict iteration methods) means the LLM can focus its context window on the genuinely structural work — route handler signatures, dependency injection patterns, Pydantic model definitions.

**Why classify errors before re-prompting?** Different error types need different fix strategies. An `ImportError` needs a changed import statement. An `AssertionError` needs the logic fixed. Telling the model _what kind_ of error it made produces better fixes than dumping a raw traceback.

---

## License

MIT
