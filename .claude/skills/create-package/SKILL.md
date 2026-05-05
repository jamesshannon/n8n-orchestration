---
name: create-package
description: Create a new n8n workflow package — spec, scripts, workflow, and tests. Use when the user wants to add a new automation package.
---

# Create Package

Orchestrate the creation of a new package in `packages/<name>/`. This skill coordinates the full process from requirements gathering through working implementation.

## Package Types

There are two first-class package shapes (see SPECS.md §1.1). Decide which one applies **before** entering the research phase, because it changes everything downstream — files created, skills delegated to, testing approach, whether healing applies.

- **Scraper package** — includes a `scripts/main.py` that talks to a hostile web site via CloakBrowser. Ships with fixtures, tests, and healing support. Use when the data source is a website that doesn't have a stable API.
- **Workflow-only package** — no scripts. The n8n workflow does everything via HTTP Request / Code / sub-workflow nodes. Use when the data sources are well-behaved APIs or services (Home Assistant REST, iCal feeds, public APIs, webhooks). No healing, no fixtures, no Python.

A package is a good fit for **workflow-only** if *all* of these hold:
- Every data source is a stable API (not a scrape-target web UI)
- No DOM selectors, no login flow, no CloakBrowser
- Any per-run logic fits comfortably in n8n Code nodes or expressions

If any of those fail, it's a scraper package. When genuinely unsure, ask the user.

## Phases

### Phase 1: Research

Interview the user to understand:
- **What** the package does (plain English purpose)
- **Package type** — scraper or workflow-only (see above). Confirm with the user if not obvious.
- **Trigger** — how often / what event starts it (cron, webhook, manual)
- **Data source** — URL(s) / API endpoints, auth method. For scraper packages, which browser profile.
- **What data to extract or produce**, and how to detect "new" vs "seen" items (if relevant)
- **State schema** — what to track between runs (e.g., `last_seen` timestamps, `last_ran_today` flags). Many workflow-only packages need dedup-by-day state.
- **Output / effects** — for scrapers, the success response shape. For workflow-only, what external effects the workflow has (HA service calls, notifications, etc.).
- **Notifications** — severity-to-channel mapping (urgent → Pushover, info → Telegram)
- **Actions (scraper packages)** — does the script need multiple actions beyond the default scrape? For each action: what triggers it, what `config` parameters, what does it return?
- **Healable errors (scraper packages)** — what can go wrong that the healer should fix

Don't ask all questions at once. Start with "what does it do?" and follow up based on answers.

### Phase 2: Plan

Before writing any code, present a concise plan:
1. Package name (snake_case — underscores, not hyphens, so the directory is a valid Python identifier)
2. Package type (scraper or workflow-only)
3. **Scraper packages**: summary of script actions (default scrape + any write actions like send/react) with their `config` parameters; browser profile name (domain-based, e.g., `example_com`)
4. **Workflow-only packages**: narrative of what the workflow does on each run, plus any Code nodes and their purpose
5. State schema — what state is staged, and how (`state.stage()` from Python for scraper, `POST /state/stage` from n8n for workflow-only). Omit if the package holds no state.
6. Workflow structure (which nodes, trigger config, how write actions are triggered)
7. Notification rules

Get user confirmation before proceeding.

### Phase 3: Implement

Create the package directory and files in order:

1. **SPEC.md** — Follow the format in SPECS.md Section 1.2. This is the source of truth for the package. Include the `Package Type` section. Omit scraper-only sections for workflow-only packages.

2. **Scripts** *(scraper packages only)* — Delegate to the `create-scraper` skill by telling the user you're switching to scraper creation mode. The scraper skill handles the iterative investigation-and-test loop. Skip this step entirely for workflow-only packages.

3. **Workflow** — Delegate to the `create-workflow` skill for n8n workflow JSON generation. For workflow-only packages, the workflow contains all the logic — call out explicitly that this package has no execute step and any state reads/writes must go through `GET /packages/{name}/state` and `POST /packages/{name}/state/stage` (followed by the existing `POST /packages/{name}/state/commit/{{ $execution.id }}` at the end).

4. **requirements.txt** *(scraper packages only)* — Only if the package needs dependencies beyond the framework's base requirements.

### Phase 4: Test & Iterate

**Scraper packages:**
- Run tests to verify scripts work against fixtures
- Run the script against the live site via CloakBrowser
- Verify the workflow JSON is valid
- Iterate on any failures

**Workflow-only packages:**
- Run `python tooling/n8n_sync.py validate` to structurally validate the workflow JSON
- Sync to local n8n and manually test via the UI against real external services
- Verify state round-trip: `GET /state` → make decision → `POST /state/stage` → `POST /state/commit/{id}` — then `GET /state` again to confirm
- Iterate on any failures

### Phase 5: Sync & Commit

After all tests pass and the live run succeeds:
1. Sync the workflow to n8n with version name and description:
   `python tooling/n8n_sync.py sync <name> -n "Initial release" -m "Description of package"`
2. Stage all package files (`packages/<name>/`)
3. Commit message format: `Add <package-name> package to <brief purpose>`
4. Always sync and commit without asking — this is the expected final step of package creation.

## Package Directory Structure

**Scraper package:**
```
packages/<name>/
├── SPEC.md
├── workflow.json
├── scripts/
│   └── main.py
├── tests/
│   └── test_main.py
├── fixtures/          # Saved real page data for tests
├── tooling/           # Diagnostic scripts
└── requirements.txt   # Optional
```

**Workflow-only package:**
```
packages/<name>/
├── SPEC.md
├── workflow.json
└── state/             # Created on first run; gitignored
```

No `scripts/`, `tests/`, `fixtures/`, or `requirements.txt`. Any diagnostic scratch work still goes in `tooling/` if needed.

## Key Rules

- **SPEC.md is always created first** — it defines everything else.
- **Two package types** — scraper (has `scripts/`) and workflow-only (no `scripts/`). Pick the right one up front.
- **Scripts handle only deterministic work** — scraping, data extraction, state comparison. LLM evaluation, decisions, notifications, and healing decisions belong in the n8n workflow. This applies to both package types: the workflow is always where logic lives.
- **Deferred state (token-based)** — all committed state goes through stage → commit with the n8n `execution_id` as a token. See SPECS.md §1.5.
  - Scraper packages stage via `state.stage(input_data, new_state)` inside `main.py`.
  - Workflow-only packages stage via `POST /packages/{name}/state/stage` with `{"execution_id": "{{ $execution.id }}", "state": { ... }}`, and read current state via `GET /packages/{name}/state`.
  - Both types promote via `POST /packages/{name}/state/commit/{{ $execution.id }}` at the end of a successful workflow.
  - Nothing ever writes `state.json` directly.
- **Never fail silently** — for scraper packages, unexpectedly empty results are a healable error. Workflow-only packages don't heal — route unexpected conditions to the urgent notification channel and let a human investigate.
- **Check existing packages** for similar patterns before writing new code.
- **Shared library (`shared/`)** is only used by scraper packages (browser connection, response building, error types, state helpers).
- **Use `shared.runner.run()`** *(scraper packages)* — scripts define a `main(input_data) -> dict` and call `run(main)` in `__main__`. Tests call `main()` directly.
- **Use `.venv`** — required for running scripts and tests (scraper packages). Workflow-only packages don't need it at all.
- **Always sync and commit** — sync the workflow to n8n with `-n` and `-m` flags, then commit. Don't ask. Applies to both package types.
