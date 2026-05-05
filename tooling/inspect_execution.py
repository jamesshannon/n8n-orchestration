"""Summarize an n8n execution for workflow debugging.

Fetches an execution by ID, prints a one-screen overview (metadata,
node timeline, warnings), and saves the raw JSON to
``/tmp/exec_<id>.json`` for deeper ad-hoc inspection.

Usage:
    python tooling/inspect_execution.py <execution_id>
    python tooling/inspect_execution.py list                   # list recent executions (all workflows)
    python tooling/inspect_execution.py list <name_filter>     # filter by workflow name substring

    # Fetch from production n8n (requires N8N_PROD_URL + N8N_PROD_API_KEY in .env):
    python tooling/inspect_execution.py --prod <execution_id>
    python tooling/inspect_execution.py --prod list [name_filter]

Reads ``N8N_API_KEY`` and ``N8N_URL`` from environment or ``.env``.
For production, reads ``N8N_PROD_API_KEY`` and ``N8N_PROD_URL`` from ``.env``.

Exit codes:
    0 — summary printed successfully
    1 — error (missing key, HTTP failure, no match)
"""

import json
import sys
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import n8n_client

TMP_DIR = Path("/tmp")

# Node types that legitimately start an execution. Anything else showing
# up as the trigger means the user ran "Execute Node" on a non-trigger
# (partial run) — a common source of "why didn't X run?" confusion.
TRIGGER_TYPES = {
    "n8n-nodes-base.scheduleTrigger",
    "n8n-nodes-base.executeWorkflowTrigger",
    "n8n-nodes-base.webhookTrigger",
    "n8n-nodes-base.webhook",
    "n8n-nodes-base.manualTrigger",
    "n8n-nodes-base.chatTrigger",
    "n8n-nodes-base.errorTrigger",
    "@n8n/n8n-nodes-langchain.chatTrigger",
}


def _api_get(path: str) -> dict:
    return n8n_client.api_request("GET", path)


def _fmt_duration(ms: int) -> str:
    if ms is None:
        return "—"
    if ms < 1000:
        return f"{ms}ms"
    s = ms / 1000
    if s < 60:
        return f"{s:.1f}s"
    return f"{int(s // 60)}m{int(s % 60)}s"


def _truncate(s: str, n: int) -> str:
    s = (s or "").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def _summarize_error(err: dict) -> str:
    if not err:
        return ""
    parts = []
    t = err.get("name") or err.get("type")
    if t:
        parts.append(t)
    msg = err.get("message") or err.get("description") or ""
    if msg:
        parts.append(msg)
    return _truncate(" — ".join(parts), 120)


def _terminal_nodes(workflow: dict) -> set[str]:
    """Nodes with no outgoing main connections."""
    nodes = {n["name"] for n in workflow.get("nodes", [])}
    has_outgoing = set()
    for src, conn in workflow.get("connections", {}).items():
        for outputs in conn.get("main", []) or []:
            if outputs:
                has_outgoing.add(src)
                break
    return nodes - has_outgoing


def _json_shape_warning(value) -> str | None:
    """Return a shape label if json isn't a plain object (dict).

    Non-dict json values (arrays, primitives) are a known source of
    silent downstream bugs — Code nodes that expect ``$json.foo`` will
    fail or behave unexpectedly.
    """
    if isinstance(value, list):
        return f"array[{len(value)}]"
    if isinstance(value, (str, int, float, bool)):
        return type(value).__name__
    if value is None:
        return "null"
    return None


def _print_sub_execution(parent_node: str, sub_exec_id: str) -> None:
    """Fetch and print script logs/output from a sub-workflow execution.

    When a parent workflow delegates to Execute Script (sub-workflow),
    the interesting data — script logs, response, duration — lives in
    the sub-execution's Run Script node, not in the parent.
    """
    try:
        sub_data = _api_get(f"/executions/{sub_exec_id}?includeData=true")
    except Exception:
        return

    sub_path = TMP_DIR / f"exec_{sub_exec_id}.json"
    sub_path.write_text(json.dumps(sub_data, indent=2))

    sub_run = (sub_data.get("data", {}).get("resultData", {}).get("runData") or {})

    # Find the Run Script node (the HTTP node that calls the FastAPI server)
    run_node = sub_run.get("Run Script", [{}])[0]
    main_out = run_node.get("data", {}).get("main") or [[]]
    if not main_out or not main_out[0]:
        return

    item = main_out[0][0].get("json", {})
    logs = item.get("logs", [])
    meta = item.get("metadata", {})
    resp = item.get("script_response", {})

    print()
    print(f"sub-workflow {sub_exec_id} ({parent_node}):")

    if meta:
        parts = []
        if meta.get("duration_ms") is not None:
            parts.append(f"script={_fmt_duration(meta['duration_ms'])}")
        if meta.get("action"):
            parts.append(f"action={meta['action']}")
        if meta.get("exit_code") is not None:
            parts.append(f"exit={meta['exit_code']}")
        if parts:
            print(f"  {', '.join(parts)}")

    if resp:
        status = resp.get("status", "?")
        data = resp.get("data", {})
        # Show a compact summary of the response data
        data_summary = json.dumps(data, separators=(",", ":"))
        if len(data_summary) > 200:
            data_summary = data_summary[:197] + "..."
        print(f"  response: status={status}  data={data_summary}")

    if logs:
        # Show script logs (the ones from the script's stderr, not server logs)
        script_logs = [l for l in logs if not l.startswith("INFO:server.runner:")]
        if script_logs:
            print(f"  logs ({len(script_logs)}):")
            for log_line in script_logs:
                print(f"    {log_line}")


