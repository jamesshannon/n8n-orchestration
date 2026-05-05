---
name: create-workflow
description: Generate n8n workflow JSON for a package using the standard pattern, reference docs, and examples. Use when creating or updating a package's workflow.json.
---

# Create Workflow

Generate an n8n workflow JSON file for a package. The workflow follows the standard pattern from SPECS.md Section 4.1 and is customized based on the package's SPEC.md.

## Prerequisites

Read the package's `SPEC.md` to understand:
- Trigger type and schedule
- Script actions to call
- Notification rules (severity → channel)
- State schema

Also read the reference docs in this skill's `references/` directory for n8n workflow JSON format documentation and examples. See the "n8n Reference Docs" section below for how to use them.

## Standard Workflow Pattern (scraper packages)

Every **scraper** package workflow follows this structure:

```
[Trigger] → [Execute Script sub-workflow] → [Evaluate output] → [Branch: action needed?]
                                                                   ├── yes → [Notify] → [Commit State]
                                                                   └── no → [Commit State]
```

Error handling (healing, fatal errors, intermittent errors) is encapsulated in the shared "Execute Script" sub-workflow. Package workflows only see successful script results.

## Workflow-only Packages

Some packages have no Python script — all logic lives in the n8n workflow itself. These skip the Execute Script sub-workflow entirely and do their own work in Code nodes, sub-workflow calls, and integration nodes (HomeAssistant, etc.).

The state commit contract still applies: stage state via `POST http://n8n-scripts:8000/packages/<name>/state/stage` and commit via `POST .../state/commit/{{ $execution.id }}` as the final node on every success path. See `local.example/` for the expected structure.

Workflow-only packages are not healable — bugs are fixed by editing `workflow.json` and re-syncing. The `create-package` skill has a decision rubric for which type to use.

## Workflow Nodes

### Trigger Node
Configure based on package SPEC.md:
- **Cron**: Schedule trigger with the specified interval
- **Webhook**: Webhook trigger with appropriate path
- **Manual**: Manual trigger for on-demand execution

### Execute Script Node
`executeWorkflow` node calling the shared Execute Script sub-workflow:
- **workflowId**: `%%SUBWORKFLOW:Execute Script%%` (resolved at sync time)
- **workflowInputs**: `package_name`, `action`, and `execution_id` (always pass `={{ $execution.id }}` so the script can stage state under the correct token)
- Returns `script_response` data on success; stops flow silently on errors

The sub-workflow handles: execution → status branching → healing (with re-execution) → fatal error notification → intermittent logging. Package workflows never deal with error paths.

### Evaluation Node
Code node or AI Agent node that:
- Receives the script's `data` from `$json`
- Evaluates whether action is needed
- Returns: `{ "action_needed": true/false, "severity": "info|urgent", "summary": "..." }`
- Note: state is staged out-of-band by the script (not threaded through nodes), so the evaluation node does not need to forward `proposed_state`

### Notification Nodes
Based on severity from evaluation and package notification rules:
- **urgent** → Pushbullet notification (reserved for "wake me up" scenarios)
- **info** → Telegram message
- Use the Notification Router sub-workflow or direct Telegram node

### State Commit Node
HTTP Request node — **always the last node on every path after evaluation**:
- **URL**: `=http://n8n-scripts:8000/packages/{{PACKAGE_NAME}}/state/commit/{{ $execution.id }}` (note the leading `=` for an n8n expression)
- **Method**: POST
- **No body** — the script already staged the new state to `pending.json` keyed by `$execution.id`. The server promotes pending → state only if the URL token matches.

## Generating the JSON

1. Read the base workflow template from `templates/workflow_base.json`
2. Read existing package workflows in `local/packages/` for reference
3. Customize nodes for the specific package:
   - Set the trigger configuration
   - Set the package name in Execute Script inputs and Commit State URL
   - Write the evaluation logic
   - Configure notification channels per SPEC.md rules
4. Assign unique node IDs and set up connections
5. Write to `packages/<name>/workflow.json`
6. Validate with `python tooling/validate_workflows.py <package_name>`

