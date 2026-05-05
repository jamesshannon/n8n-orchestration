"""Script runner that handles common boilerplate.

Eliminates repeated patterns across package scripts:
- stdin JSON parsing
- logging setup (to stderr)
- ScriptError catching and structured response output
- Unexpected exception handling as fatal errors

Usage in a package script:

    from shared import response, state
    from shared.runner import run

    def main(input_data: dict) -> dict:
        # Do work, raise ScriptError on failure
        result, new_state = do_work(input_data.get("state", {}))
        state.stage(input_data, new_state)
        return response.success(data=result)

    if __name__ == "__main__":
        run(main)
"""

import json
import logging
import sys
from typing import Any, Callable

from shared import errors, response

# Suppress noisy "Event loop is closed" RuntimeError from asyncio subprocess
# transport cleanup. This fires when an event loop closes before subprocess
# transports are garbage-collected — harmless but pollutes stderr.
_orig_del = None
try:
    from asyncio.base_subprocess import BaseSubprocessTransport
    _orig_del = BaseSubprocessTransport.__del__

    def _quiet_del(self):
        try:
            _orig_del(self)
        except RuntimeError:
            pass
    BaseSubprocessTransport.__del__ = _quiet_del
except (ImportError, AttributeError):
    pass

# Exception types that indicate transient failures (retry next run, don't heal).
_TRANSIENT_PATTERNS = (
    "timeout", "timed out",
    "connection refused", "connection reset",
    "name or service not known", "name resolution",
    "temporary failure in name resolution",
    "cannot reach cloakbrowser",
    "no route to host", "network is unreachable",
)


def _is_transient(exc: Exception) -> bool:
    """Check if an exception looks transient (timeout, connection, DNS error)."""
    # Check exception type hierarchy
    if isinstance(exc, ConnectionError):
        return True
    # Check exception class name (works for playwright.TimeoutError, asyncio.TimeoutError, etc.)
    class_name = type(exc).__name__.lower()
    if "timeout" in class_name:
        return True
    # Check the message for common transient patterns
    msg = str(exc).lower()
    return any(p in msg for p in _TRANSIENT_PATTERNS)


def run(fn: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    """Run a script function with standard boilerplate.

    Args:
        fn: Function that accepts input_data dict and returns a response
            dict (from response.success/healable_error/fatal_error).
            May raise ScriptError for structured error responses.
    """
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(levelname)s:%(name)s:%(message)s",
    )

    input_data = {}
    if not sys.stdin.isatty():
        try:
            input_data = json.load(sys.stdin)
        except json.JSONDecodeError:
            input_data = {}

    try:
        result = fn(input_data)
    except errors.ScriptError as e:
        response.output(response.from_exception(e))
        return
    except Exception as e:
        logger = logging.getLogger(__name__)
        # Treat timeouts and connection errors as intermittent (transient),
        # not fatal. These retry on the next scheduled run without healing.
        if _is_transient(e):
            logger.warning("Transient error (will retry next run): %s", e)
            response.output(response.fatal_error(
                errors.FatalError("intermittent", str(e))
            ))
        else:
            logger.exception("Unexpected error")
            response.output(response.fatal_error(
                errors.FatalError("unexpected", str(e))
            ))
        return

    response.output(result)
