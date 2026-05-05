"""FastAPI application for n8n-scripts.

Provides the HTTP interface between n8n and package scripts.
"""

import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from server.capture import capture_logs
from server.runner import RunConfig, run_script
from shared.paths import PACKAGES_DIR
from shared.state import promote_pending, read_state, stage_pending

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logger.info("n8n-scripts server starting")
    yield
    logger.info("n8n-scripts server shutting down")


app = FastAPI(
    title="n8n-scripts",
    description="Package execution server for n8n workflows",
    lifespan=lifespan,
)


# --- Request/Response Models ---


class ExecuteRequest(BaseModel):
    action: str | None = None
    config: dict[str, Any] = {}
    execution_id: str | None = None


class ExecuteResponse(BaseModel):
    script_response: dict[str, Any]
    logs: list[str]
    metadata: dict[str, Any]


class HealRequest(BaseModel):
    error: dict[str, Any]


class HealResponse(BaseModel):
    heal_response: dict[str, Any]
    logs: list[str]
    metadata: dict[str, Any]


class StatusResponse(BaseModel):
    package: str
    has_scripts: bool
    has_state: bool
    current_state: dict[str, Any] | None = None


class StageStateRequest(BaseModel):
    execution_id: str
    state: dict[str, Any]


class StateResponse(BaseModel):
    package: str
    has_state: bool
    state: dict[str, Any]


# --- Helpers ---


def _validate_package(name: str) -> Path:
    """Validate that a package exists and return its path."""
    package_dir = PACKAGES_DIR / name
    if not package_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"Package '{name}' not found")
    return package_dir


# --- Endpoints ---


@app.post("/packages/{name}/execute", response_model=ExecuteResponse)
async def execute_package(name: str, request: ExecuteRequest | None = None):
    """Execute a package script.

    Runs the package's main.py with the given action and config.
    Captures stdout (JSON) and stderr (logs) separately.
    """
    package_dir = _validate_package(name)

    scripts_dir = package_dir / "scripts"
    if not scripts_dir.exists() or not (scripts_dir / "main.py").exists():
        raise HTTPException(
            status_code=400,
            detail=f"Package '{name}' has no scripts/main.py",
        )

    req = request or ExecuteRequest()
    run_config = RunConfig(
        package_name=name,
        action=req.action,
        config=req.config,
        execution_id=req.execution_id,
    )

    with capture_logs("server.runner") as handler:
        result = run_script(run_config)

    # Merge server-side logs (captured) with script stderr logs
    all_logs = result.logs + handler.records

    return ExecuteResponse(
        script_response=result.script_response,
        logs=all_logs,
        metadata={
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_ms": result.duration_ms,
            "package": name,
            "action": req.action,
            "exit_code": result.exit_code,
        },
    )


@app.get("/packages/{name}/state", response_model=StateResponse)
async def get_package_state(name: str):
    """Return the package's current committed state.

    Intended for workflow-only packages whose n8n workflow needs to read
    state directly (without a Python script). Script-based packages
    receive state via stdin through the runner and shouldn't need this.
    Returns an empty `state` object on first run (no state file yet).
    """
    _validate_package(name)
    state_path = PACKAGES_DIR / name / "state" / "state.json"
    has_state = state_path.exists()
    current = read_state(name) if has_state else {}
    return StateResponse(package=name, has_state=has_state, state=current)


@app.post("/packages/{name}/state/stage")
async def stage_package_state(name: str, request: StageStateRequest):
    """Stage new state for a package under an execution_id token.

    Intended for workflow-only packages whose n8n workflow stages state
    directly (without a Python script). Script-based packages stage via
    `state.stage(input_data, new_state)` inside the script — this
    endpoint is the HTTP equivalent of that helper.

    Writes `packages/{name}/state/pending.json` with the given
    `execution_id` token. The state is promoted to `state.json` by a
    subsequent call to `POST /packages/{name}/state/commit/{execution_id}`
    at the end of the workflow. Overwrite-on-stage semantics match the
    script path — the most recent staged payload wins.
    """
    _validate_package(name)
    stage_pending(name, request.execution_id, request.state)
    return {
        "status": "ok",
        "package": name,
        "execution_id": request.execution_id,
    }


@app.post("/packages/{name}/state/commit/{execution_id}")
async def commit_state_token(name: str, execution_id: str):
    """Promote staged pending state to committed state.

    Reads packages/{name}/state/pending.json, verifies its execution_id
    token matches the one in the URL, and atomically moves it to
    state.json. Token mismatch (a concurrent run overwrote pending) is
    a silent no-op so the later run owns the eventual commit.

    Called from n8n at the end of a successful workflow with the
    parent's $execution.id in the URL path. No request body.
    """
    _validate_package(name)
    result = promote_pending(name, execution_id)
    return {"status": "ok", "package": name, **result}


@app.post("/packages/{name}/heal", response_model=HealResponse)
async def heal_package(name: str, request: HealRequest):
    """Trigger the healer for a package.

    Invokes Claude Code to diagnose and fix the broken script.
    Runs in a thread pool to avoid blocking the event loop.
    """
    import asyncio
    from healer.heal import heal

    _validate_package(name)

    logger.info("Healing requested for package=%s error_type=%s", name, request.error.get("type"))

    start_time = time.monotonic()
    with capture_logs("healer.heal") as handler:
        result = await asyncio.to_thread(heal, name, request.error)
    duration_ms = int((time.monotonic() - start_time) * 1000)

    logger.info("Healing complete for package=%s status=%s", name, result.get("status"))

    return HealResponse(
        heal_response=result,
        logs=handler.records,
        metadata={
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_ms": duration_ms,
            "package": name,
            "error_type": request.error.get("type"),
        },
    )


@app.get("/packages/{name}/status", response_model=StatusResponse)
async def package_status(name: str):
    """Return package health information."""
    package_dir = _validate_package(name)

    has_scripts = (package_dir / "scripts" / "main.py").exists()
    state_path = package_dir / "state" / "state.json"
    has_state = state_path.exists()

    current_state = None
    if has_state:
        current_state = read_state(name)

    return StatusResponse(
        package=name,
        has_scripts=has_scripts,
        has_state=has_state,
        current_state=current_state,
    )


@app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "ok"}
