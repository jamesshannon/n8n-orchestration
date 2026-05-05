# SPECS.md

Technical specification for the n8n-scripts framework.

## 1. Package Specification

### 1.1 Directory Layout

A package's only hard requirement is `SPEC.md` and `workflow.json`. Scripts, tests, and fixtures are present only when the package includes custom scripts.

Package names use **snake_case** (e.g., `my_scraper`) so the directory is a valid Python identifier and can be imported directly in tests.

```
packages/<package_name>/
├── SPEC.md                  # Package purpose, inputs, outputs, healing hints
├── workflow.json            # n8n workflow definition (version controlled)
├── scripts/                 # Optional — only if the package needs custom scripts
│   ├── main.py              # Primary script (entry point)
│   └── ...                  # Supporting modules
├── tests/                   # Required if scripts/ exists
│   ├── test_main.py
│   └── ...
├── fixtures/                # Saved page data and sample responses for tests
│   ├── inbox_page_v1.html   # Real page HTML captured during development
│   ├── success_response.json
│   └── error_response.json
├── tooling/                 # Diagnostic scripts used during development/healing
│   └── inspect_page.py      # E.g., dump page structure for debugging
├── state/                   # Runtime state (gitignored)
│   └── state.json
└── requirements.txt         # Package-specific Python dependencies (if any)
```

#### Package types

There are two first-class package shapes. Both use the same workflow, state, and healing infrastructure — they differ only in whether the package ships a Python script.

- **Scraper packages** include a `scripts/main.py` that talks to a hostile site via CloakBrowser and returns structured JSON. These get the full framework: the `/execute` endpoint, fixture-backed tests, and the self-healing loop.
- **Workflow-only packages** have no `scripts/` directory. The n8n workflow does all the work directly using HTTP Request / Code / sub-workflow nodes — typically when the package only needs to talk to well-behaved APIs (Home Assistant, iCal feeds, etc.) rather than scrape a fragile web UI. These still use the same state-commit machinery; the workflow stages and commits via HTTP endpoints instead of calling `state.stage()` from Python. See §2.2 for the `GET /state` and `POST /state/stage` endpoints.

Workflow-only packages do not participate in self-healing. There is no brittle DOM to auto-fix, and logic bugs in a Code node or sub-workflow are better diagnosed with `debug-workflow` and fixed via normal development. A package may start workflow-only and later add a `scripts/` directory if it needs to grow into a scraper; no architectural migration is required.

### 1.2 Package SPEC.md Format

Each package SPEC.md must contain the sections below. Sections marked *(scraper packages only)* can be omitted entirely for workflow-only packages.

```markdown
# <Package Name>

## Purpose
What this package does in plain English.

## Package Type
`scraper` or `workflow-only` — see §1.1.

## Trigger
How the workflow is triggered and rationale.
Examples:
- Cron: `*/15 * * * *` — check every 15 minutes
- Webhook: triggered by external service
- Manual: triggered by user

## Data Source
URL(s), API endpoints, login requirements, authentication method. For
workflow-only packages, list the external services the workflow talks to
(e.g., Home Assistant REST API, an iCal feed).

## Scripts *(scraper packages only)*
For each script in the package:
- Purpose and what it does
- Available actions (if multiple). Default action if none specified.
- Input parameters
- Expected output schema
- State it maintains (if any)

## Workflow Logic *(workflow-only packages only)*
Narrative description of what the n8n workflow does on each run —
enough for a reader to audit the logic without opening workflow.json.
Call out any Code nodes and their purpose.

## State Schema
Shape of the state object this package stages for commit.
- Scraper packages stage via `state.stage(input_data, new_state)` from Python.
- Workflow-only packages stage via `POST /packages/{name}/state/stage` from n8n.
Example: `{ "last_seen": { "<thread_id>": "<timestamp>" } }`

Omit this section if the package holds no state.

## Expected Output *(scraper packages only)*
JSON schema of the script's successful response.

## Healable Error Conditions *(scraper packages only)*
List of known failure modes the script should detect and report as healable:
- Selector not found (site redesign)
- Zero results when results expected
- Rate limiting / CAPTCHA

## Example Notification Rules
Severity-to-channel mapping. Example:
- urgent (locked out, auth failure) → Pushover
- info (new messages, healer fixed something) → Telegram
- healer_failed → Pushover

## Dependencies
External services, APIs, credentials needed. Env vars consumed by the
workflow (n8n reads via `{{ $env.VAR }}`) and/or by any scripts.

## Browser Profile *(scraper packages only)*
Which CloakBrowser profile this package uses (e.g., `example_com`).
Packages targeting the same site share a profile.
```

### 1.3 Script Contract

Scripts are optional. When a package includes scripts, they MUST follow this contract:

1. **Accept a JSON object via stdin** containing runtime config and an optional `action` field:
   ```json
   {"state": { ... }, "action": "send", "config": {"thread_id": "123", "message": "Hello!"}}
   ```
   - `state` — current persisted state from the last successful run (empty `{}` on first run)
   - `action` — which handler to run. If omitted, runs the default action (typically scraping/monitoring)
   - `config` — action-specific parameters (e.g., thread ID, message text). Not used by the default action.

   Available actions are documented in the package's SPEC.md. The `main()` function dispatches based on the `action` field:

   ```python
   def main(input_data: dict) -> dict:
       action = input_data.get("action", "default")
       state = input_data.get("state", {})
       config = input_data.get("config", {})

       if action == "send":
           thread_id = config.get("thread_id")
           message = config.get("message")
           if not thread_id or not message:
               raise errors.FatalError("invalid_input", "send requires config.thread_id and config.message")
           return asyncio.run(send_message(state, thread_id, message))
       if action == "react":
           # ... validate config, dispatch to handler
       # Default: scrape/monitor
       return asyncio.run(scrape(state))
   ```

   **Design rules for actions:**
   - The default action (no `action` field) is always the read-only scrape/monitor. It stages new state via `state.stage()`.
   - Non-default actions (send, react, etc.) are write operations triggered by n8n workflow decisions. They typically do **not** stage state — the next scheduled scrape picks up the change.
   - Validate required `config` fields early and raise `FatalError("invalid_input", ...)` for missing parameters.
   - Actions that interact with the page (clicking, typing) should connect with `humanize=True` for human-like behavior.

