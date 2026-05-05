"""Success/error response builders for package scripts.

Scripts output these JSON structures to stdout. The FastAPI server wraps
them with logs and metadata before returning to n8n.
"""

import json
import sys
from typing import Any

from shared.errors import FatalError, HealableError, ScriptError


def success(data: Any) -> dict[str, Any]:
    """Build a success response.

    State persistence is handled separately via shared.state.stage(),
    not by returning state in the response.
    """
    return {"status": "success", "data": data}


def healable_error(error: HealableError) -> dict[str, Any]:
    """Build a healable error response."""
    return {
        "status": "healable_error",
        "error": error.to_dict(),
    }


def fatal_error(error: FatalError) -> dict[str, Any]:
    """Build a fatal error response."""
    return {
        "status": "fatal_error",
        "error": error.to_dict(),
    }


def from_exception(error: ScriptError) -> dict[str, Any]:
    """Build a response from any ScriptError."""
    if isinstance(error, HealableError):
        return healable_error(error)
    elif isinstance(error, FatalError):
        return fatal_error(error)
    else:
        return fatal_error(
            FatalError("unknown", str(error))
        )


def output(response: dict[str, Any]) -> None:
    """Write a response as JSON to stdout and exit.

    Scripts call this as the last thing they do:
        response.output(response.success(data))
    """
    json.dump(response, sys.stdout)
    sys.stdout.write("\n")
    sys.stdout.flush()
