"""State read/write utilities for package scripts.

State files live in packages/<name>/state/state.json. Scripts read state
at the start of execution and stage updates to state/pending.json via
state.stage(). The FastAPI server promotes pending.json to state.json
only after n8n confirms the workflow succeeded — see promote_pending().
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shared.paths import PACKAGES_DIR


def get_state_path(package_name: str) -> Path:
    """Get the committed state file path for a package."""
    return PACKAGES_DIR / package_name / "state" / "state.json"


def get_pending_path(package_name: str) -> Path:
    """Get the pending (staged-but-uncommitted) state file path."""
    return PACKAGES_DIR / package_name / "state" / "pending.json"


def read_state(package_name: str) -> dict[str, Any]:
    """Read current committed state for a package.

    Returns empty dict if no state file exists (first run).
    """
    state_path = get_state_path(package_name)
    if not state_path.exists():
        return {}
    return json.loads(state_path.read_text())


def write_state(package_name: str, state: dict[str, Any]) -> None:
    """Write committed state for a package.

    Called by promote_pending() after the workflow confirms success.
    Scripts should not call this directly — use state.stage() instead.
    """
    state_path = get_state_path(package_name)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2) + "\n")


def stage_pending(
    package_name: str, execution_id: str, state: dict[str, Any]
) -> None:
    """Atomically write pending.json with the given execution_id token.

    Overwrites any prior pending.json (overwrite-on-stage). The token is
    later checked by promote_pending() to prevent out-of-order commits
    under concurrent runs.
    """
    pending_path = get_pending_path(package_name)
    pending_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "execution_id": execution_id,
        "staged_at": datetime.now(timezone.utc).isoformat(),
        "state": state,
    }
    tmp_path = pending_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2) + "\n")
    tmp_path.replace(pending_path)  # atomic on POSIX


def stage(input_data: dict[str, Any], state: dict[str, Any]) -> None:
    """Stage state for commit by the workflow.

    Convenience wrapper that reads package_name and execution_id from
    input_data (injected by server/runner.py). No-op if either is
    missing — preserves direct CLI invocation for development.

    Usage in a script's main():

        new_data, new_state = do_work()
        state.stage(input_data, new_state)
        return response.success(data=new_data)
    """
    pkg = input_data.get("package_name")
    exec_id = input_data.get("execution_id")
    if not pkg or not exec_id:
        return
    stage_pending(pkg, exec_id, state)


def promote_pending(package_name: str, execution_id: str) -> dict[str, Any]:
    """Promote pending.json to state.json if the execution_id token matches.

    Token mismatch indicates a concurrent run overwrote pending after
    this run staged it — refuse the commit so the later run owns the
    promotion. Missing or malformed pending is also a no-op.

    Returns a result dict with `committed: bool` and a `reason` string
    describing the outcome (`committed`, `no_pending`, `token_mismatch`,
    `invalid_pending`).
    """
    pending_path = get_pending_path(package_name)
    if not pending_path.exists():
        return {"committed": False, "reason": "no_pending"}
    try:
        payload = json.loads(pending_path.read_text())
    except json.JSONDecodeError:
        return {"committed": False, "reason": "invalid_pending"}
    if payload.get("execution_id") != execution_id:
        return {"committed": False, "reason": "token_mismatch"}
    write_state(package_name, payload.get("state") or {})
    pending_path.unlink()
    return {"committed": True, "reason": "committed"}
