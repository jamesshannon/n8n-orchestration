# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Purpose

Framework for building self-healing n8n workflow packages. Each package has an n8n workflow definition. In many cases, the package will include Python script(s) (typically a web scraper using CloakBrowser via CDP) and tests. Scripts return structured JSON. When a script detects a fixable failure (e.g., changed CSS selectors), it returns a healable error, and n8n triggers a healer that uses Claude Code to auto-fix the script.

See `README.md` for architecture overview and `SPECS.md` for full technical spec.

## Repo Layout

This is the **engine** (public) repo. User-specific content (packages, config, subworkflows) lives in a separate **local** repo, wired via the `N8N_SCRIPTS_LOCAL` env var (default: `./local`).

```
n8n-scripts/          # Engine (this repo)
  shared/             # Framework modules (paths, browser, state, errors, runner)
  server/             # FastAPI server
  healer/             # Self-healing system (Claude Code integration)
  tooling/            # Dev tools (sync, validate, inspect, manage browsers)
  templates/          # Framework workflow templates + generic subworkflows
  docker/             # Dockerfile, entrypoint
  local.example/      # Skeleton for setting up a local repo

local/                # Local repo (private, separate git repo)
  packages/           # All packages
    _shared/          # Cross-package resources
      subworkflows/   # User-specific subworkflows
  config/             # browsers.json, n8n_env.json, settings.json, etc.
  compose.yml         # CloakBrowser container definitions
```

## Key Concepts

- **Package**: A self-contained automation unit in `local/packages/<name>/` with SPEC.md and workflow.json. Scripts and tests are optional but typical.
- **Script contract**: Scripts accept JSON via stdin (with optional `action` field), return JSON to stdout (`status: "success" | "healable_error" | "fatal_error"`), and log to stderr. See SPECS.md Section 1.3.
- **Deferred state (token-based)**: Scripts stage new state via `state.stage(input_data, new_state)` which writes `state/pending.json` keyed by the n8n `execution_id` token threaded through stdin. n8n promotes pending → state at the end of a successful workflow via `POST /packages/{name}/state/commit/{{ $execution.id }}`. The server only promotes if the URL token matches the staged token, giving compare-and-swap semantics across concurrent runs. See SPECS.md Section 1.5.
- **FastAPI wrapping**: The server captures script stdout (JSON) and stderr (logs) separately, wraps them with metadata in the response to n8n. Scripts never mix logs into stdout.
- **Healer**: Runs Claude Code non-interactively (as the non-root `healer` user) to fix broken scripts. Commits to `heal/<package>/<error-type>` branches in the local repo, auto-merges if tests pass.
- **CloakBrowser**: Anti-detection Chromium (source-level C++ patches) with per-site containers. Each site gets its own container with `--user-data-dir=/data` for full Chrome profile persistence (cookies, IndexedDB, cache, service workers). Scripts use `playwright` to connect over CDP — no local browser needed. Pages are kept open between runs for reuse. Site auth is via manual VNC login on the persistent page. A fixed fingerprint seed ensures consistent device identity across container restarts. Scripts must use `asyncio.sleep()` instead of `page.wait_for_timeout()` to avoid detectable CDP signals.
- **Page reuse**: Pages are not closed between script runs. `session.page` returns the existing page (or `None` if fresh container). Scripts reuse the existing page when possible, only opening a new one if none exists.
- **Browser registry**: `local/config/browsers.json` maps profile names to container service names and host ports. Managed via `tooling/manage_browsers.py`.

## Architecture

Docker containers:
- **n8n** — workflow orchestration, triggers, LLM evaluation, notifications
- **n8n-scripts** (this repo) — FastAPI server (:8000), healer with Claude Code CLI
- **cloakbrowser-\*** — per-site headed Chromium containers with `cloakserve` (CDP :9222) and `x11vnc` (VNC :5900), each with a persistent named volume for Chrome's user data directory

## Design Principles