## Workflow JSON Structure

n8n workflow JSON has this top-level structure:
```json
{
  "name": "Package Name",
  "nodes": [...],
  "connections": {...},
  "settings": {
    "executionOrder": "v1"
  },
  "active": false
}
```

Each node has:
```json
{
  "id": "unique-uuid",
  "name": "Human readable name",
  "type": "n8n-nodes-base.httpRequest",
  "position": [x, y],
  "parameters": {...},
  "typeVersion": 1
}
```

Connections map output node names to input node names:
```json
{
  "Source Node Name": {
    "main": [[{"node": "Target Node Name", "type": "main", "index": 0}]]
  }
}
```

## n8n Reference Docs

Generated n8n documentation lives in `references/n8n_docs/`. Use `references/n8n_docs/index.json` to search for relevant docs by keyword, node name, or category before reading individual files.

The index contains metadata (title, description, keywords, headings, doc_type, node_name) for ~1,050 documents organized into: `integrations/`, `flow-logic/`, `code/`, `data/`, `api/`, `credentials/`, `workflows/`.

**Lookup workflow**: search index.json for matching keywords/node names → read the specific .md file → apply to workflow JSON.

To regenerate (developer-run, not agent-run): `python tooling/generate_n8n_docs.py`

## Data Tables

When a workflow needs persistent storage (e.g., suggestion tracking, audit logs), use n8n Data Tables:

1. Create a `datatable.json` in the package directory with the table schema (see `workflow-pattern.md` for format)
2. Reference the table in workflow nodes with `%%DATATABLE:table_name%%` — resolved at sync time
3. Tables are auto-created during `n8n_sync.py sync` or manually via `n8n_sync.py sync-tables`

Data Table nodes (`n8n-nodes-base.dataTable`) don't need credentials. See `workflow-pattern.md` for Insert, Get, and Update node JSON examples.

## Validation

After generating the workflow JSON:
1. Verify it's valid JSON
2. Check all node connections are consistent (no dangling references)
3. Verify the standard pattern is complete (trigger → execute → branch → all paths)
4. State commit is the last node on every success path

## Integration Preferences

Prefer n8n's dedicated integration nodes over generic HTTP Request for any service n8n already supports. The dedicated node uses a typed credential (so auth lives in one place) and has parameters validated by the UI.

- **Home Assistant** → `n8n-nodes-base.homeAssistant` with credential `homeAssistantApi`. Operations include `state` (get/set), `service` (call a domain service), `event`, `template`, `config`, `log`. Do NOT use HTTP Request with bearer auth unless HA explicitly cannot satisfy the need.
  - **Service call attributes format**: use `serviceAttributes.attributes[]` at the top level of `parameters`. Do NOT use the nested `additionalFields.serviceAttributes.attributesValues[]` form — it is silently ignored by n8n.
    ```json
    "parameters": {
      "resource": "service",
      "operation": "call",
      "domain": "climate",
      "service": "turn_off",
      "serviceAttributes": {
        "attributes": [
          { "name": "entity_id", "value": "={{ $json.entity_id }}" }
        ]
      }
    }
    ```
  - **State get format**: `"resource": "state"`, `"entityId": "<entity>"` — returns the full HA state object with `attributes.current_temperature`, etc.
  - **HA REST endpoints not exposed by the dedicated node** (e.g. `/api/history/period/`): use the HTTP Request node with **generic Bearer Auth**, NOT `predefinedCredentialType: homeAssistantApi`. The HA credential only authenticates the dedicated HA node — n8n does not expose it as a predefined HTTP Request credential type, and using it silently errors with "Credentials for 'Home Assistant API' are not set". The user must create a generic **Bearer Auth** credential (e.g. "Home Assistant Bearer") with the HA long-lived token. The HTTP Request node uses `authentication: "genericCredentialType"`, `genericAuthType: "httpBearerAuth"`, and `credentials: { "httpBearerAuth": { "name": "<cred name>" } }`. The validator catches the wrong form.
- **Telegram** → `n8n-nodes-base.telegram`, never raw HTTP.
- **Pushover** → `n8n-nodes-base.pushover`.

