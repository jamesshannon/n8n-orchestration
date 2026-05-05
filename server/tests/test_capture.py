"""Tests for server.capture log capture infrastructure."""

import logging

from server.capture import CaptureHandler, capture_logs


class TestCaptureHandler:
    """Test CaptureHandler directly."""

    def test_captures_info(self):
        handler = CaptureHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:%(message)s"))
        record = logging.LogRecord(
            name="test", level=logging.INFO, pathname="", lineno=0,
            msg="hello", args=(), exc_info=None,
        )
        handler.emit(record)
        assert handler.records == ["INFO:hello"]

    def test_captures_warning(self):
        handler = CaptureHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        record = logging.LogRecord(
            name="test", level=logging.WARNING, pathname="", lineno=0,
            msg="warn msg", args=(), exc_info=None,
        )
        handler.emit(record)
        assert handler.records == ["warn msg"]

    def test_ignores_debug(self):
        """DEBUG records are filtered when dispatched via a logger."""
        handler = CaptureHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        lgr = logging.getLogger("test.capture.handler_debug")
        lgr.setLevel(logging.DEBUG)
        lgr.addHandler(handler)
        try:
            lgr.debug("debug msg")
            lgr.info("info msg")
        finally:
            lgr.removeHandler(handler)
        assert handler.records == ["info msg"]


class TestCaptureLogs:
    """Test capture_logs context manager."""

    def test_captures_from_named_logger(self):
        with capture_logs("test.capture.a") as handler:
            lgr = logging.getLogger("test.capture.a")
            lgr.info("captured message")
        assert any("captured message" in r for r in handler.records)

    def test_does_not_capture_debug(self):
        with capture_logs("test.capture.b") as handler:
            lgr = logging.getLogger("test.capture.b")
            lgr.setLevel(logging.DEBUG)
            lgr.debug("debug only")
            lgr.info("info msg")
        assert not any("debug only" in r for r in handler.records)
        assert any("info msg" in r for r in handler.records)

    def test_handler_removed_after_context(self):
        lgr = logging.getLogger("test.capture.c")
        initial_count = len(lgr.handlers)
        with capture_logs("test.capture.c"):
            assert len(lgr.handlers) == initial_count + 1
        assert len(lgr.handlers) == initial_count

    def test_handler_removed_on_exception(self):
        lgr = logging.getLogger("test.capture.d")
        initial_count = len(lgr.handlers)
        try:
            with capture_logs("test.capture.d"):
                raise ValueError("boom")
        except ValueError:
            pass
        assert len(lgr.handlers) == initial_count

    def test_multiple_loggers(self):
        with capture_logs("test.capture.e", "test.capture.f") as handler:
            logging.getLogger("test.capture.e").info("from e")
            logging.getLogger("test.capture.f").info("from f")
        texts = " ".join(handler.records)
        assert "from e" in texts
        assert "from f" in texts

    def test_independent_captures(self):
        """Two separate captures don't interfere."""
        with capture_logs("test.capture.g") as h1:
            logging.getLogger("test.capture.g").info("first")
        with capture_logs("test.capture.g") as h2:
            logging.getLogger("test.capture.g").info("second")
        assert any("first" in r for r in h1.records)
        assert not any("second" in r for r in h1.records)
        assert any("second" in r for r in h2.records)
