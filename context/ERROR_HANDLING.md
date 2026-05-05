# Error Handling & Notifications

## Current State

Error handling spans three layers: scripts, the Execute Script subworkflow, and the Global Error Handler.

**Scripts** (`shared/runner.py`) classify errors into three buckets: `healable_error` (broken selectors etc.), `fatal_error`, and `intermittent` (transient network issues auto-detected by the runner). Scripts return structured JSON; they never send notifications directly.

**Execute Script** (`templates/subworkflows/execute_script.json`) routes by status. Success returns data to the parent. Healable errors go through the Healing Decision subworkflow (persistence check, attempt throttling via `healer_state` data table). Fatal and intermittent errors bubble up via `Stop and Error` nodes — Execute Script does **not** send error notifications itself. Healing-status notifications (heal started, healed, exhausted) are sent by Healing Decision via the Notification Router, since those are informational rather than error alerts.

**Global Error Handler** (`templates/error_workflow.json`) is the single source of error notifications. Every workflow and subworkflow sets `errorWorkflow` to this workflow. It deduplicates using the `workflow_errors` data table — same `error_message` within 2 hours is suppressed. This handles both sub/parent duplicate alerts (same error fires twice in seconds) and repeated failure spam (same error every 15 minutes). Data table nodes use `onError: continueRegularOutput` for graceful degradation.

**Retry Failed Workflows** (`templates/retry_failed_workflows.json`) runs every 30 minutes, finds failed workflows that haven't recovered on their own (no success since the failure), and re-executes them via an Execute Workflow node with a dynamic workflow ID. Filters to last 6 hours, excludes itself, the error handler, and subworkflows (detected by `executeWorkflowTrigger` node type). This uses the Execute Workflow node as a workaround because the n8n public API (as of v2.12.3) does not support triggering workflow execution — `POST /api/v1/workflows/{id}/execute` is not yet available. PR #20234 adds this endpoint but hasn't shipped in our version.

**Data tables:**
- `healer_state` — tracks healing persistence and attempts per package. Setup: `n8n_sync.py setup-healer-table`.
- `workflow_errors` — tracks error notification history for dedup/throttle. Setup: `n8n_sync.py setup-error-table`.

## Goals & Principles

- **Single notification source.** The error workflow handles all error notifications. Subworkflows and scripts never notify about errors directly. Informational notifications (healing status) are separate.
- **Errors never go unnoticed.** Every workflow and subworkflow has `errorWorkflow` set. The retry workflow catches failures that don't self-recover.
- **No spam.** Same error = one notification per 2-hour window. Healing only triggers after 60 minutes of persistence, max 3 attempts per 24 hours.
- **Scripts never fail silently.** Unexpected states are healable errors with diagnostic context. Transient errors are auto-classified by the runner.
- **n8n handles logic.** Error routing, healing decisions, notification routing, and retry logic live in workflows, not in scripts.

## Active Concerns

- **n8n credential activation quirk.** Credentials set via API require a manual UI save before the workflow can be activated. Documented in create-workflow SKILL.md. Affects any new workflow that introduces a credential type for the first time.
- **Error message as dedup key.** If the same root error produces slightly different messages (e.g., with timestamps or dynamic content), dedup won't catch it. Watch for this in practice.
- **Retry workflow runs the full parent workflow.** If a parent workflow is expensive (e.g., long scrape + LLM eval), the retry re-runs everything. For the current workloads this is fine, but could matter for expensive workflows.

## Open Items

- **Switch retry workflow to public API.** The retry workflow currently uses an Execute Workflow node as a workaround because the public API lacks a workflow execution endpoint. When `POST /api/v1/workflows/{id}/execute` becomes available (PR #20234), switch to that — it's cleaner (uses API key auth, no sub-workflow indirection) and avoids the credential activation quirk.
- **Monitor dedup in practice.** Confirm that sub/parent duplicates are actually suppressed (same error message within seconds). If error messages differ slightly between sub and parent, may need to hash or truncate.
- **Stale `workflow_errors` rows.** No cleanup mechanism yet. Old rows accumulate. Could add a cleanup step to the retry workflow or a periodic purge command.
- **Pushbullet notifications.** The Notification Router has placeholder `noOp` nodes for `urgent` and `healer_failed` severity. Not yet implemented.

## Considerations for New Changes

- Any new workflow or subworkflow must include `"errorWorkflow": "%%ERROR_WORKFLOW%%"` in settings.
- Error paths in subworkflows must use `Stop and Error` nodes, never `noOp`. The error workflow handles notification.
- Don't add direct error notifications in Execute Script or other subworkflows — let the error workflow handle it.
- If adding a new credential type to a workflow, warn the user about the one-time UI save requirement for activation.
- When adding new shared/template workflows to `templates/`, update `n8n_sync.py` to include them in sync, export, validate, and publish.
