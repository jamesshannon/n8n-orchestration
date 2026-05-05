FROM python:3.12-slim

# System dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Node.js (required for Claude Code CLI)
RUN curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y nodejs \
    && rm -rf /var/lib/apt/lists/*

# Claude Code CLI (for the healer)
RUN npm install -g @anthropic-ai/claude-code

# Non-root user for Claude Code CLI (refuses certain flags as root)
RUN useradd -m -s /bin/bash healer \
    && su healer -c 'git config --global user.name "Healer" \
    && git config --global user.email "healer@n8n-scripts"'

WORKDIR /app

# Framework Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install playwright (CDP client only — no browser binary needed)
RUN python -m playwright install-deps chromium || true

# Copy framework code (engine only — packages/config come from local repo)
COPY shared/ shared/
COPY server/ server/
COPY healer/ healer/
COPY templates/ templates/
COPY tooling/ tooling/

# Local repo (packages, config) is mounted at /app/local at runtime.
# Default env var points there; override for non-standard layouts.
ENV N8N_SCRIPTS_LOCAL=/app/local

# Grant healer user write access (for git operations during healing).
# In dev, the bind mount on macOS handles permissions permissively.
RUN chown -R healer:healer /app

# Production entrypoint (clone/pull from bare repo, sync workflows, start server).
# Dev compose uses CMD directly (bind mount, no bare repo).
COPY docker/n8n-scripts/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8000

CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8000"]
