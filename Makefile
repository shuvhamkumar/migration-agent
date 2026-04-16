.PHONY: install install-dev test test-fast lint format sandbox-build sandbox-clean demo-flask demo-py2 clean

# ── Setup ─────────────────────────────────────────────────────────────────────
install:
	pip install -e .

install-dev:
	pip install -e ".[dev]"

# ── Tests ─────────────────────────────────────────────────────────────────────
test:
	pytest tests/ -v --tb=short

# Fast tests — skip sandbox integration (no Docker needed)
test-fast:
	pytest tests/ -v --tb=short \
		--ignore=tests/test_integration.py \
		-k "not fastapi and not roundtrip"

# Run with coverage
test-cov:
	pytest tests/ --cov=migration_agent --cov-report=html --cov-report=term-missing

# ── Code quality ──────────────────────────────────────────────────────────────
lint:
	python -m ruff check migration_agent/ tests/

format:
	python -m ruff format migration_agent/ tests/

# ── Docker sandbox ────────────────────────────────────────────────────────────
sandbox-build:
	docker build -t migration-agent-sandbox:latest sandbox/

sandbox-clean:
	docker rmi migration-agent-sandbox:latest || true

# ── Demo runs ─────────────────────────────────────────────────────────────────
demo-flask:
	migration-agent run tests/fixtures/flask_sample \
		--target flask-to-fastapi \
		--output ./output_flask

demo-py2:
	migration-agent run tests/fixtures/python2_sample \
		--target python2-to-python3 \
		--output ./output_py2

demo-dry-run:
	migration-agent run tests/fixtures/flask_sample \
		--target flask-to-fastapi \
		--dry-run

# ── Cleanup ───────────────────────────────────────────────────────────────────
clean:
	rm -rf output_flask output_py2 migration_output
	rm -rf .pytest_cache __pycache__ migration_agent/__pycache__
	find . -name "*.pyc" -delete
	find . -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
