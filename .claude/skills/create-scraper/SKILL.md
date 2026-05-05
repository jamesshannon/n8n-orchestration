---
name: create-scraper
description: Write a web scraper script following the script contract. Connects to CloakBrowser to investigate the page. Use when creating or rewriting a package's scraper script.
---

# Create Scraper

Write a web scraper for a package. This skill follows an iterative approach: investigate the actual page first, then implement, test, and iterate until working.

## Prerequisites

The package's `SPEC.md` must exist before starting. Read it to understand:
- Target URL(s) and data to extract
- Browser profile to use
- State schema and actions
- Expected error conditions

## Iterative Development Loop

**You MUST follow this loop. Do not write a complete script from imagination.**

### Step 1: Investigate

Connect to CloakBrowser and examine the target page:

```python
from shared.browser import connect

session = await connect(profile="<profile_name>")
page = session.page or await session.new_page()
await page.goto("<target_url>")

# Examine the page structure
title = await page.title()
content = await page.content()
# Look for relevant selectors, data patterns, etc.
```

Use the browser interactively to understand:
- Page structure and relevant selectors
- How data is loaded (static HTML, JS rendering, API calls)
- What the page looks like when logged in vs logged out
- Dynamic content patterns (infinite scroll, pagination, etc.)

Save the page HTML to `fixtures/` for later testing:
```python
html = await page.content()
Path("packages/<name>/fixtures/page_v1.html").write_text(html)
```

### Step 2: Write the Script

Create `packages/<name>/scripts/main.py` following the script contract. Use `shared.runner.run()` to eliminate boilerplate:

```python
"""<Package name> scraper."""

import asyncio
import logging

from shared import browser, errors, response
from shared import state as state_mod
from shared.runner import run

log = logging.getLogger(__name__)

PROFILE = "<profile_name>"
URL = "<target_url>"


async def scrape() -> list[dict]:
    """Connect to CloakBrowser and extract data."""
    session = await browser.connect(profile=PROFILE, humanize=True)
    try:
        page = session.page or await session.new_page()
        await page.goto(URL, wait_until="networkidle", timeout=30000)

        # Check for auth issues first
        if await _is_login_page(page):
            raise errors.auth_required(url=URL, page_title=await page.title())

        # Extract data...
        data = await _extract_data(page)

        if not data:
            raise errors.unexpected_empty(
                description="<what was expected>",
                url=URL,
                page_title=await page.title(),
                page_snippet=(await page.content())[:500],
            )

        return data
    finally:
        await session.close()


def main(input_data: dict) -> dict:
    """Entry point — called by shared.runner.run().

    Returns a response dict. ScriptError exceptions propagate to the
    runner which converts them to structured error responses.
    """
    state = input_data.get("state", {})
    data = asyncio.run(scrape())

    # Compare against state, determine what's new...
    new_state = _build_new_state(state, data)

    # Stage the new state to pending.json — n8n promotes it via
    # POST /packages/{name}/state/commit/{execution_id} only after the
    # full workflow succeeds.
    state_mod.stage(input_data, new_state)
    return response.success(data=data)


if __name__ == "__main__":
    run(main)
```