2. **Return structured JSON to stdout** — clean JSON only, no log output mixed in. Logs go to stderr (captured separately by the FastAPI server). One of these response shapes:

**Success response:**
```json
{
  "status": "success",
  "data": { ... }
}
```

State is staged out-of-band by the script via `state.stage()` (see Section 1.5), not returned in the response.

**Healable error response:**
```json
{
  "status": "healable_error",
  "error": {
    "type": "selector_not_found",
    "message": "CSS selector '.msg-thread' not found on inbox page",
    "context": {
      "url": "https://www.example.com/dashboard",
      "selector": ".data-item",
      "page_title": "Example | Dashboard",
      "page_snippet": "first 500 chars of page body..."
    }
  }
}
```

**Fatal error response** (not healable — human must intervene):
```json
{
  "status": "fatal_error",
  "error": {
    "type": "auth_required",
    "message": "Login page detected — human must VNC into CloakBrowser and log in"
  }
}
```

3. **Connect to CloakBrowser via CDP** at `http://cloakbrowser:9222` (configurable via env var `CLOAKBROWSER_URL`) using the appropriate browser profile
4. **Never fail silently** — if results are unexpectedly empty, treat it as a healable error
5. **Include diagnostic context** in healable errors (page snippet, URL, what was expected vs. actual) so the healer can diagnose without re-running
6. **Handle only deterministic work** — scraping, data extraction, state comparison. LLM evaluation, decision logic, notifications, and healing decisions belong in the n8n workflow.
7. **Log to stderr** — use standard Python `logging` to stderr. The FastAPI server captures this separately.
8. **Use `asyncio.sleep()` instead of `page.wait_for_timeout()`** — `wait_for_timeout()` sends CDP protocol commands that anti-bot systems (especially reCAPTCHA) can detect. Use `await asyncio.sleep(seconds)` for delays, and `page.wait_for_selector()` when waiting for DOM elements.

### 1.4 Error Types

Standard error types that scripts should detect:

| Type | Trigger | Typical Cause | Healable? |
|---|---|---|---|
| `selector_not_found` | Expected CSS/XPath selector missing | Site redesign | Yes |
| `unexpected_empty` | Query returned 0 results when >0 expected | Selector change or auth issue | Yes |
| `unexpected_structure` | Data parsed but doesn't match expected schema | Site changed data format | Yes |
| `navigation_failed` | Page didn't load or redirected unexpectedly | URL change, geo-block | Yes |
| `rate_limited` | CAPTCHA, 429, or block page detected | Too frequent requests | Yes |
| `auth_required` | Login page shown, session expired | Session cookie expired | **No** — human must VNC in |
| `intermittent` | 5xx error, blank page, timeout, DNS failure | Transient server/network issue | **No** — retry later |

Scripts may define package-specific error types beyond these.

**Transient error handling:** The runner (`shared/runner.py`) automatically classifies unhandled exceptions as transient when they match known network/infrastructure patterns (timeouts, DNS failures, connection refused, etc.) or are `ConnectionError` subclasses. Transient errors are returned as `fatal_error` with type `intermittent` — they are not healed and retry on the next scheduled run. Scripts do not need to catch these explicitly; the runner handles them.

**CloakBrowser connection errors:** `shared/browser.py` wraps CDP discovery failures (DNS, connection refused, timeout) as `ConnectionError` with a clear message like `"Cannot reach CloakBrowser at http://...: <reason>"`. This replaces raw urllib tracebacks with actionable context.

### 1.5 Deferred State Commit (Token-Based)

Packages do NOT persist their committed state directly. State commit is split into two phases — stage and promote — with an `execution_id` token providing compare-and-swap semantics under concurrent runs. The same mechanism is used by scraper packages and workflow-only packages; only the stage-phase API differs.

**Stage phase:**
1. Read current state from `state/state.json` (or empty if first run)
2. Compute the new state
3. Stage the new state keyed by the n8n parent workflow's `$execution.id`. Each stage call overwrites any previous pending file (overwrite-on-stage).

The staging API depends on the package type:

- **Scraper packages** stage from Python: `state.stage(input_data, new_state)`. The `execution_id` token is threaded in through stdin by the runner.
- **Workflow-only packages** stage from n8n: `POST /packages/{name}/state/stage` with body `{"execution_id": "{{ $execution.id }}", "state": { ... }}`. They can read current state with `GET /packages/{name}/state`. See §2.2.

Both paths write the same `state/pending.json` format and feed into the same promote phase.

**Promote phase (from n8n at end of workflow):**
4. n8n processes data through LLM evaluation, notifications, etc.
5. Only if the entire workflow succeeds, n8n calls `POST /packages/{name}/state/commit/{execution_id}` with its own `$execution.id` in the URL
6. The FastAPI server reads `pending.json`, compares its `execution_id` token to the URL token:
   - **Match** → atomically replace `state.json` with the staged state and delete `pending.json` (committed)
   - **Mismatch** → silent no-op (a concurrent run already overwrote pending; that run will own the eventual commit)
   - **No pending file** → silent no-op (already committed by another run, or nothing was staged)

The `execution_id` token is the n8n parent workflow's `$execution.id`, threaded through `Execute Script` (or the stage HTTP call) and into the `Commit State` URL. This gives compare-and-swap semantics without n8n having to carry state JSON between nodes.

If any downstream node fails, state is not committed. The next run will return the same data again. Downstream nodes must be tolerant of reprocessing (dedupe by item ID before notifying).

**Race scenario:** Run A stages pending. Run B starts before A's workflow finishes and stages its own pending (overwriting A's). If B's workflow succeeds first, B commits cleanly. If A's workflow then tries to commit, the token mismatch (or missing pending file) is a no-op — B's newer observation wins. If B fails before committing, A's commit is also refused (token mismatch), and the next run picks up the already-stale pending and overwrites it.

### 1.6 Test Requirements

Scraper packages (those with a `scripts/` directory) MUST have tests that:

1. **Save real page data** — During initial development, the scraper saves actual HTML/responses from the browser to `fixtures/`. Tests validate parsing against these snapshots.
2. **Test against fixtures** — Tests run the parsing/extraction logic against saved fixtures without hitting the network.
3. **Cover error detection** — Tests verify that the script correctly identifies healable error conditions (e.g., missing selector in a modified fixture).
4. **Validate response schema** — Tests confirm output matches the script contract (Section 1.3).
5. **Standard Unit Tests** - Unit tests against synthetic data and snippets, especially to prevent regressions.

