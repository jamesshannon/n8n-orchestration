# n8n-scripts

A framework for building self-healing n8n workflow packages using Claude Code.

## What This Is

A development environment where you describe an automation task to Claude Code and it builds a complete **package**: a spec, an n8n workflow definition, likely accompanied by Python script(s) (often a web scraper) and tests. Packages run via Docker, orchestrated by n8n on cron schedules.

When a script encounters an expected-but-broken state (e.g., a CSS selector changed on the target site), it returns a structured **healable error** instead of silently failing. n8n detects this and triggers a healing workflow that uses Claude Code to read the package spec, understand what broke, fix the script, run tests, and commit — all without human intervention.

## Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│  Docker Host                                                     │
│                                                                  │
│  ┌──────────┐    ┌────────────────┐    ┌───────────────────────┐ │
│  │   n8n    │───▶│  n8n-scripts   │───▶│     CloakBrowser      │ │
│  │          │    │                │    │                       │ │
│  │ workflows│    │ FastAPI :8000  │    │ cloakserve CDP :9222  │ │
│  │ API :5678│◀───│ local/packages │    │ x11vnc VNC :5900      │ │
│  │          │    │ healer (claude)│    │ profiles volume       │ │
│  └──────────┘    └────────────────┘    └───────────────────────┘ │
└──────────────────────────────────────────────────────────────────┘

┌─────────────────────────────┐
│  Local Development Machine  │
│                             │
│  claude code (interactive)  │
│  create/edit packages       │
│  git push → deploy          │
└─────────────────────────────┘
```

### Repo Layout

This repo is the **engine** — the framework you install and don't edit. User-specific content (packages, config, browser definitions) lives in a separate **local repo**, wired via `N8N_SCRIPTS_LOCAL` env var (defaults to `./local`).

```
n8n-scripts/           # Engine (public, this repo)
  shared/              # Framework Python modules
  server/              # FastAPI server
  healer/              # Self-healing system
  tooling/             # Dev tools (sync, validate, inspect)
  templates/           # Workflow templates + framework sub-workflows
  docker/              # CloakBrowser Dockerfile
  local.example/       # Skeleton for your local repo

local/                 # Your local repo (private, separate git repo)
  packages/            # All packages live here
  config/              # browsers.json, n8n_env.json, settings.json
  compose.yml          # CloakBrowser container definitions
```

See `local.example/` for setup instructions.

### Containers

| Container | Base | Purpose |
|---|---|---|
| **n8n** | `n8nio/n8n` | Workflow orchestration, cron scheduling, API on :5678 |
| **n8n-scripts** | Python 3.12 + Claude Code | FastAPI server, package scripts, healer |
| **cloakbrowser-\*** | `cloakhq/cloakbrowser` + x11vnc | Per-site anti-detection Chromium with persistent Chrome profile |

### Data Flow

1. **n8n** fires a workflow (cron, webhook, or manual)
2. Workflow calls `POST http://n8n-scripts:8000/packages/{name}/execute` (with optional `action` param)
3. Script connects to **CloakBrowser** via CDP for web scraping (if needed)
4. Script returns structured JSON (data, or an error) and stages new state to `state/pending.json` keyed by the workflow's `execution_id`
5. n8n workflow evaluates output (often via LLM node), sends notifications
6. On success, n8n calls `POST /packages/{name}/state/commit/{{ $execution.id }}` to promote the staged pending state
7. On persistent healable error (60+ min), n8n calls `POST /packages/{name}/heal`
8. Healer (Claude Code) reads the spec, fixes the script, saves new fixtures, runs tests, commits to a fix branch, auto-merges if tests pass

### Self-Healing

Scripts don't just crash — they detect broken states and report them with diagnostic context (page snippets, URLs, expected vs. actual). n8n waits to distinguish intermittent errors from persistent ones, then triggers Claude Code to fix the script using the package's SPEC.md as context. The healer commits to a fix branch and auto-merges if tests pass.

### Browser Authentication

Site credentials live in Chrome's persistent profile (`--user-data-dir`), not in code or config. Each site has its own CloakBrowser container with a persistent page always open. To log into a new site:
1. VNC into the site's CloakBrowser container (check `local/config/browsers.json` for the VNC port)
2. Log in on the existing page — it stays open between runs
3. Chrome persists the session automatically (cookies, IndexedDB, cache, service workers)

Scripts detect login pages and return `auth_required` (fatal error) which notifies you to VNC in.

## Package Structure

Each package is a self-contained directory under `local/packages/`:

```
local/packages/my_scraper/
├── SPEC.md              # What this package does, for humans and the healer
├── workflow.json        # n8n workflow definition (version controlled)
├── scripts/
│   └── main.py
├── tests/
│   └── test_main.py
├── fixtures/            # Real page data saved during development
│   └── page_v1.html
└── state/               # Runtime state (gitignored)
    └── state.json
```

Scripts are optional — some packages may be pure n8n workflows with no custom scripts.

## Development

### Local Setup

```bash
# Start n8n and n8n-scripts (CloakBrowser containers are in local/compose.yml)
docker compose -f docker-compose.dev.yml up -d

# Start CloakBrowser containers
docker compose -f local/compose.yml up -d
```

CloakBrowser containers must run locally — most development time is spent iterating on scrapers. The local n8n instance is optional but useful for validating generated workflow JSON (use `--profile n8n`).

### Creating Packages

Package creation is conversational. Describe what you want to Claude Code and it builds the spec, scripts, workflow, and tests iteratively using separate skills for scraper creation, workflow generation, and healing.

The development loop is iterative: investigate the target site via CloakBrowser → write script → save fixtures → test → run against live site → iterate. Claude creates diagnostic scripts in `local/packages/<name>/tooling/` when needed for debugging.

### Execute Endpoint

n8n calls scripts via the FastAPI server:
```
POST /packages/{name}/execute
Body: {"action": "default", "config": {...}}
```

If `action` is omitted, the script's default action runs. Available actions are documented in each package's SPEC.md.

## Deployment

The engine is baked into the Docker image. Your local repo is mounted at `/app/local` (or cloned from a bare repo for NAS deployments). The sync script pushes updated `workflow.json` files to n8n via its REST API.