When you don't know a dedicated node's exact parameter schema, **do not guess**. Either:
1. Find an existing node of the same type in a local n8n workflow via the API and copy its shape, or
2. Ask the user to build one node in the n8n UI, then fetch it back. One-time cost; the shape then becomes a reusable template.

For credentials in workflow JSON, set only `"name": "<credential name>"` — the sync tool fills in the ID at upload time.

**Credential activation gotcha:** When a workflow uses a credential type for the first time (e.g., `n8nApi`), the sync tool correctly sets the credential ID on each node, but n8n may still refuse to activate/publish the workflow with "Credential not configured" errors. This happens because n8n tracks credential bindings at the workflow level (`usedCredentials`), and this field only gets populated when the workflow is saved through the UI editor. **Workaround:** After syncing a workflow with a new credential type, the user must open the workflow in the n8n UI, make any change (e.g., drag a node), and save. After that, the workflow can be activated normally. This is a one-time step per credential type per workflow.

## Fan-out / Fan-in Patterns

When a Code node emits multiple items (e.g. one per calendar, one per entity) and you want the sub-workflow to run once per item, **you must set `mode: "each"` on the `executeWorkflow` node**. The node defaults to `mode: "once"` (Run once with all items), which silently collapses all inputs into a single sub-execution — only the first item is seen by the sub-workflow unless it iterates `$input.all()` itself. With `mode: "each"`, n8n runs the sub-workflow once per item and preserves item pairing. To retrieve the originating input item from a downstream Code node, use `$('Source Node').itemMatching($itemIndex)` — this reads the paired item via n8n's built-in lineage tracking. Do not rely on positional indexing across sub-workflow boundaries unless you have verified pairing is preserved.

For aggregation (many items → one), use `$input.all()` in a Code node. For fan-in after an `IF` branch, use a `Merge` node with `mode: "append"`. To make a node run exactly once regardless of input item count (e.g. final state commit), set `"executeOnce": true` on the node.

## Rules

- **State commit is always last** on success paths — nothing should follow it.
- **n8n handles all logic** — LLM evaluation, branching, notifications, healing decisions. The script only does deterministic work.
- **Use sub-workflows** for healing decision and notification routing when available.
- **Error paths use Stop and Error nodes** (`n8n-nodes-base.stopAndError`) — errors bubble up to the parent workflow, marking the execution as failed. Do NOT use `noOp` nodes as terminal nodes — they pass input data through to the parent, causing unexpected behavior.
- **Package workflows only handle success** — the Execute Script sub-workflow handles all error paths (healing, fatal notification, intermittent logging). Package workflows only see successful `script_response` data.
- **Match the package SPEC.md** — trigger, notifications, and evaluation criteria come from the spec.
- **Validate with `python tooling/validate_workflows.py`** — catches structural issues before syncing. Also runs automatically as part of `n8n_sync.py`.
- **Sync with `python tooling/n8n_sync.py sync <package> -n "Version Name" -m "Description of changes"`** — validates, auto-resolves credentials and sub-workflow references, then publishes with a version name and description. The `-n` and `-m` flags are required when syncing a single package. Always commit after a successful sync.
- **After syncing a new or significantly changed workflow**, tell the user they can open it in the n8n UI and use "Tidy up workflow" (node context menu) to auto-arrange node positions. If they do, export the tidied layout back with `python tooling/n8n_sync.py export` and commit the updated workflow JSON.
- **Use `"credentials": {}`** in workflow JSON — the sync tool fills in IDs at upload time.
- **Disable Telegram attribution** — all Telegram send-message nodes must include `"appendAttribution": false` in `additionalFields` to suppress the automatic "sent with n8n" footer.
- **Use `{{ $env.VAR }}` for notification config** (chat IDs, device IDs) — not hardcoded values. See SPECS.md Section 8.4.
- **Switch condition format** — use v1 options with `combinator` as sibling, `typeValidation: "strict"`, and UUID `id` on each condition. Copy from `workflow_base.json` or existing workflows. The validator catches format issues.
