"""Healable error types and builders for package scripts."""

import json
import logging
import os
import socket
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


# Standard healable error types
SELECTOR_NOT_FOUND = "selector_not_found"
UNEXPECTED_EMPTY = "unexpected_empty"
UNEXPECTED_STRUCTURE = "unexpected_structure"
NAVIGATION_FAILED = "navigation_failed"
RATE_LIMITED = "rate_limited"

# Standard fatal error types
AUTH_REQUIRED = "auth_required"
INTERMITTENT = "intermittent"


@dataclass
class ErrorContext:
    """Diagnostic context for healable errors.

    Include enough information for the healer to diagnose without re-running.
    """

    url: str = ""
    selector: str = ""
    page_title: str = ""
    page_snippet: str = ""
    expected: str = ""
    actual: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.url:
            d["url"] = self.url
        if self.selector:
            d["selector"] = self.selector
        if self.page_title:
            d["page_title"] = self.page_title
        if self.page_snippet:
            d["page_snippet"] = self.page_snippet
        if self.expected:
            d["expected"] = self.expected
        if self.actual:
            d["actual"] = self.actual
        if self.extra:
            d.update(self.extra)
        return d


class ScriptError(Exception):
    """Base exception for script errors that produce structured JSON responses."""

    def __init__(self, error_type: str, message: str, context: ErrorContext | None = None):
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.context = context or ErrorContext()

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "type": self.error_type,
            "message": self.message,
        }
        ctx = self.context.to_dict()
        if ctx:
            d["context"] = ctx
        return d


class HealableError(ScriptError):
    """An error that the healer can potentially fix automatically."""

    pass


class FatalError(ScriptError):
    """An error requiring human intervention."""

    pass


def selector_not_found(
    selector: str, url: str = "", page_title: str = "", page_snippet: str = ""
) -> HealableError:
    """CSS/XPath selector not found on page."""
    return HealableError(
        error_type=SELECTOR_NOT_FOUND,
        message=f"CSS selector '{selector}' not found on page",
        context=ErrorContext(
            url=url,
            selector=selector,
            page_title=page_title,
            page_snippet=page_snippet[:500] if page_snippet else "",
        ),
    )


def unexpected_empty(
    description: str, url: str = "", page_title: str = "", page_snippet: str = ""
) -> HealableError:
    """Query returned 0 results when >0 expected."""
    return HealableError(
        error_type=UNEXPECTED_EMPTY,
        message=f"Expected results but got none: {description}",
        context=ErrorContext(
            url=url,
            page_title=page_title,
            page_snippet=page_snippet[:500] if page_snippet else "",
        ),
    )


def unexpected_structure(
    expected: str, actual: str, url: str = ""
) -> HealableError:
    """Data parsed but doesn't match expected schema."""
    return HealableError(
        error_type=UNEXPECTED_STRUCTURE,
        message=f"Data structure mismatch: expected {expected}, got {actual}",
        context=ErrorContext(url=url, expected=expected, actual=actual),
    )


def navigation_failed(url: str, reason: str = "") -> HealableError:
    """Page didn't load or redirected unexpectedly."""
    return HealableError(
        error_type=NAVIGATION_FAILED,
        message=f"Navigation failed for {url}: {reason}",
        context=ErrorContext(url=url),
    )


def rate_limited(url: str = "", page_snippet: str = "") -> HealableError:
    """CAPTCHA, 429, or block page detected."""
    return HealableError(
        error_type=RATE_LIMITED,
        message="Rate limited or blocked",
        context=ErrorContext(
            url=url,
            page_snippet=page_snippet[:500] if page_snippet else "",
        ),
    )


def _get_vnc_info(profile: str) -> tuple[str, int | None]:
    """Look up the VNC host and port for a browser profile.

    Returns (hostname, vnc_port) or ("", None) if lookup fails.
    """
    try:
        from shared.paths import LOCAL_CONFIG_DIR
        registry_path = LOCAL_CONFIG_DIR / "browsers.json"
        if not registry_path.exists():
            return "", None
        registry = json.loads(registry_path.read_text())
        entry = registry.get("profiles", {}).get(profile)
        if not entry:
            return "", None
        hostname = socket.gethostname()
        return hostname, entry.get("host_vnc_port")
    except Exception as e:
        logger.debug("Failed to look up VNC info for profile %s: %s", profile, e)
        return "", None


def auth_required(url: str = "", page_title: str = "", profile: str = "") -> FatalError:
    """Login page detected — human must VNC in."""
    message = "Login page detected — human must VNC into CloakBrowser and log in"
    vnc_host = ""
    vnc_port = None
    if profile:
        vnc_host, vnc_port = _get_vnc_info(profile)
        if vnc_host and vnc_port:
            message = (
                f"Login page detected — human must VNC into CloakBrowser and log in. "
                f"Connect to {vnc_host}:{vnc_port} (profile: {profile})"
            )
    return FatalError(
        error_type=AUTH_REQUIRED,
        message=message,
        context=ErrorContext(
            url=url,
            page_title=page_title,
            extra={"vnc_host": vnc_host, "vnc_port": vnc_port, "profile": profile}
            if profile else {},
        ),
    )


def intermittent(reason: str, url: str = "") -> FatalError:
    """Transient server issue (5xx, timeout, blank page)."""
    return FatalError(
        error_type=INTERMITTENT,
        message=f"Intermittent error: {reason}",
        context=ErrorContext(url=url),
    )
