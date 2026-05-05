"""Validate n8n workflow JSON files for structural correctness.

Catches known n8n gotchas and structural issues before syncing.
Run standalone or import validate_workflow() for use in n8n_sync.py.

Usage:
    python tooling/validate_workflows.py                    # validate all
    python tooling/validate_workflows.py my_package          # one package
    python tooling/validate_workflows.py --all              # packages + subworkflows

Exit codes:
    0 — all valid
    1 — validation errors found
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.paths import (
    ENGINE_ROOT, PACKAGES_DIR, TEMPLATES_DIR,
    ENGINE_SUBWORKFLOWS_DIR, LOCAL_SUBWORKFLOWS_DIR,
)


class ValidationError:
    def __init__(self, node_name: str, message: str):
        self.node_name = node_name
        self.message = message

    def __str__(self) -> str:
        if self.node_name:
            return f"  [{self.node_name}] {self.message}"
        return f"  {self.message}"


def _check_switch_conditions(node: dict) -> list[ValidationError]:
    """Validate switch node condition blocks match n8n's expected format."""
    errors: list[ValidationError] = []
    name = node.get("name", "unnamed")
    params = node.get("parameters", {})

    for i, rule in enumerate(params.get("rules", {}).get("values", [])):
        cond_block = rule.get("conditions", {})
        options = cond_block.get("options", {})

        # Check version — n8n normalizes to v1
        version = options.get("version")
        if version is not None and version != 1:
            errors.append(ValidationError(
                name,
                f"rule[{i}] options.version={version}, n8n expects 1 "
                f"(sync tool fixes this, but source should be updated)"
            ))

        # Check combinator placement — should be sibling of conditions, not in options
        if "combinator" in options:
            errors.append(ValidationError(
                name,
                f"rule[{i}] combinator is inside options — n8n expects it "
                f"as a sibling of conditions/options"
            ))

        # Check typeValidation
        if "typeValidation" not in options:
            errors.append(ValidationError(
                name,
                f"rule[{i}] missing options.typeValidation "
                f"(sync tool fixes this, but source should be updated)"
            ))

        # Check each condition
        for j, cond in enumerate(cond_block.get("conditions", [])):
            op = cond.get("operator", {})
            operation = op.get("operation", "")

            # The critical gotcha: "equal" vs "equals"
            if operation == "equal":
                errors.append(ValidationError(
                    name,
                    f"rule[{i}].condition[{j}] uses operation='equal' — "
                    f"must be 'equals' (with 's'). n8n silently downgrades "
                    f"to truthy check without it."
                ))

            # Warn on unknown operations
            known_ops = {"equals", "notEquals", "contains", "startsWith",
                         "endsWith", "regex", "exists", "notExists",
                         "true", "false",
                         "gt", "gte", "lt", "lte",
                         "empty", "notEmpty"}
            if operation and operation not in known_ops:
                errors.append(ValidationError(
                    name,
                    f"rule[{i}].condition[{j}] unknown operation "
                    f"'{operation}' — may be silently ignored by n8n"
                ))

            # Check condition has an id (n8n requires it)
            if "id" not in cond:
                errors.append(ValidationError(
                    name,
                    f"rule[{i}].condition[{j}] missing 'id' field "
                    f"(sync tool adds this, but source could include it)"
                ))

    return errors


