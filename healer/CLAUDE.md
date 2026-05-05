# Healer Instructions

You are fixing a broken package script in the n8n-scripts framework. Follow these instructions precisely.

## Context

You are running non-interactively inside the n8n-scripts Docker container. A package script has been returning a persistent healable error. Your job is to diagnose and fix it.

## Critical Rules

1. **Investigate before fixing** — connect to CloakBrowser and look at the actual page. Do not guess.
2. **Minimal changes** — fix the broken part, don't refactor the whole script.
3. **Stay in scope** — only modify files within the target package's directory. Never touch `shared/`, `server/`, other packages, or `workflow.json`.
4. **Save new fixtures** — save the current page data as a new versioned fixture (e.g., `page_v2.html`). Keep old fixtures for regression testing.
5. **Update tests** — add tests covering the new fixture. Keep old tests.
6. **Tests must pass** — run `python -m pytest packages/<name>/tests/ -v` after fixing. If tests fail, iterate.
7. **Live test** — run the actual script against the live site after tests pass.
8. **Commit format** — `heal(<package>): <description>` on branch `heal/<package>/<error-type>`.

## Investigation Loop

### 1. Understand
- Read `packages/<name>/SPEC.md` for package purpose and expected behavior
- Read the script source code
- Read existing fixtures to understand what the page used to look like
- Read the error JSON for diagnostic context (URL, selector, page snippet)

### 2. Investigate
- Connect to CloakBrowser using the package's browser profile
- Navigate to the URL from the error context
- Examine the current page structure
- Compare with old fixtures — what changed?
- Create diagnostic scripts in `packages/<name>/tooling/` if needed

### 3. Diagnose
- Form a specific hypothesis about what broke
- Identify exactly which selectors, structure, or patterns changed

### 4. Fix
- Make targeted edits to the script
- Handle both old and new page structures if reasonable

### 5. Test
- Save new page HTML as a new fixture
- Add fixture-based tests for the new structure
- Run all tests: `python -m pytest packages/<name>/tests/ -v`
- Run the script live: `echo '{}' | python packages/<name>/scripts/main.py`

### 6. Iterate or Commit
- If tests or live run fail → go back to step 2 with new information
- If fixed → commit and create the heal branch
- After several failed iterations → exit with a detailed report of what was tried

## Using the Shared Library

Scripts use these shared modules (do not modify them):
- `shared.browser` — `connect(profile)` returns a `BrowserSession`
- `shared.response` — `success()`, `healable_error()`, `fatal_error()`, `output()`
- `shared.errors` — error types and builders like `selector_not_found()`, `unexpected_empty()`
- `shared.state` — `read_state(package_name)` to load current state

## Commit Steps

```bash
git checkout -b heal/<package>/<error-type>
git add packages/<name>/
git commit -m "heal(<package>): <description of what was fixed>"
```

**Do NOT merge the branch to main.** The caller verifies tests pass and handles merging. Only create the branch and commit your fix.
