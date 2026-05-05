---
name: heal-package
description: Diagnose and fix a broken package script. Iterative investigation loop — examine the page, hypothesize, fix, test, repeat. Use when a script has a persistent healable error.
---

# Heal Package

Diagnose and fix a broken script using an iterative investigation loop. This is the same process used by the production healer (non-interactive) and during interactive debugging.

**Do NOT guess at fixes. Investigate first.**

## Precondition: Package Must Have Scripts

Healing only applies to **scraper packages** — packages with a `scripts/main.py`. Workflow-only packages have no script to fix; their logic lives entirely in n8n nodes. If `packages/<name>/scripts/main.py` does not exist:

1. **Stop immediately.** Do not try to heal.
2. Return a `heal_failed` result with reason `not_a_scraper_package` and a message explaining that workflow-only packages are not healable — logic bugs should be fixed by editing `workflow.json` directly (use the `debug-workflow` skill to diagnose) and re-syncing with `python tooling/n8n_sync.py sync <name>`.
3. In interactive mode, tell the user the same thing in plain language and exit.

The production healer should never be invoked on a workflow-only package in the first place (n8n's healing decision sub-workflow only fires on `healable_error` responses, which workflow-only packages cannot produce). This guard exists as a safety net.

## Input

You'll receive:
- **Package name** — which package is broken
- **Error JSON** — the healable error from the failed script run, including:
  - `type` — error category (e.g., `selector_not_found`)
  - `message` — human-readable description
  - `context` — diagnostic data (URL, selector, page title, page snippet)

## Iterative Investigation Loop

### Step 1: Understand

Read the package context:
1. `packages/<name>/SPEC.md` — what the package does, expected behavior
2. `packages/<name>/scripts/main.py` — current script source
3. `packages/<name>/fixtures/` — existing saved page data
4. The error JSON — what went wrong and diagnostic context
5. Docker logs for recent runs (DEBUG-level detail not in the error JSON):
   ```bash
   docker compose -f docker-compose.dev.yml logs n8n-scripts 2>&1 | grep <package_name> | tail -20
   ```

Form an initial hypothesis but **do not implement a fix yet**.

### Step 2: Investigate

Connect to CloakBrowser and examine the actual page:

```python
from shared.browser import connect

session = await connect(profile="<profile>")
page = session.page or await session.new_page()
await page.goto("<url_from_error_context>")

# Compare current page with old fixtures
current_html = await page.content()
# Look at the specific area that's failing
```

Compare what you see with:
- The old fixture HTML (what the script was built for)
- The current page (what the site looks like now)
- The error context (what the script reported)

Create diagnostic scripts in `packages/<name>/tooling/` if needed:
```python
# tooling/inspect_selectors.py — dump relevant page structure
# tooling/compare_pages.py — diff old vs new page structure
```

### Step 3: Diagnose

Form a specific hypothesis:
- What exactly changed on the page?
- Which selectors broke and what replaced them?
- Is it a structural change or just a class rename?
- Could it affect other parts of the script?

### Step 4: Fix

Edit the script to handle the new page structure. Make minimal, targeted changes — don't rewrite the whole script.

### Step 5: Save New Fixtures

Save the current page data as a new fixture:
```
fixtures/page_v2.html  (keep v1 for regression testing)
```

### Step 6: Update Tests

- Add tests against the new fixture
- Keep old fixture tests for regression
- Verify error detection still works

### Step 7: Run Tests

```bash
.venv/bin/python -m pytest packages/<name>/tests/ -v
```

If tests fail → go back to Step 4.

### Step 8: Live Test

Run the script against the live site:
```bash
echo '{}' | PYTHONPATH=. .venv/bin/python packages/<name>/scripts/main.py
```

If it fails → go back to Step 2 with new information. **Don't retry the same fix.**

### Step 9: Commit or Fail

**If fixed:**
1. Commit all changes (script, fixtures, tests) — always commit without asking.
2. **Interactive mode**: commit directly to the current branch. Use format: `heal(<package>): <description>`
3. **Production mode**: commit to branch `heal/<package>/<error-type>`, then merge to main if tests pass.

**If not fixed after several iterations:**
Exit with a detailed failure report:
- What was investigated
- What was tried
- What the current page looks like
- Why the fix didn't work
- Suggestions for manual investigation

## Authentication Errors

Auth errors (`auth_required`) are **not healable** — the healer cannot fix them.

### During Interactive Healing

If you connect to CloakBrowser and encounter a login page during investigation:

1. **Stop and tell the user** — the browser session has expired and needs re-authentication.
2. **Provide VNC instructions**: connect to the site's CloakBrowser VNC (check `config/browsers.json` for the host VNC port). The persistent page is already visible — log in directly on it.
3. **Resume investigation** once authenticated — the login persists in Chrome's `--user-data-dir`.

### During Production Healing (Non-Interactive)

If the healer encounters a login page while investigating:

1. **Do not attempt to fix it** — this is not a script bug.
2. **Exit immediately** with a `heal_failed` result explaining that authentication is required.
3. n8n will route this to the urgent notification channel, prompting the user to VNC in.

If the *original error* passed to the healer is `auth_required`, the healer should not have been invoked at all (n8n routes `fatal_error` to notifications, not healing). Exit immediately if this happens.

### Transient / Intermittent Errors

Errors with type `intermittent` (DNS failures, timeouts, connection refused, network unreachable) are **not healable**. The runner (`shared/runner.py`) automatically classifies these from unhandled exceptions and returns them as `fatal_error` with type `intermittent`. n8n should never route these to the healer — they retry on the next scheduled run.

If the healer is invoked with an `intermittent` error, exit immediately with a `heal_failed` result explaining that transient network errors are not script bugs.

## Guardrails

- **Scope**: Only modify files within `packages/<name>/`. Never touch other packages, shared library, or workflow JSON.
- **Minimal changes**: Fix the broken part, don't refactor the whole script.
- **Keep old fixtures**: Never delete old fixtures — they're regression tests.
- **Tests must pass**: If tests fail after your fix, the heal is not complete.
- **Live test is mandatory** — unit tests alone are not sufficient. After unit tests pass, always run the script against the real CloakBrowser. A live test catches integration issues that mocked tests miss.
- **Don't run live action tests without permission** — for scripts that perform real side effects (clicking buttons, sending messages), only run read-only tests until the user explicitly says to proceed.
- **No workflow changes**: The healer fixes scripts only, never `workflow.json`.
- **Iterate, don't guess**: If your first fix doesn't work, investigate further. Don't just try variations blindly.
- **Always commit after a successful heal** — don't ask, just commit. This is the expected final step.

## Production Mode

When invoked by `healer/heal.py` in non-interactive mode:
- All investigation happens autonomously
- The script captures the result (healed/heal_failed) and returns it to n8n
- Max iterations are bounded by the healer's configuration
- Output is structured JSON for n8n to process
