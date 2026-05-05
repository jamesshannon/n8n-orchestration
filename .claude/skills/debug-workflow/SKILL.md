---
name: debug-workflow
description: Debug n8n workflows using execution data from the n8n API. Trace node-by-node data flow, identify shape mismatches, and diagnose routing failures. Use when a workflow produces unexpected results.
---

# Debug Workflow

Debug an n8n workflow by fetching execution data from the API and tracing data flow node-by-node to find where actual behavior diverges from expected behavior.

**Don't guess at the problem. Trace the data.**

## Input

You'll receive:
- **Execution ID** or **workflow name** — to identify which execution to analyze
- **Symptom** — what went wrong (e.g., "all items go to fallback", "notification text is empty", "state not committed")

## Prerequisites

- `N8N_API_KEY` and `N8N_URL` (defaults to `http://localhost:5678`) in `.env` or environment
- The workflow JSON in `packages/<name>/workflow.json` for comparing expressions with actual data

### Remote / Production Debugging

To debug workflows on the production n8n instance, add to `.env`:
```
N8N_PROD_URL=http://<prod-host>:5678
N8N_PROD_API_KEY=<prod-api-key>
```

Then use `--prod` with all tooling commands:
```bash
# Inspect executions
python tooling/inspect_execution.py --prod list
python tooling/inspect_execution.py --prod list my_package
python tooling/inspect_execution.py --prod <execution_id>

# Sync workflows to prod
python tooling/n8n_sync.py --prod sync <package> -n "Fix name" -m "Description"
python tooling/n8n_sync.py --prod export <package>
```

This fetches execution data from prod and saves raw JSON locally to `/tmp/exec_<id>.json` for analysis. All the same investigation steps apply — the only difference is where the data comes from.

**Note:** Docker logs (`docker compose logs`) are not available remotely. If you need script-level DEBUG logs from prod, use `ssh $NAS_HOST "docker logs $NAS_CONTAINER"` (see `.env` for `NAS_HOST` / `NAS_CONTAINER`).

When the symptom description doesn't specify local vs prod, ask which environment to debug.

## Investigation Process

### Step 1: Locate the Execution

If you have a workflow name but not an execution ID:

```bash
python tooling/inspect_execution.py list                # all workflows, 10 recent each
python tooling/inspect_execution.py list cleaner        # filter by workflow-name substring
```

The list shows **duration** for each execution. Use this to spot anomalies — a scrape that takes 13s vs dozens at ~1s is the interesting one. When the symptom is "missing notifications", scan for duration outliers rather than inspecting every execution.

Pick an execution that exhibits the symptom. Prefer ones with `status: success` that produced wrong results over ones that errored — silent logic bugs are harder to spot.

### Step 2: Get the Overview (summary + raw dump)

```bash
python tooling/inspect_execution.py <execution_id>
```

This prints in one screen:
- **Header** — status, mode, `lastNodeExecuted`, trigger node (and whether the run was a manual partial run from a non-trigger node — a common source of "why didn't node X run?" confusion).
- **Timeline table** — per-node status, execution time, output item count, truncated error.
- **Sub-workflow expansion** — when a node delegates to a sub-workflow (e.g., Execute Script), the tool automatically fetches the sub-execution and prints its **script logs**, **response data**, and **duration**. This is where the real diagnostic data lives for script-based workflows.
- **Warnings** — partial-run detection, nodes that succeeded with 0 output items, items whose `json` isn't an object (`array`/primitive — downstream `$json.*` breaks), last node isn't a terminal, nodes that never ran.
- **Raw JSON** is saved to `/tmp/exec_<id>.json` for deeper ad-hoc probing in later steps.

Read the warnings first — they often point straight at the root cause. Then skim the timeline for:
- **Nodes absent from runData** — the branch feeding them was not taken (expected for unselected switch branches, suspicious otherwise).
- **Switch/If nodes where output counts are wrong** — items going to unexpected outputs.
- **0-item outputs** on nodes that should produce data.

