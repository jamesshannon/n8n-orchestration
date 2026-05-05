"""Shared n8n API client for tooling scripts.

Provides connection configuration (local vs prod) and authenticated API
requests. Both ``inspect_execution.py`` and ``n8n_sync.py`` import from
here so the --prod flag, env var loading, and request logic live in one
place.

Usage::

    from n8n_client import configure, api_request, require_api_key

    configure(prod=True)       # read N8N_PROD_URL + N8N_PROD_API_KEY
    require_api_key()          # exit if no key
    data = api_request("GET", "/workflows")
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.paths import ENGINE_ROOT

# Active connection state — set by configure().
n8n_url: str = ""
api_key: str = ""
target: str = "local"  # "local" or "prod", for display labels
is_dev: bool = False


def _load_env_var(name: str) -> str:
    """Load a variable from the environment, falling back to .env."""
    val = os.environ.get(name, "")
    if not val:
        env_file = ENGINE_ROOT / ".env"
        if env_file.exists():
            for line in env_file.read_text().splitlines():
                line = line.strip()
                if line.startswith(f"{name}="):
                    val = line.split("=", 1)[1].strip()
                    break
    return val


def configure(prod: bool = False) -> None:
    """Set connection config based on target environment.

    Call this once at startup before making any API requests.

    For local (default):
        Reads ``N8N_URL`` (default ``http://localhost:5678``) and
        ``N8N_API_KEY`` from environment or ``.env``.

    For prod (``--prod``):
        Reads ``N8N_PROD_URL`` and ``N8N_PROD_API_KEY`` from ``.env``.
        Exits if ``N8N_PROD_URL`` is not set.
    """
    global n8n_url, api_key, target, is_dev
    if prod:
        target = "prod"
        n8n_url = _load_env_var("N8N_PROD_URL")
        api_key = _load_env_var("N8N_PROD_API_KEY")
        is_dev = False  # prod is never dev mode
        if not n8n_url:
            print("Error: N8N_PROD_URL not set. Add it to .env or environment.")
            sys.exit(1)
    else:
        target = "local"
        n8n_url = _load_env_var("N8N_URL") or "http://localhost:5678"
        api_key = _load_env_var("N8N_API_KEY")
        is_dev = _load_env_var("SCRIPTS_IS_DEV").upper() == "TRUE"


def require_api_key() -> None:
    """Exit with an error if no API key is configured."""
    if not api_key:
        label = "N8N_PROD_API_KEY" if target == "prod" else "N8N_API_KEY"
        print(f"Error: {label} not set. Add it to .env or environment.")
        sys.exit(1)


def api_request(method: str, path: str, data: dict | None = None) -> dict:
    """Make an authenticated request to the n8n API.

    Args:
        method: HTTP method (GET, POST, PUT, PATCH, DELETE).
        path: API path starting with ``/`` (e.g. ``/workflows``).
        data: Optional JSON body.

    Returns:
        Parsed JSON response.
    """
    base = n8n_url.rstrip("/")
    url = f"{base}/api/v1{path}"
    body = json.dumps(data).encode() if data else None
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("X-N8N-API-KEY", api_key)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}
