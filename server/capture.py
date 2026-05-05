"""Log capture for API responses.

Provides a logging handler that collects records into a list, so both
/execute and /heal endpoints can return server-side logs alongside their
primary response data.

Two-tier logging:
  - DEBUG+ → docker logs (via standard logging handlers)
  - INFO+  → also captured in a list → returned to n8n as `logs` array
"""

import logging
from collections.abc import Generator
from contextlib import contextmanager


class CaptureHandler(logging.Handler):
    """Logging handler that appends formatted records to a list.

    Captures at INFO+ by default. Records also flow to other handlers
    (e.g., the root handler that writes to docker logs) as normal.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(self.format(record))


@contextmanager
def capture_logs(*logger_names: str) -> Generator[CaptureHandler, None, None]:
    """Capture INFO+ log records from the named loggers.

    Usage:
        with capture_logs("server.runner", "healer.heal") as handler:
            do_work()
        captured = handler.records  # ["INFO:server.runner:Running ...", ...]

    Records still flow to existing handlers (docker logs). The capture
    handler is removed when the context exits, even on exceptions.
    """
    handler = CaptureHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))

    loggers = [logging.getLogger(name) for name in logger_names]
    for lgr in loggers:
        lgr.addHandler(handler)
    try:
        yield handler
    finally:
        for lgr in loggers:
            lgr.removeHandler(handler)