### Step 2b: Check Docker Logs (script-level issues)

If the sub-workflow expansion shows the script returning unexpected data (e.g., `new_threads: []` when messages exist), the bug is in the script, not the workflow. Check the server's docker logs for DEBUG-level detail that isn't returned to n8n:

```bash
# --- Local ---
# All recent script runs (runner logs include execution_id for correlation)
docker compose -f docker-compose.dev.yml logs n8n-scripts 2>&1 | grep my_package | tail -30

# Filter to a specific execution
docker compose -f docker-compose.dev.yml logs n8n-scripts 2>&1 | grep "exec=3793"

# Full DEBUG output (includes stdin payload size, raw stdout/stderr)
docker compose -f docker-compose.dev.yml logs n8n-scripts 2>&1 | grep -A5 "exec=3793"

# --- Production (via SSH) ---
ssh $NAS_HOST "docker logs $NAS_CONTAINER 2>&1 | grep my_package | tail -30"
ssh $NAS_HOST "docker logs $NAS_CONTAINER 2>&1 | grep 'exec=3793'"
```

The n8n-scripts server logs at DEBUG level to docker (stderr). Only INFO+ is returned to n8n in the `logs` array. When you need to see what the script received as input, raw output, or transient errors that were retried, docker logs are the source of truth.

### Step 3: Examine Data Shapes at the Failure Point

For script-based workflows, `inspect` already shows the sub-workflow's script logs and response inline. If the script response looks wrong, the bug is in the script — skip to reading the script code.

For workflow routing issues, inspect the node's input data (the previous node's output) using the raw dump from Step 2:

```bash
python3 -c "
import json
data = json.load(open('/tmp/exec_<id>.json'))
run = data['data']['resultData']['runData']

# Show output of a specific node
node = run['<NodeName>'][0]
main = node.get('data', {}).get('main', [])
for idx, output in enumerate(main):
    print(f'Output {idx}: {len(output)} items')
    for item in output[:3]:
        print(json.dumps(item.get('json', {}), indent=2)[:500])
"
```

For sub-workflow details, the raw JSON is also saved to `/tmp/exec_<sub_id>.json`.

For Switch/If nodes, each output index corresponds to a branch. Check which output(s) received items and compare with what you expected.

### Step 4: Compare Expressions with Actual Data

Load the workflow JSON and find the node's parameter expressions:

```bash
# For switch nodes, extract the leftValue expressions
python3 -c "
import json
wf = json.load(open('packages/<name>/workflow.json'))
for node in wf['nodes']:
    if node['name'] == '<SwitchNodeName>':
        for rule in node['parameters']['rules']['values']:
            for cond in rule['conditions']['conditions']:
                print(f'Checks: {cond[\"leftValue\"]} == {cond[\"rightValue\"]}')
"
```

Compare the expression path (e.g., `$json.classification`) with the actual data structure from Step 3 (e.g., `{ "output": { "classification": "..." } }`). The mismatch is usually the root cause.

### Step 5: Search for the Same Mismatch Everywhere

Once you've identified a path error, search the entire workflow for all occurrences:

```bash
grep -n 'json\.classification' packages/<name>/workflow.json
```

Check all Code node `jsCode` fields, expression fields (`={{ ... }}`), and HTTP request bodies. Fix them all — partial fixes lead to different nodes failing on the same data shape issue.

## Known Gotchas

- **Sub-workflow indirection**: When debugging Execute Script failures, the parent workflow's Execute Script node just shows the final JSON response. The actual script logs, duration, and response breakdown are in the **sub-execution** (automatically expanded by `inspect_execution.py`). If you need the raw sub-exec data, it's saved to `/tmp/exec_<sub_id>.json`. The sub-exec ID is in the parent node's `metadata.subExecution.executionId`.