def _check_connections(wf: dict) -> list[ValidationError]:
    """Verify all connection references point to existing nodes."""
    errors: list[ValidationError] = []
    node_names = {n["name"] for n in wf.get("nodes", [])}
    connections = wf.get("connections", {})

    for source_name, conn_data in connections.items():
        if source_name not in node_names:
            errors.append(ValidationError(
                "",
                f"connection source '{source_name}' does not match any node name"
            ))

        for outputs in conn_data.get("main", []):
            for conn in outputs:
                target = conn.get("node", "")
                if target not in node_names:
                    errors.append(ValidationError(
                        source_name,
                        f"connection target '{target}' does not match any node name"
                    ))

    # Check for orphaned nodes (no incoming or outgoing connections, excluding triggers)
    trigger_types = {
        "n8n-nodes-base.scheduleTrigger",
        "n8n-nodes-base.executeWorkflowTrigger",
        "n8n-nodes-base.webhookTrigger",
        "n8n-nodes-base.manualTrigger",
    }
    connected_targets = set()
    connected_sources = set(connections.keys())
    for conn_data in connections.values():
        for outputs in conn_data.get("main", []):
            for conn in outputs:
                connected_targets.add(conn.get("node", ""))

    for node in wf.get("nodes", []):
        name = node["name"]
        node_type = node.get("type", "")
        if node_type in trigger_types:
            continue
        if name not in connected_targets and name not in connected_sources:
            errors.append(ValidationError(
                name,
                "node is not connected to anything (orphaned)"
            ))

    return errors


def _check_switch_output_count(wf: dict) -> list[ValidationError]:
    """Verify switch nodes have matching connection output count."""
    errors: list[ValidationError] = []
    connections = wf.get("connections", {})

    for node in wf.get("nodes", []):
        if node.get("type") != "n8n-nodes-base.switch":
            continue
        name = node["name"]
        params = node.get("parameters", {})
        rule_count = len(params.get("rules", {}).get("values", []))
        has_fallback = params.get("options", {}).get("fallbackOutput") == "extra"
        expected_outputs = rule_count + (1 if has_fallback else 0)

        conn_outputs = connections.get(name, {}).get("main", [])
        actual_outputs = len(conn_outputs)

        if actual_outputs != expected_outputs:
            errors.append(ValidationError(
                name,
                f"has {rule_count} rules + "
                f"{'fallback' if has_fallback else 'no fallback'} "
                f"= {expected_outputs} expected outputs, "
                f"but connections define {actual_outputs}"
            ))

    return errors


def _check_credentials(wf: dict) -> list[ValidationError]:
    """Check credential references are present on nodes that need them."""
    errors: list[ValidationError] = []

    # Node types that require credentials
    nodes_needing_creds = {
        "n8n-nodes-base.telegram",
    }

    for node in wf.get("nodes", []):
        node_type = node.get("type", "")
        if node_type in nodes_needing_creds:
            if "credentials" not in node:
                errors.append(ValidationError(
                    node["name"],
                    f"node type '{node_type}' missing 'credentials' field "
                    f"(add empty {{}} — sync tool resolves it)"
                ))

    return errors


def _check_settings(wf: dict) -> list[ValidationError]:
    """Check workflow-level settings."""
    errors: list[ValidationError] = []
    settings = wf.get("settings", {})

    if settings.get("executionOrder") != "v1":
        errors.append(ValidationError(
            "",
            "missing or wrong settings.executionOrder — should be 'v1'"
        ))

    return errors


def _check_subworkflow_refs(wf: dict) -> list[ValidationError]:
    """Check executeWorkflow nodes have proper workflowId structure."""
    errors: list[ValidationError] = []

    for node in wf.get("nodes", []):
        if node.get("type") != "n8n-nodes-base.executeWorkflow":
            continue
        name = node.get("name", "unnamed")
        wf_id = node.get("parameters", {}).get("workflowId", {})

        if not wf_id.get("__rl"):
            errors.append(ValidationError(
                name,
                "workflowId missing '__rl: true' — n8n requires resource locator mode"
            ))

        if wf_id.get("mode") != "id":
            errors.append(ValidationError(
                name,
                f"workflowId.mode is '{wf_id.get('mode')}' — should be 'id'"
            ))

        value = wf_id.get("value", "")
        if not value:
            errors.append(ValidationError(
                name,
                "workflowId.value is empty"
            ))

    return errors


