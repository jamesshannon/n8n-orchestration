"""CloakBrowser CDP connection with per-profile containers.

Each site profile runs in its own CloakBrowser container with a persistent
Chrome user data directory (--user-data-dir). Scripts connect via CDP and
use the browser's default context, which is backed by the persistent profile.

Pages are kept open between runs — scripts reuse them instead of opening
new ones each time.
"""

import json
import logging
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Browser, Page, Playwright, async_playwright

logger = logging.getLogger(__name__)

# "docker" when running inside Docker (set in docker-compose).
# When unset, connects to localhost with host-mapped ports.
REGISTRY_MODE = os.environ.get("BROWSER_REGISTRY_MODE", "local")

_registry_cache: dict | None = None


def _load_registry() -> dict:
    """Load and cache the browser profile registry."""
    global _registry_cache
    if _registry_cache is not None:
        return _registry_cache

    from shared.paths import LOCAL_CONFIG_DIR
    registry_path = LOCAL_CONFIG_DIR / "browsers.json"
    if not registry_path.exists():
        raise FileNotFoundError(f"Browser registry not found: {registry_path}")

    _registry_cache = json.loads(registry_path.read_text())
    return _registry_cache


def _get_cdp_url(profile: str) -> str:
    """Resolve the CDP URL for a profile from the registry."""
    registry = _load_registry()
    profiles = registry.get("profiles", {})

    if profile not in profiles:
        available = ", ".join(profiles.keys()) or "(none)"
        raise ValueError(
            f"Profile '{profile}' not found in browser registry. "
            f"Available: {available}"
        )

    entry = profiles[profile]

    if REGISTRY_MODE == "docker":
        return f"http://{entry['service']}:9222"
    else:
        return f"http://localhost:{entry['host_cdp_port']}"


def _apply_humanize(page: Page) -> None:
    """Apply CloakBrowser's human-like behavior patches to a page.

    Imports from the installed cloakbrowser package and patches
    page.click(), page.type(), page.fill(), mouse.move(), etc.
    with Bezier-curve movements and realistic timing.
    """
    from cloakbrowser.human.config import resolve_config
    from cloakbrowser.human import patch_page_async, _CursorState

    cfg = resolve_config("default")
    patch_page_async(page, cfg, _CursorState())
    logger.info("Applied humanize patches to page")


@dataclass
class BrowserSession:
    """Holds references to playwright objects for cleanup.

    The page attribute holds the existing page from the persistent browser,
    or None if this is a fresh container with no pages yet.
    """

    context: BrowserContext
    browser: Browser
    playwright: Playwright
    page: Page | None = None
    _humanize: bool = False

    async def new_page(self) -> Page:
        """Open a new page in the persistent context."""
        self.page = await self.context.new_page()
        if self._humanize:
            if not self.page.viewport_size:
                await self.page.set_viewport_size({"width": 1920, "height": 1080})
            _apply_humanize(self.page)
        return self.page

    async def close(self) -> None:
        """Disconnect from CDP. Leave pages open for reuse."""
        await self.browser.close()
        await self.playwright.stop()


def _cdp_host_header(cdp_url: str) -> str:
    """Return the Host header value for CDP HTTP requests to avoid DNS rebinding check."""
    parsed = urlparse(cdp_url)
    return f"localhost:{parsed.port or 9222}"


def _discover_ws_url(cdp_url: str) -> str:
    """Discover the Chrome DevTools WebSocket URL.

    Since Chrome 66, the DevTools HTTP endpoint (/json/*) rejects requests
    where the Host header is not an IP or localhost — a DNS rebinding
    mitigation (crbug.com/813540). This blocks container-to-container
    connections where Host is a Docker hostname like "cloakbrowser-example:9222".

    Workaround: send Host: localhost on the HTTP discovery request, then
    rewrite the returned WebSocket URL to use the actual hostname.
    WebSocket connections are not subject to this check.
    """
    parsed = urlparse(cdp_url)
    version_url = f"{cdp_url}/json/version"

    req = urllib.request.Request(version_url)
    req.add_header("Host", _cdp_host_header(cdp_url))

    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
    except urllib.error.URLError as e:
        raise ConnectionError(
            f"Cannot reach CloakBrowser at {cdp_url}: {e.reason}"
        ) from e

    ws_url = data["webSocketDebuggerUrl"]
    ws_parsed = urlparse(ws_url)
    ws_url = ws_url.replace(
        f"{ws_parsed.hostname}:{ws_parsed.port or 9222}",
        f"{parsed.hostname}:{parsed.port or 9222}",
    )
    if ws_parsed.port is None:
        ws_url = ws_url.replace(ws_parsed.hostname, f"{parsed.hostname}:{parsed.port or 9222}")

    logger.debug("Discovered WebSocket URL: %s", ws_url)
    return ws_url


