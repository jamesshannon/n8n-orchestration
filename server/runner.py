"""Script execution and log capture.

Runs package scripts as subprocesses, capturing stdout (JSON) and
stderr (logs) separately. Returns structured results for the FastAPI
server to wrap with metadata.
"""

import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shared.paths import ENGINE_ROOT, PACKAGES_DIR
from shared.state import read_state

logger = logging.getLogger(__name__)

PYTHON = sys.executable


@dataclass
class ScriptResult:
    """Result of running a package script."""

    script_response: dict[str, Any]
    logs: list[str]
    duration_ms: int
    exit_code: int
    raw_stdout: str = ""
    raw_stderr: str = ""


@dataclass
class RunConfig:
    """Configuration for a script run."""

    package_name: str
    action: str | None = None
    config: dict[str, Any] = field(default_factory=dict)
    execution_id: str | None = None


def _build_stdin_payload(run_config: RunConfig) -> str:
    """Build the JSON payload to send to the script via stdin.

    Includes current state and the execution context so scripts can
    stage pending state via shared.state.stage(input_data, ...).
    """
    payload: dict[str, Any] = {
        "package_name": run_config.package_name,
        "state": read_state(run_config.package_name),
    }
    if run_config.execution_id:
        payload["execution_id"] = run_config.execution_id
    if run_config.action:
        payload["action"] = run_config.action
    if run_config.config:
        payload["config"] = run_config.config
    return json.dumps(payload)


def _find_script(package_name: str) -> Path:
    """Find the main script for a package."""
    scripts_dir = PACKAGES_DIR / package_name / "scripts"
    main_script = scripts_dir / "main.py"
    if not main_script.exists():
        raise FileNotFoundError(
            f"No main.py found for package '{package_name}' at {main_script}"
        )
    return main_script


def run_script(run_config: RunConfig, timeout_seconds: int = 300) -> ScriptResult:
    """Run a package script and capture its output.

    The script receives JSON via stdin and outputs JSON to stdout.
    Logs go to stderr and are captured separately.

    Args:
        run_config: Package name, action, and config.
        timeout_seconds: Max time to wait for script completion.

    Returns:
        ScriptResult with parsed JSON response, logs, and timing.
    """
    script_path = _find_script(run_config.package_name)
    stdin_payload = _build_stdin_payload(run_config)

    logger.info(
        "Running %s (action=%s, exec=%s)",
        run_config.package_name, run_config.action, run_config.execution_id,
    )
    logger.debug("Script path: %s", script_path)
    logger.debug("Stdin payload size: %d bytes", len(stdin_payload))

    start_time = time.monotonic()

    # Ensure scripts can import shared/ and other project modules.
    env = {**os.environ, "PYTHONPATH": str(ENGINE_ROOT)}

    try:
        result = subprocess.run(
            [PYTHON, str(script_path)],
            input=stdin_payload,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            cwd=str(ENGINE_ROOT),
            env=env,
        )
    except subprocess.TimeoutExpired as e:
        duration_ms = int((time.monotonic() - start_time) * 1000)
        return ScriptResult(
            script_response={
                "status": "fatal_error",
                "error": {
                    "type": "timeout",
                    "message": f"Script timed out after {timeout_seconds}s",
                },
            },
            logs=(e.stderr or "").splitlines() if e.stderr else [],
            duration_ms=duration_ms,
            exit_code=-1,
            raw_stdout=e.stdout or "",
            raw_stderr=e.stderr or "",
        )

    duration_ms = int((time.monotonic() - start_time) * 1000)
    logs = result.stderr.splitlines() if result.stderr else []

    logger.info(
        "Script %s finished: exit_code=%d duration=%dms stdout=%d bytes stderr=%d bytes (exec=%s)",
        run_config.package_name,
        result.returncode,
        duration_ms,
        len(result.stdout),
        len(result.stderr),
        run_config.execution_id,
    )
    logger.debug("Raw stdout:\n%s", result.stdout)
    logger.debug("Raw stderr:\n%s", result.stderr)

    # Parse stdout as JSON
    try:
        script_response = json.loads(result.stdout) if result.stdout.strip() else {}
    except json.JSONDecodeError:
        logger.error(
            "Script %s returned invalid JSON on stdout: %s",
            run_config.package_name,
            result.stdout[:200],
        )
        script_response = {
            "status": "fatal_error",
            "error": {
                "type": "invalid_output",
                "message": "Script returned invalid JSON on stdout",
                "context": {
                    "stdout_preview": result.stdout[:500],
                    "stderr_preview": result.stderr[:500],
                },
            },
        }

    # If script exited non-zero but returned valid JSON, trust the JSON.
    # If it exited non-zero with no/invalid JSON, wrap stderr as fatal error.
    if result.returncode != 0 and "status" not in script_response:
        script_response = {
            "status": "fatal_error",
            "error": {
                "type": "script_crash",
                "message": f"Script exited with code {result.returncode}",
                "context": {
                    "stderr_preview": result.stderr[:500],
                },
            },
        }

    return ScriptResult(
        script_response=script_response,
        logs=logs,
        duration_ms=duration_ms,
        exit_code=result.returncode,
        raw_stdout=result.stdout,
        raw_stderr=result.stderr,
    )
