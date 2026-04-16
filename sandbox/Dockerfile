FROM python:3.11-slim

LABEL maintainer="migration-agent"
LABEL description="Isolated sandbox for executing migrated Python code and tests"

WORKDIR /workspace

# Install only what's needed for running tests
RUN pip install --no-cache-dir \
    pytest==8.2.0 \
    pytest-json-report==1.5.0 \
    pytest-asyncio==0.23.7 \
    pytest-cov==5.0.0 \
    hypothesis==6.100.0 \
    fastapi==0.111.0 \
    httpx==0.27.0 \
    pydantic==2.7.0 \
    starlette==0.37.2 \
    anyio==4.4.0 \
    && rm -rf /root/.cache/pip

# Create a non-root user for security
RUN useradd --create-home --shell /bin/bash sandbox
RUN chown -R sandbox:sandbox /workspace
USER sandbox

# Disable pip in the sandbox (no installing new packages at test time)
ENV PIP_NO_INSTALL=1

# Default: run pytest on everything in /workspace
CMD ["python", "-m", "pytest", \
     "--tb=short", \
     "--json-report", \
     "--json-report-file=/workspace/report.json", \
     "-q", \
     "/workspace/"]