def _close_page_targets(cdp_url: str) -> None:
    """Close all open page targets via the CDP HTTP endpoint.

    Used as a recovery step when connect_over_cdp times out due to frozen
    page targets. A frozen page accepts WebSocket connections but does not
    respond to CDP messages, causing Playwright's session-attachment step to
    hang. Closing all pages unblocks the next connect attempt, which will
    start with no open pages and complete quickly.

    The Chrome profile (cookies, session state) is stored in --user-data-dir
    and is unaffected by closing pages.
    """
    host_header = _cdp_host_header(cdp_url)
    list_req = urllib.request.Request(f"{cdp_url}/json/list")
    list_req.add_header("Host", host_header)

    try:
        with urllib.request.urlopen(list_req, timeout=5) as resp:
            targets = json.loads(resp.read())
    except Exception as e:
        logger.warning("Failed to list CDP targets for cleanup: %s", e)
        return

    for target in targets:
        if target.get("type") == "page":
            target_id = target["id"]
            target_url = target.get("url", "")
            close_req = urllib.request.Request(f"{cdp_url}/json/close/{target_id}")
            close_req.add_header("Host", host_header)
            try:
                with urllib.request.urlopen(close_req, timeout=5) as resp:
                    resp.read()
                logger.info("Closed frozen page target %s (%s)", target_id, target_url)
            except Exception as e:
                logger.warning("Failed to close page target %s: %s", target_id, e)


async def connect(profile: str, humanize: bool = False) -> BrowserSession:
    """Connect to a profile's CloakBrowser container via CDP.

    Uses the browser's default context (backed by --user-data-dir) for full
    profile persistence. Reuses an existing page if one is open.

    Args:
        profile: Site profile name (e.g., 'example_com'). Must exist in
                 config/browsers.json.
        humanize: Apply human-like mouse/keyboard/scroll behavior patches.
                  Uses CloakBrowser's humanize layer (Bezier curves, realistic
                  timing). Use for actions that interact with the page (clicks,
                  typing) rather than read-only scraping.

    Returns:
        BrowserSession with context, page (if one exists), and CDP references.
        Caller must call session.close() when done (pages are left open).
    """
    cdp_url = _get_cdp_url(profile)
    pw = await async_playwright().start()
    ws_url = _discover_ws_url(cdp_url)
    try:
        browser = await pw.chromium.connect_over_cdp(ws_url)
    except Exception as e:
        if "timeout" in str(e).lower() or "timed out" in str(e).lower():
            # Frozen page targets cause connect_over_cdp to hang: Chrome accepts
            # the WebSocket connection but never responds to CDP session-attachment
            # messages for frozen pages. Close all page targets and retry — the
            # browser profile (cookies, session) is preserved in --user-data-dir.
            logger.warning(
                "connect_over_cdp timed out, likely due to a frozen page. "
                "Closing all page targets and retrying."
            )
            _close_page_targets(cdp_url)
            browser = await pw.chromium.connect_over_cdp(ws_url)
        else:
            raise

    context = browser.contexts[0]

    # Reuse existing page or clean up orphans
    pages = context.pages
    page = None
    if pages:
        page = pages[0]
        # Close any extra pages (orphans from crashed runs, etc.)
        for extra in pages[1:]:
            logger.info("Closing orphaned page: %s", extra.url)
            await extra.close()

    if humanize and page:
        # CDP-connected pages have no viewport_size set — the humanize
        # scroll layer requires it. Set it to match the browser window.
        if not page.viewport_size:
            await page.set_viewport_size({"width": 1920, "height": 1080})
        _apply_humanize(page)

    return BrowserSession(
        context=context, browser=browser, playwright=pw, page=page,
        _humanize=humanize,
    )