- **n8n handles logic**: Workflows handle LLM evaluation, decision branching, notifications, healing decisions, and state commits. Scripts do only deterministic work (scraping, data extraction, state comparison).
- **Scripts never fail silently**: Unexpected states (empty results, missing selectors) are healable errors with diagnostic context.
- **Intermittent errors are not healed**: n8n waits 60+ minutes of persistent errors before triggering healing. Transient failures (5xx, timeouts) are logged and retried on the next cycle.
- **DRY**: Common Python patterns go in `shared/`. Common n8n logic goes in sub-workflows (`templates/subworkflows/`).
- **Tests use real data**: Scrapers save actual page HTML to `fixtures/` during development. Tests validate against these snapshots *plus* unit tests with fake data. Healer saves new fixtures when fixing.

## Conventions

- Python 3.12 for all scripts, compliant with Google Style Guide.
- Scripts connect to CloakBrowser via `playwright`'s CDP client, not by launching a local browser.
- Each site gets its own CloakBrowser container with a persistent Chrome profile. Multiple packages for the same site share a container. Profile name is based on the domain (e.g., `example_com`). Registry at `local/config/browsers.json`.
- n8n workflows follow the standard pattern: Trigger → Execute Script → Branch on status → LLM evaluate → Notify → Commit State.
- Healer commits use format: `heal(<package>): <description>` on branch `heal/<package>/<error-type>`.
- Notifications are per-package: urgent → Pushover, info → Telegram (configurable in each package's SPEC.md).
- LLM prompts in workflows can be externalized to `<package>/prompts/<name>.md` using `%%PROMPT:name.md%%` placeholders in workflow JSON. The sync tool inlines them on sync and restores them on export. Prefer this for any prompt longer than a few sentences.
- Repo-level static config (unit maps, entity names, temp ranges) can be externalized to `local/config/<name>.json` using `%%CONFIG:name.json%%` placeholders. The sync tool inlines the file as a compact JSON literal inside Code node JavaScript, e.g. `const config = %%CONFIG:my_config.json%%;`. Round-tripped via restore on export. Use this when the same static data is needed across multiple workflows.
- A global error handler workflow (`templates/error_workflow.json`) catches unhandled execution failures and sends Telegram alerts. All **top-level** workflows must include `"errorWorkflow": "%%ERROR_WORKFLOW%%"` in their settings. The sync tool resolves this placeholder automatically. **Subworkflows must NOT set `errorWorkflow`** — their errors propagate to the parent via `stopAndError`, and setting it on both causes duplicate notifications.
- **n8n If node gotcha (strict mode):** Don't use `notTrue` on a field that may be `undefined` — in strict type validation mode, `undefined` is not boolean, so `notTrue` evaluates to false. Instead, check for existence of a real field (e.g., `string.exists` on `gap_start`) to distinguish real items from sentinels.

### Humanize (human-like browser interactions)

`shared/browser.py` supports `humanize=True` on `browser.connect()`. This patches the Playwright page with CloakBrowser's humanize layer — Bezier-curve mouse movements, realistic click timing, per-character typing delays, and smooth scrolling. **All scripts that click, type, or interact with page elements should use `humanize=True`.**

Key rules when humanize is active:
- **Always use `page.click(selector)`**, never `page.query_selector(sel).click()`. ElementHandle objects bypass all humanize patches — mouse teleports, clicks fire instantly.
- **Use `page.type(selector, text)`** for typing, not manual char-by-char loops. Humanize handles per-character timing, mistype simulation, and thinking pauses.
- **Viewport must be set for CDP connections.** `page.viewport_size` returns `None` on CDP-connected pages. `browser.connect(humanize=True)` handles this automatically (sets 1920x1080).
- Humanize is a client-side Python patch (not a CloakBrowser server feature). `cloakserve` provides C++ stealth patches for CDP events; humanize adds behavioral realism on top.

### Action dispatch

Scripts can support multiple actions via the `action` field in stdin JSON. The API passes extra parameters in a `config` dict:
```json
{"action": "send", "state": {...}, "config": {"thread_id": "123", "message": "Hi"}}
```
Scripts dispatch in `main()`:
```python
def main(input_data: dict) -> dict:
    action = input_data.get("action", "default")
    config = input_data.get("config", {})
    if action == "send":
        return asyncio.run(send_message(config["thread_id"], config["message"]))
    # default: scrape
```
Document available actions and their expected `config` parameters in the package's SPEC.md.

### Error handling

Scripts use `shared.runner.run()` which provides a three-tier exception handling strategy. Scripts should only raise `ScriptError` subclasses (`HealableError`, `FatalError`) for known failure modes; the runner handles everything else:

1. **`ScriptError` (raised by scripts)** — Converted to structured JSON responses. Use `errors.selector_not_found()`, `errors.auth_required()`, etc. for known failure modes with diagnostic context.
2. **Transient errors (detected by runner)** — Unhandled exceptions matching network/infrastructure patterns (timeouts, DNS failures, connection refused, `ConnectionError` subclasses) are automatically classified as `fatal_error` with type `intermittent`. These retry on the next scheduled run without triggering healing.
3. **Unexpected errors (everything else)** — Unhandled exceptions that don't look transient become `fatal_error` with type `unexpected`. These log a full traceback.

**Key rules:**
- **Don't catch transient errors in scripts** — the runner handles `ConnectionError`, `TimeoutError`, DNS failures, etc. Catching and re-raising these just adds noise.
- **Wrap infrastructure calls at the source** — `shared/browser.py` converts raw `URLError` from CDP discovery into `ConnectionError` with a clear message. Follow this pattern: catch low-level exceptions at the boundary and re-raise as a standard Python exception type with actionable context.
- **Asyncio cleanup noise** — The runner suppresses `RuntimeError: Event loop is closed` from asyncio subprocess transport cleanup. This is harmless noise that would otherwise pollute stderr.
- **Include diagnostic context** in all `ScriptError` raises — URL, page title, page snippet, selector. This helps the healer diagnose without re-running.

## Local Development

### Setup

```bash
# Set up local repo (see local.example/ for template)
cp -r local.example local
cd local && git init && cd ..
# Edit local/config/ files with your values

# Start the engine
docker compose -f docker-compose.dev.yml up -d

# Start CloakBrowser containers (defined in your local repo)
docker compose -f local/compose.yml up -d

# Python venv for local testing
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/pip install pytest

# Generate n8n reference docs for workflow skill
python tooling/generate_n8n_docs.py
```

The n8n-scripts container runs the FastAPI server with local code volume-mounted. Same Python 3.12, same execution path as production. Code changes are reflected immediately — no rebuild needed.

### Running Tests

**Unit tests** (fast, local `.venv`, no browser needed):
```bash
.venv/bin/python -m pytest local/packages/<name>/tests/ -v
```

**Integration test via API** (production execution path, runs inside Docker container):
```bash
# Execute a package script
curl -s -X POST http://localhost:8000/packages/<name>/execute | python -m json.tool

# Execute with specific state (e.g., to simulate "already seen" items)
curl -s -X POST http://localhost:8000/packages/<name>/execute \
  -H 'Content-Type: application/json' \
  -d '{"action": "default"}' | python -m json.tool
```

**Direct script execution** (quick iteration, bypasses API server):
```bash
echo '{"state": {}}' | PYTHONPATH=. .venv/bin/python local/packages/<name>/scripts/main.py
```
Note: this uses local Python (may differ from container's 3.12) and skips the `server/runner.py` wrapping. Use the API for final validation.

### n8n Workflow Testing

To test the full n8n workflow locally:

```bash
# First-time setup: start n8n, create owner account at localhost:5678,
# activate Community Edition license (free), create API key at
# Settings → API → Add API Key, save to .env as N8N_API_KEY.
docker compose -f docker-compose.dev.yml --profile n8n up -d

# Set notification env vars in .env (n8n reads these via $env.VAR):
# TELEGRAM_CHAT_ID=123456789
# Then restart n8n: docker compose -f docker-compose.dev.yml --profile n8n up -d n8n-dev

# Validate workflow JSON (catches n8n gotchas)
python tooling/n8n_sync.py validate

# Sync all package workflows to local n8n (validates first)
python tooling/n8n_sync.py sync

# Sync a specific package (version name and description required)
python tooling/n8n_sync.py sync my_package -n "Version Name" -m "Description of changes"

# Export workflows from n8n back to local files (after UI edits)
python tooling/n8n_sync.py export

# Target production n8n (uses N8N_PROD_URL + N8N_PROD_API_KEY from .env)
# WARNING: sync deactivates workflows before updating — never use --no-publish on prod
python tooling/n8n_sync.py --prod sync my_package -n "Version Name" -m "Description"
python tooling/n8n_sync.py --prod export my_package
```

Then open `http://localhost:5678`, find the workflow, and click **Test workflow** in the UI. The n8n API doesn't support triggering executions programmatically — manual execution must go through the UI.

Workflows use `{{ $env.VAR }}` for notification config (chat IDs, device IDs) so values survive re-syncs. See `local/config/n8n_env.json` for the list of required/optional env vars and SPECS.md Section 8.4 for details.

### Other Useful Commands

```bash
curl http://localhost:8000/health                              # Health check
curl http://localhost:8000/packages/<name>/status               # Package state
docker compose -f docker-compose.dev.yml logs -f n8n-scripts   # Server logs (DEBUG+)
python tooling/n8n_sync.py setup-healer-table                   # Create healer_state data table (first time)
python tooling/n8n_sync.py reset-healing                       # Clear all healing state
python tooling/n8n_sync.py reset-healing my_package            # Clear healing state for one package
python tooling/n8n_sync.py reset-healing --attempts-only        # Clear only attempt counts
python tooling/n8n_sync.py setup-error-table                    # Create workflow_errors data table (first time)
python tooling/n8n_sync.py reset-errors                         # Clear all error notification state
python tooling/n8n_sync.py reset-errors "Workflow Name"         # Clear error state for one workflow
python tooling/inspect_execution.py <id>                         # Summarize an n8n execution (timeline + warnings)
python tooling/inspect_execution.py list [name_filter]           # List recent executions
python tooling/inspect_execution.py --prod <id>                  # Inspect prod execution
python tooling/inspect_execution.py --prod list [name_filter]    # List prod executions
```

### Development Loop

Investigate the target site → write script → save fixtures → test → run live via API → iterate. Diagnostic scripts go in `local/packages/<name>/tooling/`.

## Claude Code Skills

Skills follow the Anthropic skill format (SKILL.md + references/ + scripts/). Each lives in `.claude/skills/<name>/`.

- `create-package` — Orchestrate new package creation (spec, scripts, workflow, tests). Phased: Research → Plan → Implement → Test → Iterate.
- `create-scraper` — Write a web scraper following the script contract. Connects to CloakBrowser to investigate the page. Iterates until working.
- `create-workflow` — Generate n8n workflow JSON from the standard pattern, docs, and examples.
- `heal-package` — Diagnose and fix a broken script. Iterative investigation loop: examine page, hypothesize, fix, test, repeat.
- `debug-workflow` — Debug n8n workflows using execution data from the API. Fetch executions, trace node-by-node data flow, identify shape mismatches and routing failures.

All skills that modify scripts must follow the iterative principle: investigate before implementing, test after each change, iterate on failures, create diagnostic tooling when needed.

## Always Commit After Completing Work

After completing any modification to a package (new package, script fix, workflow edit, healing), always:
1. Validate and test the changes
2. Sync to n8n with version name and description if a workflow changed: `n8n_sync.py sync <pkg> -n "Name" -m "Description"`
3. Commit without asking — this is the expected final step, not optional

## Do Not Use Claude Code Memory

**All project conventions, feedback, and learned patterns belong in CLAUDE.md or the relevant SKILL.md files — never in Claude Code's personal or project memory system (`~/.claude/projects/.../memory/`).** The point of CLAUDE.md and SKILL.md is to collect project instructions and conventions in version-controlled, committed files that are reliably loaded in context. Memory files are personal, machine-local, and easy to lose or desync. If you learn something that should guide future behavior in this project, add it to CLAUDE.md (for project-wide conventions) or the relevant SKILL.md (for skill-specific guidance).