- **"All executions look the same" trap**: When a workflow runs on a schedule and the symptom is *missing* notifications, most executions will show `success` with identical node paths. Use `list` output duration to spot outliers (e.g., 13s vs 1s = actually scraped something). Don't inspect executions sequentially — scan for anomalies first.

- **Script-level issues masquerade as workflow issues**: If the script returns `new_threads: []`, the workflow correctly takes the "no action" branch. The bug is in the scraper (stale page, wrong selectors, state logic), not the workflow routing. Check the sub-workflow's script logs for clues before examining workflow expressions.

- **Structured Output Parser wrapping**: The `chainLlm` node with a Structured Output Parser *always* outputs `{ output: { ...fields } }`, not `{ ...fields }` directly. This is the most common source of switch routing failures. Fix with a flatten Code node between the LLM chain and the switch.

- **Code node `$()` references**: `$('NodeName').item.json` breaks silently if the referenced node is renamed. The expression evaluates to `undefined` with no error.

- **Switch fallback behavior**: `fallbackOutput: "extra"` routes unmatched items to an extra output (last index). `fallbackOutput: "none"` drops them silently — items vanish with no error.

- **Missing nodes in runData**: If a node doesn't appear in `runData` at all, it never executed. The branch feeding it was not taken. This is expected for switch branches that didn't match.

- **Sub-workflow output structure**: `executeWorkflow` results come back with the sub-workflow's output shape. Check the sub-workflow's return node to understand the data structure.

- **Expression type mismatches**: Switch conditions with `typeValidation: "strict"` will fail if types don't match (e.g., comparing string `"true"` with boolean `true`). Check the operator type in the condition.

## Resolution Patterns

### Flatten node (preferred for structural mismatches)

Insert a Code node to unwrap/reshape data. Best when the mismatch affects many downstream nodes or is a known pattern (like Structured Output Parser wrapping):

```javascript
// Flatten LLM Output — unwrap Structured Output Parser wrapper
const llmOutput = $json.output || $json;
const thread = $('Format Prompt').item.json.thread;

return [{ json: { ...llmOutput, thread } }];
```

### Path correction (for isolated mismatches)

Update individual expressions to use the correct path. Best when only 1-2 references are wrong and adding a node would be overkill.

## After Fixing

Once you've edited the workflow JSON:

1. **Validate** — catch structural issues before syncing:
   ```bash
   python tooling/n8n_sync.py validate
   ```

2. **Sync** — deploy the fix to n8n:
   ```bash
   python tooling/n8n_sync.py sync <package_name> -n "Fix description" -m "Details of what changed"
   ```

3. **Test in n8n UI** — trigger the workflow and verify the fix. The n8n API doesn't support triggering executions programmatically — open `http://localhost:5678` and click **Test workflow** (runs the full chain from triggers).

   Do **not** ask the user to click "Execute Node" on an intermediate node — that produces a manual partial run that stops at that node, and `inspect_execution.py` will flag it as such.

4. **Re-inspect the new execution** — run `python tooling/inspect_execution.py <new_id>` and confirm the warnings and timeline match expectations.

5. **Commit** — after confirming the fix works, commit without asking. This is the expected final step.

## Example: Structured Output Parser Routing Failure

**Symptom**: All LLM classifications route to fallback, Telegram shows "unclassified".

**Investigation**:
1. Fetched execution with `includeData=true`
2. Built timeline — all nodes showed `success`, but Route Classification sent items to output 4 (fallback)
3. Examined Classify Thread output: `{ "output": { "classification": "needs_reaction", ... } }`
4. Examined Route Classification conditions: `$json.classification == "urgent"` etc.
5. Root cause: `$json.classification` is `undefined` because the data is at `$json.output.classification`

**Fix**: Inserted a "Flatten LLM Output" Code node between Classify Thread and Route Classification to spread `$json.output` to the top level. Single point of change — all downstream Format nodes and switch conditions work unchanged.