Key patterns:
- **Use `shared.runner.run(main)`** — handles stdin parsing, logging setup, ScriptError catching, and response output. Scripts only define `main(input_data) -> dict`.
- Use `shared.browser.connect()` with the site profile
- Use `shared.response` to build response dicts (don't call `response.output()` — the runner does that)
- Use `shared.errors` for error types with diagnostic context — raise them, the runner catches and outputs
- Stage state via `state.stage(input_data, new_state)` — never write `state.json` directly. The `input_data` carries `package_name` and `execution_id` from the runner; `state.stage()` is a no-op if either is missing (e.g., direct CLI runs).
- Log to stderr via `logging`, never print to stdout
- Always close the browser session in a `finally` block (`session.close()` disconnects CDP but leaves pages open)
- **Tests call `main()` directly** and assert on the returned dict. Error tests assert `ScriptError` is raised.

### Error Handling

The runner provides three-tier exception handling — scripts only need to raise `ScriptError` subclasses for *known* failure modes. Everything else is handled automatically:

- **Raise `ScriptError` subclasses** (`HealableError`, `FatalError`) for known, diagnosable failures: missing selectors, auth pages, empty results. Always include diagnostic context (URL, page title, page snippet).
- **Don't catch transient errors** — the runner automatically detects `ConnectionError`, `TimeoutError`, DNS failures, and other network/infrastructure errors and reports them as `fatal_error` with type `intermittent`. These retry on the next run without healing. Don't wrap `browser.connect()` in try/except for network errors — let them propagate.
- **Don't catch-and-reraise generic exceptions** — if it's not a known failure mode, let it bubble to the runner. Adding `except Exception` blocks just hides the real traceback.
- **Wrap low-level errors at the source, not in scripts** — if a shared module makes an infrastructure call that can fail with a confusing low-level error (e.g., `urllib.error.URLError`), wrap it there with a clear `ConnectionError` or similar. Scripts should never need to interpret raw socket/urllib exceptions.

### Anti-Bot Detection

Follow these rules to avoid triggering bot detection:

- **Use `await asyncio.sleep(N)` for delays** — NEVER use `page.wait_for_timeout()`. The latter sends CDP protocol commands that anti-bot systems (especially reCAPTCHA) detect. `asyncio.sleep()` is invisible to the browser.
- **Use `page.wait_for_selector()` for DOM waits** — this is fine, it's event-driven.
- **Minimize `page.evaluate()` calls** before sensitive operations — each one generates detectable CDP traffic.
- **Don't use `page.set_viewport_size()`** manually — viewport is set at the binary level via CloakBrowser flags. Exception: `browser.connect(humanize=True)` sets viewport automatically because the humanize scroll layer requires it.

### Humanize (human-like interactions)

Use `browser.connect(profile=PROFILE, humanize=True)` for any script that clicks, types, or scrolls on the page. This patches Playwright with Bezier-curve mouse movements, realistic click timing, and per-character typing delays. **Critical rules:**

- **Always use `page.click(selector)`** — never `el = await page.query_selector(sel); await el.click()`. ElementHandle objects bypass all humanize patches (mouse teleports, clicks fire instantly, no timing).
- **Use `page.type(selector, text)` for typing** — humanize adds per-character timing, mistype simulation, and thinking pauses automatically. Don't write manual char-by-char loops with `page.keyboard.type()`.
- **Use `page.hover(selector)` for hover** — same humanize patching applies.
- Read-only `page.evaluate()` and `page.query_selector()` for *reading* attributes are fine — humanize only affects interaction methods.

### Step 3: Write Tests

Create `packages/<name>/tests/test_main.py`:

1. **Fixture-based tests** — parse saved HTML from `fixtures/`, verify extraction works
2. **Unit tests** — test individual functions with synthetic data
3. **Error detection tests** — modify fixtures to trigger healable errors, verify correct error type
4. **Response schema tests** — verify output matches the script contract

```python
"""Tests for <package> scraper."""

from pathlib import Path
# Import the extraction functions from the script

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"

def test_extract_from_fixture():
    """Test data extraction against saved page HTML."""
    html = (FIXTURES_DIR / "page_v1.html").read_text()
    # Test parsing logic against the fixture...

def test_empty_results_raises_healable_error():
    """Verify healable error when no results found."""
    # Test with HTML that has no matching data...

def test_response_schema():
    """Verify response matches script contract."""
    # Test that output has correct status and data keys.
    # To verify state staging, patch state_mod.stage to capture the
    # staged dict — see existing package tests for examples.
```

### Step 4: Run Tests

Run the tests using the local `.venv`:
```bash
.venv/bin/python -m pytest packages/<name>/tests/ -v
```

Fix any failures and iterate.

### Step 5: Live Test

Run the script against the live site using the local `.venv`:
```bash
echo '{}' | PYTHONPATH=. .venv/bin/python packages/<name>/scripts/main.py
```

Or with a specific action:
```bash
echo '{"action": "get_new_messages"}' | PYTHONPATH=. .venv/bin/python packages/<name>/scripts/main.py
```

If it fails, go back to Step 1 and investigate further.

### Step 6: Iterate

Repeat steps 1-5 until:
- Tests pass against fixtures
- Script works against the live site
- Error conditions are properly detected

Do not give up after a single failure. Create diagnostic scripts in `packages/<name>/tooling/` if needed to understand page behavior.

## Authentication & Login Detection

Sites require authenticated sessions via CloakBrowser browser profiles. Scripts never handle raw credentials — login is done manually via VNC.

### During Development (Interactive)

When you connect to CloakBrowser and land on a login page instead of the expected content:

1. **Stop and tell the user** — explain that the site requires authentication and they need to log in via VNC.
2. **Provide VNC instructions**:
   - Connect to the site's CloakBrowser VNC (check `config/browsers.json` for the host VNC port, e.g., `localhost:5900`)
   - The persistent page is already visible — log in directly on it
   - Once logged in, tell you to continue
3. **Resume investigation** — the login persists in Chrome's `--user-data-dir`, so reconnecting will have the authenticated session.

### In the Script (Runtime)

Every scraper must detect login/auth pages early and return a fatal error. This triggers n8n to send an urgent notification telling the user to VNC in and re-authenticate.

```python
async def _is_login_page(page) -> bool:
    """Detect if the browser landed on a login page instead of expected content.

    Check for site-specific signals: login form, redirect to auth URL,
    "sign in" buttons, etc. Be specific to the target site.
    """
    url = page.url
    # Example checks (customize per site):
    if "/login" in url or "/signin" in url or "/auth" in url:
        return True
    # Check for login form elements
    login_form = await page.query_selector("form[action*='login'], #login-form")
    if login_form:
        return True
    return False
```

When a login page is detected:
```python
if await _is_login_page(page):
    raise errors.auth_required(
        url=page.url,
        page_title=await page.title(),
    )
```

This returns a `fatal_error` with type `auth_required`. The n8n workflow routes this to the urgent notification channel (Pushbullet), telling the user to VNC into CloakBrowser and log in. The healer does **not** attempt to fix auth errors — they always require human intervention.

## Rules

- **Investigate before implementing** — always look at the actual page first.
- **Save real page data** as fixtures during investigation.
- **Test after every change** — both unit tests and live execution.
- **Live test is mandatory** — unit tests alone are not sufficient. After unit tests pass, always run the script against the real CloakBrowser. A live test catches integration issues (auth flows, page structure changes, network behavior) that mocked tests miss.
- **Don't run live action tests without permission** — for scripts that perform real side effects (clicking buttons, sending messages, emoji reactions), only run read-only/diagnostic tests until the user explicitly says to proceed. These actions affect real accounts and can't be undone.
- **Include diagnostic context** in all errors (URL, page title, snippet, selector).
- **Auth detection is mandatory** — every scraper must check for login pages before extracting data.
- **Follow Google Python Style Guide**.
- **Use the shared library** — don't reimplement browser connection, response building, or error types.
- **One profile per site** — profile names are domain-based (e.g., `example_com`). Check SPEC.md for which profile to use.
- **Let transient errors propagate** — don't catch `ConnectionError`, `TimeoutError`, or DNS errors in scripts. The runner classifies them automatically as `intermittent`.
- **Always commit after completion** — after tests pass and live test succeeds, commit without asking. This is the expected final step.