def inspect(exec_id: str) -> int:
    n8n_client.require_api_key()

    try:
        exec_data = _api_get(f"/executions/{exec_id}?includeData=true")
    except urllib.error.HTTPError as e:
        print(f"Error fetching execution {exec_id}: {e}")
        return 1

    raw_path = TMP_DIR / f"exec_{exec_id}.json"
    raw_path.write_text(json.dumps(exec_data, indent=2))

    status = exec_data.get("status", "?")
    mode = exec_data.get("mode", "?")
    started = exec_data.get("startedAt", "?")
    wf_data = exec_data.get("workflowData", {}) or {}
    wf_name = wf_data.get("name", "?")
    wf_id = exec_data.get("workflowId", "?")

    data_wrap = exec_data.get("data", {}) or {}
    result_data = data_wrap.get("resultData", {}) or {}
    run_data = result_data.get("runData", {}) or {}
    last_node = result_data.get("lastNodeExecuted", "") or ""

    runtime = (data_wrap.get("executionData", {}) or {}).get("runtimeData", {}) or {}
    trigger = runtime.get("triggerNode", {}) or {}
    trigger_name = trigger.get("name", "")
    trigger_type = trigger.get("type", "")
    partial_run = bool(trigger_type) and trigger_type not in TRIGGER_TYPES

    # --- Header ---
    target_label = f" [{n8n_client.target}]" if n8n_client.target != "local" else ""
    print(f"Execution {exec_id} — {wf_name} (workflow id {wf_id}){target_label}")
    print(f"  status: {status}   mode: {mode}   started: {started}")

    if status != "success":
        err = result_data.get("error") or {}
        err_txt = _summarize_error(err)
        if err_txt:
            print(f"  error: {err_txt}")

    print(f"  last node executed: {last_node or '(none)'}")
    if trigger_name:
        note = " — manual partial run" if partial_run else ""
        print(f"  trigger: {trigger_name} ({trigger_type}){note}")

    # --- Timeline ---
    print()
    header = f"{'node':<42} {'status':<10} {'time':>7}  {'items':>5}  error"
    print(header)
    print("─" * max(len(header), 90))
    warnings: list[str] = []
    sub_executions: list[tuple[str, str, str]] = []  # (node_name, sub_exec_id, sub_wf_id)

    for node_name, runs in run_data.items():
        for i, run in enumerate(runs or []):
            rstatus = run.get("executionStatus") or ("error" if run.get("error") else "success")
            ms = run.get("executionTime", 0)
            main_out = run.get("data", {}).get("main") or [[]]
            out_items = sum(len(o or []) for o in main_out)
            err_summary = _summarize_error(run.get("error") or {})
            label = node_name if i == 0 else f"{node_name} [run {i}]"
            print(
                f"{_truncate(label, 42):<42} {rstatus:<10} "
                f"{_fmt_duration(ms):>7}  {out_items:>5}  {err_summary}"
            )

            # Track sub-workflow executions for later expansion.
            sub_meta = (run.get("metadata") or {}).get("subExecution")
            if sub_meta:
                sub_executions.append(
                    (node_name, sub_meta["executionId"], sub_meta.get("workflowId", ""))
                )

            # Per-node warnings.
            if rstatus == "success" and out_items == 0 and not err_summary:
                warnings.append(f"{label}: succeeded with 0 output items")

            for out_idx, output in enumerate(main_out):
                if not output:
                    continue
                first = output[0]
                shape = _json_shape_warning(
                    first.get("json") if isinstance(first, dict) else first
                )
                if shape:
                    warnings.append(
                        f"{label}: output[{out_idx}] items have json={shape} "
                        f"(not an object — downstream $json.* expressions "
                        f"will not work)"
                    )
                    break  # one per node is enough

    # --- Cross-cutting warnings ---
    if partial_run:
        warnings.insert(
            0,
            f"execution started from '{trigger_name}' ({trigger_type}) — "
            f"this was a manual partial run (Execute Node). Nodes "
            f"downstream of '{last_node}' did NOT run. Use Test Workflow "
            f"or the Schedule trigger to exercise the full chain.",
        )

    if last_node and status == "success" and not partial_run:
        terminals = _terminal_nodes(wf_data)
        if terminals and last_node not in terminals:
            warnings.append(
                f"last node '{last_node}' has outgoing connections — "
                f"execution stopped before reaching a terminal. "
                f"Terminals: {sorted(terminals)}"
            )

    nodes_in_wf = {n["name"] for n in wf_data.get("nodes", [])}
    nodes_not_run = nodes_in_wf - set(run_data.keys())
    # Surface this only when it's interesting: not a partial run and not error.
    if nodes_not_run and status == "success" and not partial_run:
        # Exclude nodes on branches that were not taken (expected).
        # We can't distinguish confidently without walking the graph,
        # so just list them as info.
        sample = sorted(nodes_not_run)[:6]
        more = f" (+{len(nodes_not_run) - len(sample)} more)" if len(nodes_not_run) > len(sample) else ""
        warnings.append(
            f"{len(nodes_not_run)} node(s) did not execute — expected "
            f"for unselected switch/if branches, but verify: "
            f"{sample}{more}"
        )

    if warnings:
        print()
        print("warnings:")
        for w in warnings:
            print(f"  ! {w}")

    # --- Sub-workflow expansion ---
    for node_name, sub_exec_id, sub_wf_id in sub_executions:
        _print_sub_execution(node_name, sub_exec_id)

    print()
    print(f"raw data saved to {raw_path}")
    return 0