When the healer fixes a script, it MUST also:
- Save the new page data as a new fixture (e.g., `inbox_page_v2.html`)
- Update tests to cover the new fixture
- Old fixtures are kept for regression testing

Workflow-only packages have no script to unit-test. Validation is instead:
- `python tooling/n8n_sync.py validate` — structural validation of `workflow.json`
- Manual test execution via the n8n UI against the live external services the workflow talks to

## 2. FastAPI Server

### 2.1 Overview

The n8n-scripts container runs a FastAPI server that provides the interface between n8n and package scripts.

### 2.2 Endpoints

**`POST /packages/{name}/execute`**
- Executes a package script
- Accepts JSON body with optional `action` field and runtime parameters:
  ```json
  {"action": "get_new_messages", "config": { ... }}
  ```
  If `action` is omitted, runs the default action.
- Runs the script as a subprocess, capturing stdout (JSON) and stderr (logs) separately
- Returns a server response wrapping the script's output:
  ```json
  {
    "script_response": { ... },
    "logs": ["stderr line 1", "stderr line 2"],
    "metadata": {
      "timestamp": "2026-03-21T10:30:00Z",
      "duration_ms": 1234,
      "package": "my_package",
      "action": "default"
    }
  }
  ```

**`GET /packages/{name}/state`**
- Returns the package's currently committed state as `{"package": "...", "has_state": bool, "state": { ... }}`
- Returns an empty `state` object on first run (no state file yet)
- Intended for workflow-only packages whose n8n workflow reads state directly. Scraper packages receive state via stdin through the runner and don't need this.

**`POST /packages/{name}/state/stage`**
- Stages new state under an execution_id token — HTTP equivalent of calling `state.stage(input_data, new_state)` from a script
- Request body: `{"execution_id": "{{ $execution.id }}", "state": { ... }}`
- Writes `packages/{name}/state/pending.json` with overwrite-on-stage semantics (most recent wins)
- Must be followed by `POST .../state/commit/{execution_id}` at the end of a successful workflow to promote to committed state
- Intended for workflow-only packages. Scraper packages should stage from inside `scripts/main.py`.

**`POST /packages/{name}/state/commit/{execution_id}`**
- Commits state for a package after a successful workflow run
- No request body — the new state was already staged to `pending.json` (by either a script or the stage endpoint)
- Reads `packages/{name}/state/pending.json`, verifies its `execution_id` token matches the URL path, and atomically promotes it to `state.json`
- Token mismatch or missing pending file is a silent no-op (returns `{"committed": false, "reason": "token_mismatch" | "no_pending"}`)
- Called from n8n with the parent workflow's `$execution.id` in the URL

**`POST /packages/{name}/heal`**
- Triggers the healer for a package
- Accepts JSON body: `{ "error": { ... } }` from the failed script run
- Invokes Claude Code to diagnose and fix (see Section 3)
- Returns wrapped response (same envelope as `/execute`):
  ```json
  {
    "heal_response": { "status": "healed", "commit": "abc123", "branch": "heal/...", "summary": "..." },
    "logs": ["INFO:healer.heal:Starting healing...", "..."],
    "metadata": { "timestamp": "...", "duration_ms": 45000, "package": "my_package", "error_type": "selector_not_found" }
  }
  ```
  `heal_response.status` is `"healed"` or `"heal_failed"`. On failure, includes `reason` and optionally `output` (stderr/stdout from Claude Code).

**`GET /packages/{name}/status`**
- Returns package health: last run time, last error, healing history, current state

### 2.3 Response Wrapping

The FastAPI server is the boundary between scripts and n8n. Scripts output clean JSON to stdout and logs to stderr. The server:
1. Runs the script as a subprocess
2. Captures stdout → parses as JSON into `script_response`
3. Captures stderr → splits into `logs` array
4. Adds `metadata` (timestamp, duration, package name, action)
5. Returns the wrapped response to n8n
6. Also logs to its own container stdout for Docker log access

If the script crashes (non-zero exit, invalid JSON on stdout), the server returns a `fatal_error` response with the stderr output as diagnostic context.

## 3. Self-Healing System

### 3.1 Healing Decision (n8n)

The n8n workflow — not the script or FastAPI server — decides whether to heal. The decision flow:

1. Script returns `healable_error`
2. n8n records the error type and timestamp
3. n8n checks: has this error type persisted for 60+ minutes across multiple runs?
   - **No** → Log it, do nothing. Likely intermittent.
   - **Yes** → Check healing attempt count for this package in the last 24 hours
     - Under 3 attempts → Trigger healing via `POST /packages/{name}/heal`
     - 3+ attempts → Notify human (healer can't fix it)

This logic is implemented as a shared n8n sub-workflow (see Section 6.2).

### 3.2 Healing Flow

```
n8n healing sub-workflow
        │
        ▼
POST /packages/{name}/heal with error JSON
        │
        ▼
heal.py invokes Claude Code CLI with the heal-package skill
        │
        ▼
Claude Code (iterative investigation loop):
  1. Reads SPEC.md for package purpose
  2. Reads script source and current fixtures
  3. Analyzes error context (page snippet, selectors, URL)
  4. Connects to CloakBrowser and examines the actual page
  5. May create diagnostic scripts in packages/<pkg>/tooling/
  6. Forms hypothesis, implements fix
  7. Saves new page data as fixture
  8. Updates tests
  9. Runs tests AND runs the actual script against live site
  10. If still broken → iterates (back to step 4)
  11. After several failed iterations → exits with detailed failure report
  12. If passing → commits to branch: heal/<package>/<error-type>
  13. Auto-merges to main if tests pass
        │
        ▼
heal.py returns result JSON to n8n:
  { "status": "healed", "commit": "abc123", "branch": "heal/...", "summary": "..." }
  or
  { "status": "heal_failed", "reason": "...", "iterations": 3 }
        │
        ▼
n8n sends notification per package's notification rules
```

### 3.3 Healer Invocation

The healer is a Python script at the framework level:

```
healer/
├── heal.py              # Entry point — receives package path + error JSON
└── CLAUDE.md            # Instructions for Claude Code when healing
```

`heal.py` responsibilities:
- Validate the error JSON
- Run Claude Code CLI as the non-root `healer` user (Claude Code refuses `--dangerously-skip-permissions` as root)
- Capture output and exit code with step-by-step logging
- Return structured result wrapped in the standard `{heal_response, logs, metadata}` envelope

**Healer authentication:** Claude Code uses a long-lived token from `claude setup-token` (requires Claude subscription), stored at `~/.claude.json`. The healer user's entire home directory (`/home/healer`) is persisted via a Docker named volume (`healer_home`) so the token survives container restarts. Setup: `docker exec -it -u healer <container> claude setup-token` → follow prompts. The healer runs with `--permission-mode bypassPermissions` to skip interactive permission prompts. Do not use `--dangerously-skip-permissions` — it implies `--bare` mode which disables OAuth/token auth.

**Attempt tracking:** Healing attempt counts and error persistence timers are tracked in the `healer_state` data table in n8n (see Section 4.6), not in the healer itself. Use `python tooling/n8n_sync.py reset-healing` to clear.

### 3.4 Healer CLAUDE.md

The healer's CLAUDE.md instructs Claude Code to follow an **iterative investigation loop**, not a single-shot fix:

1. **Understand**: Read the package SPEC.md, current script source, and existing fixtures
2. **Investigate**: Connect to CloakBrowser and examine the actual page. Compare with old fixtures. Create diagnostic scripts in `packages/<pkg>/tooling/` if needed to extract page structure.
3. **Diagnose**: Form a specific hypothesis about what changed
4. **Fix**: Edit the script to handle the new page structure
5. **Test**: Run unit tests against new fixtures AND run the actual script against the live site
6. **Iterate**: If still broken, go back to step 2 with new information. Don't just retry the same fix.
7. **Commit or fail**: After successful fix, commit to fix branch with format `heal(<package>): <description>`. After several failed iterations, exit with a detailed failure report explaining what was tried.

The key principle: Claude should investigate the problem like a developer would, not just pattern-match on the error message.

### 3.5 Healing Guardrails

- **Persistence threshold:** n8n only triggers healing after an error has persisted for 60+ minutes across multiple runs. Intermittent errors are logged but not healed.
- **Attempt limit:** Max 3 healing attempts per package per 24-hour window. After 3 failures, escalate to human notification.
- **Scope limit:** Healer may only modify files within the target package's directory.
- **Test requirement:** Healer must run tests after fixing. If tests fail, the heal is marked as failed and the fix branch is not merged.
- **No workflow changes:** Healer fixes scripts only, never `workflow.json`.
- **Fix branches:** Healer commits to `heal/<package>/<error-type>` branches. Auto-merge to main if tests pass.

## 4. n8n Workflow Structure

### 4.1 Standard Workflow Pattern

Every package workflow follows this general pattern (triggers vary per package):

```
[Trigger] → [Execute Script] → [Branch: status]
  ├── success → [LLM: evaluate output] → [Branch: action needed?]
  │                                         ├── yes → [Notify per rules] → [Commit State]
  │                                         └── no → [Commit State]
  ├── healable_error → [Healing Decision Sub-workflow]
  ├── fatal_error → [Notify Human (urgent channel)]
  └── intermittent → [Log, do nothing]
```

The LLM evaluation node parses script output and determines severity, whether action is needed, etc. Its output feeds downstream nodes.

**State commit** (`POST /packages/{name}/state/commit/{{ $execution.id }}`) is always the last node on the success path.

### 4.2 Script Execution

n8n calls the FastAPI server in the n8n-scripts container via HTTP Request nodes:
- `POST http://n8n-scripts:8000/packages/{name}/execute`
- `POST http://n8n-scripts:8000/packages/{name}/state/commit/{execution_id}`
- `POST http://n8n-scripts:8000/packages/{name}/heal`

### 4.3 Workflow JSON Management

- Workflows are defined as JSON in each package's `workflow.json`
- `tooling/n8n_sync.py` pushes workflows to n8n via its REST API (creates or updates by name)
- The sync tool auto-resolves credential references by matching node types to credentials configured in the target n8n instance
- Workflow JSON should use `"credentials": {}` — the sync tool fills in the correct IDs at upload time

### 4.5 n8n Workflow JSON Gotchas

These gotchas are automatically checked by `tooling/validate_workflows.py`, which also runs before every sync.

- **Switch condition format**: n8n's Switch v3 expects `combinator` as a sibling of `conditions`/`options` (not nested inside `options`), `options.version: 1` with `typeValidation: "strict"`, and a UUID `id` on each condition. The sync tool auto-fixes this at upload time, but source files should use the correct format. Copy from existing workflows.
- **Boolean operator must be `"equals"` (with 's').** Using `"equal"` (no 's') causes n8n to silently downgrade to a truthy check, matching any non-null value including `false`. String operators also use `"equals"`.
- **`$env.` expressions require `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`** in the n8n container environment (n8n blocks env access by default).
- **n8n's "Variables" feature requires a paid license.** Use OS environment variables with `N8N_EXTERNAL_VARIABLES` allowlist instead (see Section 8.4).
- **Credential references should use `"credentials": {}`** in workflow JSON. The sync tool resolves credentials at upload time (see Section 4.3).

### 4.4 Shared Sub-workflows

Common logic extracted into reusable n8n sub-workflows:

- **Execute Script**: Encapsulates script execution + all error handling. Package workflows call this and only receive success results. Handles: status branching, healing (with re-execution on success), fatal/intermittent error propagation (via Stop and Error — the Global Error Handler sends notifications).
- **Healing Decision**: Implements the 60-minute persistence check and attempt counting (Section 3.1). Returns heal status to caller.
- **Notification Router**: Routes notifications to the correct channel based on severity (info → Telegram, urgent → Pushbullet).

Sub-workflows reference each other via `%%SUBWORKFLOW:Name%%` placeholders, resolved at sync time. Stored in `templates/subworkflows/`.

Data tables use `%%DATATABLE:name%%` placeholders, also resolved at sync time.

LLM prompts can be externalized to markdown files via `%%PROMPT:filename%%` placeholders. When the sync tool encounters this placeholder in a workflow JSON string value, it reads the file from `<package>/prompts/<filename>` and inlines the contents. On export, the tool detects inlined prompts that match files in `prompts/` and restores the placeholders (updating the file if the prompt was edited in the n8n UI). This keeps long prompts readable, version-diffable, and easy to iterate on outside of workflow JSON.

### 4.5 Sub-workflow Error Propagation

Error paths in sub-workflows use **Stop and Error** nodes (`n8n-nodes-base.stopAndError`) to signal failure. The error bubbles up through the sub-workflow chain — the parent's `executeWorkflow` node fails, and the execution is marked as "Error" in n8n's history. No error-handling branches needed in parent workflows.

**Do not use `noOp` nodes as terminal nodes.** A `noOp` passes its input data through to the parent workflow, causing the parent to continue with unexpected data. Use `stopAndError` for error paths or a Code node that returns the specific data the parent expects for success paths.

The Execute Script sub-workflow has one success path (`Return Success` → returns `script_response` to parent) and four error paths, all ending with `stopAndError`:
- **Log Intermittent** — intermittent/unknown error, will retry next run
- **Stop After Fatal** — fatal error (no notification here; the global error handler handles it)
- **Not Healed** — healing not performed (transient, exhausted, or failed)
- **Stop After Retry Fatal** — healable error persisted post-heal

Error notifications for fatal and intermittent errors are **not** sent by Execute Script. Instead, the error bubbles up via `stopAndError`, the parent workflow fails, and the **Global Error Handler** sends a single, deduplicated notification. Only healing-status notifications (heal started, healed, exhausted) are sent directly by the Healing Decision sub-workflow, since those are informational rather than error alerts.

### 4.6 Healer State Data Table

The Healing Decision sub-workflow tracks healing state in an n8n **data table** called `healer_state` (one row per package). This replaces the previous `$getWorkflowStaticData()` approach — data tables are visible in the n8n UI, queryable via API, and survive workflow re-deploys.

**Table schema:**

| Column | Type | Purpose |
|--------|------|---------|
| `package_name` | string | Row key (one row per package) |
| `error_type` | string | Current error type being tracked |
| `first_seen` | string | ISO timestamp when error was first observed |
| `occurrence_count` | number | How many times the error has recurred |
| `heal_attempts` | string | JSON array of ISO timestamps |

**Setup:** `python tooling/n8n_sync.py setup-healer-table` (creates the table; idempotent).

**Reset:**
```bash
python tooling/n8n_sync.py reset-healing                    # clear all state for all packages
python tooling/n8n_sync.py reset-healing my_package          # clear all state for one package
python tooling/n8n_sync.py reset-healing --attempts-only    # clear attempts, keep error tracking
```

### 4.7 Global Error Handler

A shared error workflow (`templates/error_workflow.json`) is the **single source of error notifications**. It catches execution failures across all workflows and sub-workflows, deduplicates them, and sends Telegram alerts.

Every workflow (packages and sub-workflows) references the error handler via `settings.errorWorkflow`. In source JSON this uses the `%%ERROR_WORKFLOW%%` placeholder, resolved to the real workflow ID at sync time.

**Deduplication and throttling:** When a sub-workflow fails, both the sub-workflow's and parent's `errorWorkflow` fire. To prevent duplicate Telegram messages, the error handler checks a `workflow_errors` data table (see Section 4.8) before sending. If the same `error_message` was already notified within **2 hours**, the notification is suppressed. This handles both:
- **Sub/parent duplicates** — the same error fires twice within seconds; only the first (sub-workflow, with more specific node context) sends a notification.
- **Repeated failure spam** — a workflow running every 15 minutes with a persistent error only notifies once per 2-hour window.

**Node pipeline:**
```
Error Trigger → Format Message → Get Recent Errors (data table read)
  → Should Notify? (2-hour cooldown check)
  → Notify or Suppress (Switch)
    → [notify] Send Telegram → Record Error (data table upsert)
    → [suppress] No-op
```

Data table nodes use `onError: continueRegularOutput` so notification still fires if the table lookup fails (graceful degradation to always-notify).

The error handler is synced and published (activated) before all other workflows. On export, the resolved ID is restored to `%%ERROR_WORKFLOW%%`.

### 4.8 Workflow Errors Data Table

The Global Error Handler tracks notification history in an n8n **data table** called `workflow_errors`. This enables deduplication (same error from sub-workflow and parent) and throttling (same error recurring every 15 minutes).

**Table schema:**

| Column | Type | Purpose |
|--------|------|---------|
| `error_message` | string | Dedup key — the error message text |
| `workflow_name` | string | Name of the workflow that errored |
| `workflow_id` | string | n8n workflow ID |
| `node_name` | string | `lastNodeExecuted` from the error trigger |
| `last_notified` | string | ISO timestamp of last notification sent |
| `occurrence_count` | number | How many times this error triggered a notification |

**Setup:** `python tooling/n8n_sync.py setup-error-table` (creates the table; idempotent).

**Reset:**
```bash
python tooling/n8n_sync.py reset-errors                          # clear all error state
python tooling/n8n_sync.py reset-errors "My Workflow"            # clear state for one workflow
```

### 4.9 Retry Failed Workflows

A standalone workflow (`templates/retry_failed_workflows.json`) automatically re-executes workflows that failed and haven't recovered on their own. This addresses the case where infrequently-run workflows (e.g., daily) hit a transient error and don't get another chance until the next scheduled run.

**How it works:**
1. Runs every 30 minutes (Schedule Trigger)
2. Fetches all failed executions via the n8n API node
3. Filters to failures within the last 6 hours
4. Groups by workflow, keeping only the most recent failure per workflow
5. Excludes itself, the error handler, and sub-workflows (detected by `executeWorkflowTrigger` node type)
6. For each remaining workflow, checks if a successful execution occurred after the failure
7. If no success since failure, re-executes the workflow via an Execute Workflow node with a dynamic workflow ID

**Design decisions:**
- **Fresh execution, not retry:** For cron-based workflows, retrying a specific failed execution replays stale data. A fresh run picks up current state.
- **Sub-workflow exclusion:** Only top-level (parent) workflows are retried. The parent will call its sub-workflows as part of the fresh execution.
- **6-hour window:** Failures older than 6 hours are not retried — they likely need human attention.
- **`onError: continueErrorOutput`** on the Execute Workflow node so one workflow's failure doesn't block retrying others.

## 5. CloakBrowser Integration

### 5.1 Connection

Scripts connect to CloakBrowser via CDP using the shared browser module:

```python
from shared import browser

session = await browser.connect(profile="example_com")
try:
    page = session.page or await session.new_page()
    # ... scrape ...
finally:
    await session.close()
```

`session.close()` disconnects from CDP but leaves pages open for reuse on the next run. Full profile persistence (cookies, IndexedDB, cache, service workers) is handled by Chrome's `--user-data-dir` flag — no explicit save step needed.

### 5.2 Per-Profile Containers

Each site runs in its own CloakBrowser container with a persistent Chrome user data directory (`--user-data-dir=/data`):

- One container per site, named by domain (e.g., `cloakbrowser-example`)
- Each container has its own named volume (`cloakbrowser_example_data:/data`) for full Chrome profile persistence
- Profile names are based on the domain (e.g., `example_com`)
- Multiple packages targeting the same site share a container (and thus a profile)
- The browser registry at `config/browsers.json` maps profile names to container service names and ports
- Different fingerprint seeds per site so they appear as different devices
- Initial login is done manually via VNC (see Section 5.3)

### 5.3 Page Reuse

Pages are **not closed** between script runs. Each container keeps one persistent page open:

- On `connect(profile)`, the module checks `browser.contexts[0].pages` for existing pages
- If a page exists, it's returned via `session.page` — scripts can reuse it without re-navigating
- If no pages exist (fresh container), `session.page` is `None` — the script opens one via `session.new_page()`
- On `session.close()`, pages are left open — only the CDP connection is disconnected
- Sites that auto-update (like messaging inboxes) stay current without repeated navigation
- The always-open page is visible via VNC, so manual login works naturally
- If multiple pages exist on connect (orphans from crashed runs), extras are closed

### 5.4 VNC Access

The CloakBrowser Dockerfile is extended to include `x11vnc`:
- VNC exposed on per-container host ports (see `config/browsers.json` for port mapping)
- Used for manual login sessions and debugging
- The persistent page is always visible in VNC — the user can interact with it directly
- Scripts detect login pages and return `auth_required` (fatal error), which triggers a notification telling the user to VNC in and log in on the existing page

### 5.5 Container Configuration

Each CloakBrowser container runs `cloakserve` which starts Chromium with Xvfb and exposes CDP on port 9222. Key flags:
- **`--user-data-dir=/data`** — full Chrome profile persistence, backed by a Docker named volume
- **`--start-maximized`** — fills the 1920x1080 Xvfb display (small viewports look suspicious)
- Fingerprint/timezone/locale via environment variables (see Section 5.6)
- Note: do NOT pass `--headless=false` — on Chrome 145+ this paradoxically triggers the headless Ozone platform. Cloakserve defaults to headed mode without it.

The n8n-scripts container does NOT need a browser installed — it only needs `playwright` (for the CDP client) and connects over the network. The `BROWSER_REGISTRY_MODE` env var controls DNS resolution (`docker` for container-to-container, `local` for localhost with host-mapped ports).

### 5.6 Anti-Bot Detection

CloakBrowser is a patched Chromium binary with source-level stealth (not JS injection). The entrypoint passes these flags to `cloakserve`:

- **`--fingerprint=SEED`** — fixed seed (env: `CLOAKBROWSER_FINGERPRINT_SEED`) for a consistent device identity across container restarts. Without this, every restart generates a random fingerprint, which looks like a different device visiting from the same IP — a red flag for anti-bot systems.
- **`--fingerprint-timezone`** / **`--fingerprint-locale`** — set at the C++ binary level (env: `CLOAKBROWSER_TIMEZONE`, `CLOAKBROWSER_LOCALE`). Must match the server's actual IP location. CDP-level timezone/locale emulation is detectable; binary-level is not.
- **`--start-maximized`** — fills the Xvfb display. Small viewports are suspicious to anti-bot systems.

**Script-level anti-detection rules:**
- Use `asyncio.sleep()` instead of `page.wait_for_timeout()` — the latter sends CDP protocol commands that reCAPTCHA and other systems detect.
- Minimize `page.evaluate()` calls before sensitive operations — each one generates CDP traffic.
- Use `page.wait_for_selector()` for DOM waits (this is fine — it's event-driven, not polling).

### 5.7 Browser Registry

The registry at `config/browsers.json` is the source of truth for all browser profiles:

```json
{
  "profiles": {
    "example_com": {
      "service": "cloakbrowser-example",
      "host_cdp_port": 9222,
      "host_vnc_port": 5900,
      "fingerprint_seed": 12345,
      "timezone": "America/Los_Angeles",
      "locale": "en-US"
    }
  }
}
```

- `service` = Docker Compose service name = Docker network hostname
- `host_cdp_port` / `host_vnc_port` = ports exposed to localhost (for local dev / VNC)
- Internal ports are always 9222 (CDP) and 5900 (VNC)
- Managed via `tooling/manage_browsers.py` (list, add, remove, validate)

## 6. Docker Setup

### 6.1 Docker Compose

The engine's `docker-compose.yml` defines n8n and n8n-scripts. CloakBrowser containers are defined in the local repo's `compose.yml` (see `local.example/compose.example.yml` for a template).

```yaml
services:
  n8n:
    image: n8nio/n8n
    ports:
      - "5678:5678"
    volumes:
      - n8n_data:/home/node/.n8n

  n8n-scripts:
    build: .
    ports:
      - "8000:8000"
    environment:
      - BROWSER_REGISTRY_MODE=docker
      - N8N_API_URL=http://n8n:5678/api/v1
      - N8N_API_KEY=${N8N_API_KEY}
      - ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY}
      - N8N_SCRIPTS_LOCAL=/app/local
    volumes:
      - ./local:/app/local
    restart: unless-stopped

volumes:
  n8n_data:
```

See also Section 8.1 for the local development Docker Compose override.

### 6.2 n8n-scripts Dockerfile

Based on Python 3.12. Needs:
- Python 3.12 + pip
- `playwright` (CDP client only — no browser binary needed)
- Claude Code CLI (for the healer)
- Node.js (Claude Code dependency)
- FastAPI + uvicorn
- Package dependencies from each package's `requirements.txt`

### 6.3 CloakBrowser Dockerfile

Extends `cloakhq/cloakbrowser` to add:
- `x11vnc` for VNC access
- Data directory at `/data` (used as `--user-data-dir` for full Chrome profile persistence)
- Entrypoint that starts Xvfb, x11vnc, and `cloakserve` with fingerprint/timezone/locale flags

### 6.4 Credential Management

- **n8n API key:** environment variable on n8n-scripts container
- **Anthropic API key:** environment variable on n8n-scripts container (for healer)
- **Site credentials:** Stored in Chrome's persistent profile (`--user-data-dir=/data`) on per-container named volumes. Login is manual via VNC. Scripts never handle raw credentials.

## 7. Framework-Level Files

```
n8n-scripts/                 # Engine (public, open-sourceable)
├── CLAUDE.md                # Framework-level Claude Code guidance
├── SPECS.md                 # This file
├── README.md                # Project overview
├── Dockerfile               # n8n-scripts container
├── docker/
│   └── cloakbrowser/
│       └── Dockerfile       # Extended CloakBrowser with VNC
├── docker-compose.yml       # Engine + n8n services
├── requirements.txt         # Framework-level Python dependencies
├── server/
│   ├── app.py               # FastAPI application
│   ├── routes.py            # Package endpoints
│   └── runner.py            # Script execution + log capture
├── shared/                  # Shared Python utilities for packages
│   ├── paths.py             # Centralized path resolution (ENGINE_ROOT, LOCAL_ROOT)
│   ├── browser.py           # CloakBrowser CDP connection + profile management
│   ├── response.py          # Success/error response builders
│   ├── errors.py            # Healable error types and builders
│   └── state.py             # State read/write utilities
├── healer/
│   ├── heal.py              # Healer entry point
│   └── CLAUDE.md            # Healer instructions for Claude Code
├── tooling/                 # Dev tools (sync, validate, inspect)
│   ├── n8n_sync.py          # Push/pull workflow JSON via n8n API
│   ├── validate_workflows.py
│   ├── manage_browsers.py
│   └── inspect_execution.py
├── templates/
│   ├── workflow_base.json   # Base n8n workflow template
│   └── subworkflows/        # Framework sub-workflows
│       ├── execute_script.json
│       ├── healing_decision.json
│       └── notification_router.json
├── local.example/           # Skeleton for the local (private) repo
└── .claude/
    └── skills/              # Claude Code skill definitions
        ├── create-package/
        ├── create-scraper/
        ├── create-workflow/
        ├── heal-package/
        └── debug-workflow/

local/                       # Local repo (private, user-specific, separate git repo)
├── packages/                # All packages live here
│   ├── <package-name>/
│   │   └── ...
│   └── _shared/
│       └── subworkflows/    # User-specific sub-workflows
├── config/                  # browsers.json, n8n_env.json, settings.json, etc.
├── compose.yml              # CloakBrowser container definitions
└── CLAUDE.md                # Private conventions (user voice, etc.)
```

## 8. Local Development

### 8.1 Dev Environment

Local development runs the same Docker containers as production, with local code volume-mounted into the n8n-scripts container. This ensures the same Python version (3.12), same FastAPI server, and same script execution path.

```bash
docker compose -f docker-compose.dev.yml up -d
```

This starts:
- **cloakbrowser** — CDP on `:9222`, VNC on `:5900`
- **n8n-scripts** — FastAPI server on `:8000`, with `.:/app` volume mount (local code)

Code changes are reflected immediately — no rebuild needed. The container uses the same `server/runner.py` execution path as production: stdin payload with state injection, stdout/stderr capture, PYTHONPATH set.

A local `.venv` is also maintained for fast unit tests and IDE support:
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/pip install pytest
```

The local n8n instance is optional (`--profile n8n`) and recommended for workflow validation (see Section 8.3).

### 8.1.1 Testing Scripts

There are three ways to run scripts, from fastest to most production-like:

1. **Unit tests** (local `.venv`, mocked browser, fastest):
   ```bash
   .venv/bin/python -m pytest packages/<name>/tests/ -v
   ```

2. **Direct execution** (local `.venv`, real CloakBrowser, quick iteration):
   ```bash
   echo '{"state": {}}' | PYTHONPATH=. .venv/bin/python packages/<name>/scripts/main.py
   ```
   Note: uses local Python (may differ from container's 3.12) and skips `server/runner.py` wrapping.

3. **API execution** (Docker container, production path, final validation):
   ```bash
   curl -s -X POST http://localhost:8000/packages/<name>/execute | python -m json.tool
   ```
   This is the same path production uses: `server/runner.py` reads state, builds stdin payload, runs the script as a subprocess, captures stdout/stderr, returns structured JSON.

### 8.2 Development Loop

Package creation is iterative. The `create-package` skill orchestrates this process, but the core loop for scraper development is:

1. **Investigate the target site** — Connect to CloakBrowser, examine the page structure, identify selectors and data patterns
2. **Write the script** — Implement scraping logic following the script contract
3. **Save fixtures** — Capture real page HTML for test fixtures
4. **Write tests** — Unit tests against synthetic data, fixture-based tests against real pages
5. **Run against live site** — Execute the script against the actual target
6. **Iterate** — If output is wrong or errors occur, go back to step 1

Claude should follow this loop naturally, not try to write a complete script in one shot. The `tooling/` directory exists for diagnostic scripts created during this process (e.g., a script that dumps the page's DOM structure to help identify selectors).

### 8.3 n8n Workflow Validation

The dev Docker Compose includes a local n8n instance for workflow testing:

```bash
# First-time setup:
# 1. Start n8n-dev container
docker compose -f docker-compose.dev.yml --profile n8n up -d

# 2. Open http://localhost:5678 and create owner account
# 3. Activate Community Edition license (free, Settings → Community)
# 4. Create API key: Settings → API → Add API Key
# 5. Save to .env:
#    N8N_API_KEY=<your-key>

# Sync workflows to local n8n (creates or updates)
python tooling/n8n_sync.py              # all packages
python tooling/n8n_sync.py my_package    # one package
```

The n8n-dev container shares a Docker network with n8n-scripts, so workflow HTTP Request nodes referencing `http://n8n-scripts:8000/...` work as-is.

**Testing a workflow**: Open `http://localhost:5678`, find the workflow, and click **Test workflow**. The n8n public API doesn't support triggering executions — manual execution must go through the UI.

**What this validates**: workflow loads without errors, nodes connect properly, HTTP nodes reach n8n-scripts, script execution returns expected data, branch logic works.

**What requires production**: Real schedule triggers, healer integration. Notification credentials (Telegram, Pushbullet) can be configured in either dev or production n8n — see Section 8.4.

### 8.4 n8n Environment Variables

Workflows reference runtime config (notification destinations, etc.) via n8n environment variable expressions like `{{ $env.TELEGRAM_CHAT_ID }}`. This keeps config out of workflow JSON, so values aren't overwritten when workflows are re-synced.

**How it works:**
1. Variables are defined in `config/n8n_env.json` with descriptions and required/optional flags
2. Docker Compose files pass `.env` values into the n8n container
3. `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` allows workflows to read env vars (n8n blocks this by default)
4. `N8N_EXTERNAL_VARIABLES` allowlists which env vars are accessible via `$env.` in workflows
5. `tooling/n8n_sync.py` checks that required variables are set before syncing

**Setup:**
```bash
# Add to .env (real values, not committed to git):
TELEGRAM_CHAT_ID=123456789
PUSHBULLET_DEVICE_ID=abc123    # optional

# Restart n8n to pick up new env vars:
docker compose -f docker-compose.dev.yml --profile n8n up -d n8n-dev
```

**Adding a new env var:**
1. Add the variable to `config/n8n_env.json`
2. Add pass-through lines to both `docker-compose.yml` and `docker-compose.dev.yml`
3. Add the variable name to the `N8N_EXTERNAL_VARIABLES` list in both compose files
4. Reference in workflow JSON as `={{ $env.VAR_NAME }}`

**Note:** n8n's "Variables" feature (Settings → Variables) requires a paid license. We use OS environment variables with the `N8N_EXTERNAL_VARIABLES` allowlist instead, which works on Community Edition.

## 9. Claude Code Integration

### 9.1 Skill Structure

Skills follow the [Anthropic skill format](https://github.com/anthropics/skills): a `SKILL.md` with YAML frontmatter (name, description) and markdown instructions, plus optional `references/` and `scripts/` directories. The description field controls when the skill triggers.

Each skill uses **progressive disclosure**:
- Metadata (name + description) is always in context
- SKILL.md body loads when triggered
- Reference docs (examples, n8n node documentation) load on demand

### 9.2 Skills

Separate skills for distinct concerns:

- **create-package**: Orchestrates new package creation. Interviews the user about what they want, writes SPEC.md, then delegates to `create-scraper` and `create-workflow`. Follows a phased approach: Research → Plan → Implement → Test → Iterate.
- **create-scraper**: Writes a web scraper script following the script contract. Connects to CloakBrowser to investigate the target page. Saves real page data as fixtures. Writes tests (fixture-based + unit). Handles browser profiles and error detection. Iterates until the script works against the live site.
- **create-workflow**: Generates n8n workflow JSON using the standard pattern, reference docs, and examples. Configures trigger, LLM evaluation node, notification routing, and state commit. Validates against local n8n if available.
- **heal-package**: The same iterative investigation loop the production healer uses (Section 3.4), but interactive. Connects to CloakBrowser, examines the page, creates diagnostic tooling, fixes and tests iteratively.

### 9.3 Iterative Development Principle

All skills that create or modify scripts MUST follow an iterative approach:
- Investigate before implementing (examine the actual page, not just guess)
- Test after each change (unit tests + live execution)
- Iterate on failures (don't give up after one attempt)
- Create diagnostic tooling in `packages/<name>/tooling/` when needed
- Exit with a clear failure report after exhausting reasonable attempts, not after a single failure

### 9.4 Production (Healer)

In production, Claude Code runs non-interactively in the n8n-scripts container. The healer invokes it with `--print` mode and a fully-specified prompt referencing the `heal-package` skill. No human interaction required.

### 9.5 n8n Workflow Generation

Claude Code generates n8n workflow JSON using:
- Documentation and examples of the n8n workflow JSON format (stored in skill `references/`)
- The standard workflow pattern (Section 4.1) as a base template
- Package-specific configuration (trigger, script path, notification rules)
- Shared sub-workflows for healing decision and notification routing

### 9.6 DRY Principles

During package development, common patterns should be identified and extracted:

- **Python**: Shared utilities in `shared/` for browser connection, response formatting, state management, error builders. Package scripts import from these.
- **n8n**: Shared sub-workflows in `templates/subworkflows/` for healing decision logic, notification routing. Package workflows reference these.
- When creating a new package, check existing packages for similar patterns before writing new code.

## 10. Resolved Decisions

Decisions made during design that were previously open questions:

| Decision | Resolution | Rationale |
|---|---|---|
| Script execution method | FastAPI HTTP server | Cleanest interface, extensible per-package, n8n uses HTTP Request nodes natively |
| Credential storage | Browser profiles on disk, manual VNC login | Safer than passing credentials, reduces bot detection, simpler scripts |
| Notification delivery | Per-package config: Telegram (info) and Pushbullet (urgent) | Different severities warrant different channels, configured in SPEC.md |
| n8n workflow JSON generation | Docs + examples + skills | More maintainable than a schema library, leverages Claude's understanding |
| Healer container isolation | Same container as scripts | Simpler deployment, healer needs access to package files anyway |
| Healer git strategy | Commits to fix branches, auto-merges if tests pass | Version controlled healing, but no manual review bottleneck |
| State management | Token-based deferred commit — script stages pending state with $execution.id, n8n promotes via /state/commit/{execution_id} at end | Prevents state corruption when downstream nodes fail; $execution.id token gives compare-and-swap semantics for concurrent runs without threading state JSON through nodes |
| Intermittent errors | n8n waits 60+ min of persistent errors before healing | Avoids wasting healing attempts on transient issues |

## 11. Remaining Open Questions

| Question | Context |
|---|---|
| CloakBrowser resource limits | How much RAM/CPU can the host spare for a headed Chromium instance? |
| Healer git push | Should healer auto-push to remote after merge, or wait for a sync cycle? |
| n8n sub-workflow import | Does n8n's API support creating/updating sub-workflows the same way as regular workflows? |
