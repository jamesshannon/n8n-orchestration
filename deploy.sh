#!/bin/bash
# Deploy code and workflow changes to production.
#
# Pushes the current branch to the NAS bare repo, pulls it into the
# running n8n-scripts container, and syncs workflows to prod n8n.
#
# Requires these variables in .env:
#   NAS_HOST        — SSH alias for the Synology NAS
#   NAS_CONTAINER   — n8n-scripts container name (default: n8n-scripts)

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Load config from .env
if [ -f "$SCRIPT_DIR/.env" ]; then
    # Source only the deploy-related vars (avoid polluting shell)
    NAS_HOST=$(grep -m1 '^NAS_HOST=' "$SCRIPT_DIR/.env" | cut -d= -f2-)
    NAS_CONTAINER=$(grep -m1 '^NAS_CONTAINER=' "$SCRIPT_DIR/.env" | cut -d= -f2-)
fi

NAS_HOST="${NAS_HOST:?NAS_HOST not set in .env}"
NAS_CONTAINER="${NAS_CONTAINER:-n8n-scripts}"

echo "==> Pushing to NAS bare repo..."
git push nas main

echo "==> Pulling latest in production container..."
ssh "$NAS_HOST" "docker exec $NAS_CONTAINER bash -c 'cd /app && git fetch /repo main && git reset --hard FETCH_HEAD'"

echo "==> Syncing workflows to production n8n..."
ssh "$NAS_HOST" "docker exec $NAS_CONTAINER python tooling/n8n_sync.py sync"

echo "==> Deploy complete."