def _check_node_ids(wf: dict) -> list[ValidationError]:
    """Check all nodes have unique IDs."""
    errors: list[ValidationError] = []
    seen_ids: dict[str, str] = {}
    seen_names: dict[str, int] = {}

    for node in wf.get("nodes", []):
        node_id = node.get("id", "")
        name = node.get("name", "unnamed")

        if not node_id:
            errors.append(ValidationError(name, "missing node id"))
        elif node_id in seen_ids:
            errors.append(ValidationError(
                name,
                f"duplicate node id '{node_id}' (also used by '{seen_ids[node_id]}')"
            ))
        else:
            seen_ids[node_id] = name

        seen_names[name] = seen_names.get(name, 0) + 1

    for name, count in seen_names.items():
        if count > 1:
            errors.append(ValidationError(
                name,
                f"duplicate node name (appears {count} times) — "
                f"connections use names, so duplicates break routing"
            ))

    return errors


def _check_ha_service_attributes(wf: dict) -> list[ValidationError]:
    """Check HomeAssistant service-call nodes use the correct attribute format.

    n8n expects ``serviceAttributes.attributes[]`` at the top level of
    ``parameters``.  The nested form
    ``additionalFields.serviceAttributes.attributesValues[]`` is silently
    ignored, causing service calls to fire without their attributes.
    """
    errors: list[ValidationError] = []

    for node in wf.get("nodes", []):
        if node.get("type") != "n8n-nodes-base.homeAssistant":
            continue
        params = node.get("parameters", {})
        if params.get("operation") != "call" and params.get("resource") != "service":
            continue
        name = node.get("name", "unnamed")

        # Check for the wrong nested format
        af = params.get("additionalFields", {})
        if af.get("serviceAttributes", {}).get("attributesValues"):
            errors.append(ValidationError(
                name,
                "HA service call uses additionalFields.serviceAttributes"
                ".attributesValues — n8n ignores this. "
                "Use serviceAttributes.attributes[] at the top level instead"
            ))

    return errors


def _check_executeworkflow_mode(wf: dict) -> list[ValidationError]:
    """Warn when executeWorkflow uses per-item expressions without fan-out mode.

    The executeWorkflow node defaults to ``mode: "once"`` (Run once with all
    items), which silently passes all upstream items as a single batch to
    the sub-workflow. If ``workflowInputs.value`` references ``$json``
    (implying per-item intent), callers almost always want ``mode: "each"``
    so the sub-workflow runs once per input item with pairing preserved.
    """
    errors: list[ValidationError] = []

    for node in wf.get("nodes", []):
        if node.get("type") != "n8n-nodes-base.executeWorkflow":
            continue
        params = node.get("parameters", {})
        inputs = params.get("workflowInputs", {}).get("value", {})
        if not isinstance(inputs, dict) or not inputs:
            continue
        # Check any input expression that dereferences the upstream item
        uses_per_item = any(
            isinstance(v, str) and "$json" in v for v in inputs.values()
        )
        if not uses_per_item:
            continue
        mode = params.get("mode")
        if mode != "each":
            errors.append(ValidationError(
                node.get("name", "unnamed"),
                "executeWorkflow uses per-item inputs (workflowInputs "
                "references $json) but mode != 'each'. n8n's default "
                "'once' mode silently collapses all upstream items into "
                "one sub-execution. Set parameters.mode = 'each' to fan "
                "out."
            ))

    return errors


def _check_http_predefined_credentials(wf: dict) -> list[ValidationError]:
    """Check HTTP Request nodes don't use predefinedCredentialType values
    that aren't actually available in n8n.

    Not every app credential has a predefined HTTP Request variant. For
    example, ``homeAssistantApi`` can only authenticate the dedicated
    Home Assistant node — using it on an HTTP Request node silently
    fails with "Credentials for 'Home Assistant API' are not set".

    For services without a predefined HTTP credential, use generic
    auth (``httpBearerAuth``, ``httpHeaderAuth``, etc.) instead.
    """
    errors: list[ValidationError] = []

    # Known credential types that are NOT available as predefined
    # credential types on the HTTP Request node, despite existing as
    # app credentials.
    non_predefined = {
        "homeAssistantApi": (
            "Home Assistant credentials only authenticate the dedicated "
            "HomeAssistant node. For HTTP Request, create a generic "
            "Bearer Auth credential with the HA long-lived token and use "
            "authentication=genericCredentialType, genericAuthType="
            "httpBearerAuth."
        ),
    }

    for node in wf.get("nodes", []):
        if node.get("type") != "n8n-nodes-base.httpRequest":
            continue
        params = node.get("parameters", {})
        if params.get("authentication") != "predefinedCredentialType":
            continue
        cred_type = params.get("nodeCredentialType", "")
        if cred_type in non_predefined:
            errors.append(ValidationError(
                node.get("name", "unnamed"),
                f"HTTP Request uses predefinedCredentialType="
                f"'{cred_type}' — {non_predefined[cred_type]}"
            ))

    return errors