def _exec_duration_s(ex: dict) -> float | None:
    """Compute execution duration in seconds from startedAt/stoppedAt."""
    started = ex.get("startedAt")
    stopped = ex.get("stoppedAt")
    if not started or not stopped:
        return None
    try:
        from datetime import datetime
        fmt = "%Y-%m-%dT%H:%M:%S.%fZ"
        # Handle with or without fractional seconds
        for f in (fmt, "%Y-%m-%dT%H:%M:%SZ"):
            try:
                t0 = datetime.strptime(started, f)
                break
            except ValueError:
                continue
        else:
            return None
        for f in (fmt, "%Y-%m-%dT%H:%M:%SZ"):
            try:
                t1 = datetime.strptime(stopped, f)
                break
            except ValueError:
                continue
        else:
            return None
        return (t1 - t0).total_seconds()
    except Exception:
        return None


def _fmt_duration_s(s: float | None) -> str:
    if s is None:
        return "   —"
    if s < 10:
        return f"{s:4.1f}s"
    if s < 60:
        return f"{s:4.0f}s"
    return f"{int(s // 60):>2}m{int(s % 60):02d}s"


def list_executions(name_filter: str | None = None, limit: int = 10) -> int:
    n8n_client.require_api_key()
    try:
        workflows = _api_get("/workflows").get("data", [])
    except urllib.error.HTTPError as e:
        print(f"Error listing workflows: {e}")
        return 1

    if name_filter:
        lf = name_filter.lower()
        workflows = [w for w in workflows if lf in (w.get("name", "").lower())]

    if not workflows:
        print(f"No workflows match '{name_filter}'")
        return 1

    for wf in workflows:
        wf_id = wf["id"]
        wf_name = wf["name"]
        active = wf.get("active", False)
        try:
            execs = _api_get(
                f"/executions?workflowId={wf_id}&limit={limit}"
            ).get("data", [])
        except urllib.error.HTTPError as e:
            print(f"\n{wf_name} (id {wf_id}): error {e}")
            continue
        print(f"\n{wf_name} (id {wf_id}, active={active})")
        if not execs:
            print("  (no executions)")
            continue
        for ex in execs:
            st = ex.get("startedAt", "?")
            estatus = ex.get("status", "?")
            dur = _fmt_duration_s(_exec_duration_s(ex))
            print(f"  {ex['id']:>6}  {estatus:<10} {dur}  {st}")
    return 0


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0 if args else 1)

    prod = "--prod" in args
    if prod:
        args.remove("--prod")

    if not args:
        print(__doc__)
        sys.exit(1)

    n8n_client.configure(prod=prod)

    cmd = args[0]
    if cmd == "list":
        sys.exit(list_executions(args[1] if len(args) > 1 else None))
    else:
        sys.exit(inspect(cmd))


if __name__ == "__main__":
    main()
