#!/bin/bash
# Production entrypoint for n8n-scripts.
#
# The engine (framework code) is baked into the image at /app.
# The local repo (packages, config) is either:
#   - Volume-mounted at /app/local (dev and simple deploys)
#   - Cloned from a bare repo mounted at /local-repo (production on NAS)
#
# After setup, installs package dependencies, syncs workflows to n8n,
# and starts the FastAPI server.

set -e

LOCAL_DIR="${N8N_SCRIPTS_LOCAL:-/app/local}"
LOCAL_REPO="/local-repo"

# Mark directories as safe before any git operations
git config --global --add safe.directory "$LOCAL_REPO"
git config --global --add safe.directory "$LOCAL_DIR"
git config --global --add safe.directory /app

# --- Local repo setup ---
if [ -f "$LOCAL_REPO/HEAD" ]; then
    # Bare repo mounted — clone or pull local content
    if [ -d "$LOCAL_DIR/.git" ]; then
        echo "Pulling latest local repo from bare repo..."
        cd "$LOCAL_DIR"
        git fetch "$LOCAL_REPO" main
        git reset --hard FETCH_HEAD
    else
        echo "First run — cloning local repo from bare repo..."
        git clone "$LOCAL_REPO" "$LOCAL_DIR"
    fi
    cd /app
elif [ -d "$LOCAL_DIR" ]; then
    echo "Using volume-mounted local repo at $LOCAL_DIR"
else
    echo "WARNING: No local repo found at $LOCAL_DIR"
    echo "  Mount your local repo or set N8N_SCRIPTS_LOCAL"
fi

# Ensure healer user can write to local repo (for git operations during healing)
if [ -d "$LOCAL_DIR" ]; then
    chown -R healer:healer "$LOCAL_DIR"
fi

# --- Install dependencies ---
pip install --no-cache-dir -q -r requirements.txt 2>/dev/null || true
if [ -d "$LOCAL_DIR/packages" ]; then
    find "$LOCAL_DIR/packages" -name "requirements.txt" -exec pip install --no-cache-dir -q -r {} \; 2>/dev/null || true
fi

# --- Sync workflows ---
if [ -n "$N8N_API_KEY" ]; then
    echo "Waiting for n8n to be ready..."
    for i in $(seq 1 30); do
        if curl -sf -o /dev/null -H "X-N8N-API-KEY: $N8N_API_KEY" "http://n8n:5678/api/v1/workflows?limit=1" 2>/dev/null; then
            echo "n8n is ready."
            break
        fi
        [ "$i" -eq 30 ] && echo "Warning: n8n not reachable after 30s, attempting sync anyway"
        sleep 1
    done
    echo "Syncing workflows to n8n..."
    python tooling/n8n_sync.py sync || echo "Warning: workflow sync failed"
else
    echo "Skipping workflow sync: N8N_API_KEY not set"
fi

exec uvicorn server.app:app --host 0.0.0.0 --port 8000