def validate_workflow(wf: dict) -> list[ValidationError]:
    """Run all validations on a workflow dict. Returns list of errors."""
    errors: list[ValidationError] = []

    errors.extend(_check_settings(wf))
    errors.extend(_check_node_ids(wf))
    errors.extend(_check_connections(wf))
    errors.extend(_check_credentials(wf))
    errors.extend(_check_subworkflow_refs(wf))
    errors.extend(_check_ha_service_attributes(wf))
    errors.extend(_check_http_predefined_credentials(wf))
    errors.extend(_check_executeworkflow_mode(wf))

    # Switch-specific checks
    for node in wf.get("nodes", []):
        if node.get("type") == "n8n-nodes-base.switch":
            errors.extend(_check_switch_conditions(node))
    errors.extend(_check_switch_output_count(wf))

    return errors


def validate_file(path: Path) -> list[ValidationError]:
    """Validate a workflow JSON file. Returns list of errors."""
    try:
        wf = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        return [ValidationError("", f"invalid JSON: {e}")]

    return validate_workflow(wf)


def main():
    all_mode = "--all" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("-")]

    files: list[tuple[str, Path]] = []

    # Collect package workflows. A package has either a single
    # `workflow.json` at its root, or multiple workflows under a
    # `workflows/` subdirectory.
    def _collect_package(pkg_name: str) -> list[tuple[str, Path]]:
        pkg_dir = PACKAGES_DIR / pkg_name
        workflows_dir = pkg_dir / "workflows"
        if workflows_dir.is_dir():
            wf_paths = sorted(workflows_dir.glob("*.json"))
            if not wf_paths:
                return []
            return [(f"{pkg_name}/{p.stem}" if len(wf_paths) > 1 else pkg_name, p)
                    for p in wf_paths]
        flat = pkg_dir / "workflow.json"
        if flat.exists():
            return [(pkg_name, flat)]
        return []

    if args:
        for pkg in args:
            collected = _collect_package(pkg)
            if collected:
                files.extend(collected)
            else:
                print(f"WARNING: no workflow files found for package '{pkg}'")
    else:
        for d in sorted(PACKAGES_DIR.iterdir()):
            if d.is_dir():
                files.extend(_collect_package(d.name))

    # Collect subworkflows and templates
    if all_mode or not args:
        for d in [ENGINE_SUBWORKFLOWS_DIR, LOCAL_SUBWORKFLOWS_DIR]:
            if d.exists():
                for f in sorted(d.glob("*.json")):
                    files.append((f"subworkflow:{f.stem}", f))
        base = TEMPLATES_DIR / "workflow_base.json"
        if base.exists():
            files.append(("template:workflow_base", base))

    if not files:
        print("No workflow files found.")
        return

    total_errors = 0
    total_warnings = 0

    for label, path in files:
        errors = validate_file(path)
        if errors:
            try:
                rel = path.relative_to(ENGINE_ROOT)
            except ValueError:
                rel = path
            print(f"\n{label} ({rel}):")
            for e in errors:
                print(e)
            total_errors += len(errors)
        else:
            print(f"  {label}: ok")

    print(f"\n{'─' * 40}")
    if total_errors:
        print(f"{total_errors} error(s) across {len(files)} file(s)")
        sys.exit(1)
    else:
        print(f"All {len(files)} workflow(s) valid")


if __name__ == "__main__":
    main()
