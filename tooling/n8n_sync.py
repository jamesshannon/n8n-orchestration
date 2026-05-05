"""Manage n8n workflows: sync, validate, and export.

CLI for pushing local workflow JSON to n8n, validating structural
correctness, and exporting workflows from n8n back to local files.

Usage:
    python tooling/n8n_sync.py sync                     # sync all packages
    python tooling/n8n_sync.py sync my_package        # sync one package
    python tooling/n8n_sync.py validate                  # validate all
    python tooling/n8n_sync.py validate my_package    # validate one
    python tooling/n8n_sync.py export                    # export all from n8n
    python tooling/n8n_sync.py export my_package      # export one package
    python tooling/n8n_sync.py export --subworkflows     # export sub-workflows

    # Target production n8n (requires N8N_PROD_URL + N8N_PROD_API_KEY in .env):
    python tooling/n8n_sync.py --prod sync [package]
    python tooling/n8n_sync.py --prod export [package]

Requires N8N_API_KEY in environment or .env file (except validate).
"""

import argparse
import json
import os
import re
import sys
import uuid
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from shared.paths import (
    ENGINE_ROOT, LOCAL_ROOT, PACKAGES_DIR, LOCAL_CONFIG_DIR,
    LOCAL_SUBWORKFLOWS_DIR, TEMPLATES_DIR, ENGINE_SUBWORKFLOWS_DIR,
)
import n8n_client

ERROR_WORKFLOW_PATH = TEMPLATES_DIR / "error_workflow.json"
RETRY_WORKFLOW_PATH = TEMPLATES_DIR / "retry_failed_workflows.json"
ENV_CONFIG_PATH = LOCAL_CONFIG_DIR / "n8n_env.json"

SUBWORKFLOW_PLACEHOLDER_RE = re.compile(r'%%SUBWORKFLOW:(.+?)%%')
DATATABLE_PLACEHOLDER_RE = re.compile(r'%%DATATABLE:(.+?)%%')
ERROR_WORKFLOW_PLACEHOLDER = "%%ERROR_WORKFLOW%%"
PROMPT_PLACEHOLDER_RE = re.compile(r'%%PROMPT:(.+?)%%')
CONFIG_PLACEHOLDER_RE = re.compile(r'%%CONFIG:(.+?)%%')

def _display_path(path: Path) -> Path:
    """Return a short display path relative to ENGINE_ROOT or LOCAL_ROOT."""
    try:
        return path.relative_to(ENGINE_ROOT)
    except ValueError:
        try:
            return Path("local") / path.relative_to(LOCAL_ROOT)
        except ValueError:
            return path


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_env_file() -> dict[str, str]:
    """Load key=value pairs from .env file."""
    env_file = ENGINE_ROOT / ".env"
    if not env_file.exists():
        return {}
    result = {}
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, val = line.split("=", 1)
            result[key.strip()] = val.strip()
    return result


# Convenience aliases — most of the module uses these directly.
def _require_api_key() -> None:
    n8n_client.require_api_key()


def api_request(method: str, path: str, data: dict | None = None) -> dict:
    return n8n_client.api_request(method, path, data)


def get_existing_workflows() -> dict[str, dict]:
    """Return {name: {id, ...full workflow}} for all workflows in n8n."""
    result = api_request("GET", "/workflows")
    return {wf["name"]: wf for wf in result.get("data", [])}


def get_existing_workflow_ids() -> dict[str, str]:
    """Return {name: id} for all workflows in n8n."""
    result = api_request("GET", "/workflows")
    return {wf["name"]: wf["id"] for wf in result.get("data", [])}


def _package_workflow_paths(package_name: str) -> list[Path]:
    """Return the list of workflow JSON paths belonging to a package.

    Packages with multiple workflows put them in a `workflows/` subdirectory
    and this returns each `workflows/*.json`, sorted by filename.

    Packages with a single workflow use the flat `workflow.json` at the
    package root (backward-compatible).

    Returns an empty list if the package has no workflow files.
    """
    pkg_dir = PACKAGES_DIR / package_name
    workflows_dir = pkg_dir / "workflows"
    if workflows_dir.is_dir():
        return sorted(workflows_dir.glob("*.json"))
    flat = pkg_dir / "workflow.json"
    return [flat] if flat.exists() else []


def _has_workflows(package_dir: Path) -> bool:
    """True if a package directory contains at least one workflow file."""
    workflows_dir = package_dir / "workflows"
    if workflows_dir.is_dir() and any(workflows_dir.glob("*.json")):
        return True
    return (package_dir / "workflow.json").exists()


def _discover_packages(names: list[str] | None = None) -> list[str]:
    """Return list of package names, filtered if names given."""
    if names:
        return names
    return sorted(
        d.name for d in PACKAGES_DIR.iterdir()
        if d.is_dir() and _has_workflows(d)
    )


# ---------------------------------------------------------------------------
# Env var checking
# ---------------------------------------------------------------------------

def check_env_vars() -> bool:
    """Check that required n8n env vars are set in .env.

    Returns True if all required vars are present, False otherwise.
    """
    if not ENV_CONFIG_PATH.exists():
        return True

    config = json.loads(ENV_CONFIG_PATH.read_text())
    variables = config.get("variables", {})
    env_values = _load_env_file()
    all_ok = True

    print("Checking n8n environment variables:")
    for var_name, var_config in sorted(variables.items()):
        value = env_values.get(var_name, os.environ.get(var_name, ""))
        required = var_config.get("required", False)
        desc = var_config.get("description", "")

        if value:
            print(f"  {var_name}: set")
        elif required:
            print(f"  {var_name}: MISSING (required) — {desc}")
            all_ok = False
        else:
            print(f"  {var_name}: not set (optional) — {desc}")

    if not all_ok:
        print("\nAdd missing variables to .env and restart n8n:")
        print("  docker compose -f docker-compose.dev.yml --profile n8n up -d")
    print()

    return all_ok


# Env vars expected to be set in the n8n instance environment (not checked locally).
N8N_INSTANCE_ENV_VARS = {'GENERIC_TIMEZONE'}


def find_used_env_vars(workflow: dict) -> set[str]:
    """Scan workflow JSON for $env.VAR references."""
    text = json.dumps(workflow)
    return set(re.findall(r'\$env\.(\w+)', text)) - N8N_INSTANCE_ENV_VARS


# ---------------------------------------------------------------------------
# Upload transforms (applied before pushing to n8n)
# ---------------------------------------------------------------------------

def get_credentials_by_type() -> dict[str, list[dict]]:
    """Return {type: [{id, name}, ...]} for all credentials in n8n.

    All credentials are returned so ``_resolve_credentials`` can match by
    name when a node specifies one. If no name is specified, the first
    entry for the type is used.
    """
    result = api_request("GET", "/credentials")
    by_type: dict[str, list[dict]] = {}
    for cred in result.get("data", []):
        cred_type = cred["type"]
        by_type.setdefault(cred_type, []).append(
            {"id": cred["id"], "name": cred["name"]}
        )
    return by_type


# Map n8n node types to their credential type keys
_NODE_CREDENTIAL_TYPES: dict[str, str] = {
    "n8n-nodes-base.telegram": "telegramApi",
    "n8n-nodes-base.telegramTrigger": "telegramApi",
    "n8n-nodes-base.homeAssistant": "homeAssistantApi",
    "@n8n/n8n-nodes-langchain.lmChatAnthropic": "anthropicApi",
}


def _resolve_cred_entry(
    cred_key: str, cred_ref: dict, creds_by_type: dict[str, list[dict]]
) -> dict | None:
    """Resolve a single credential entry.

    Returns a full {id, name} dict, or None if no match could be found.
    If the entry specifies a name, matches by (type, name); otherwise
    returns the first credential of that type.
    """
    available = creds_by_type.get(cred_key, [])
    if not available:
        return None
    desired_name = cred_ref.get("name")
    if desired_name:
        for c in available:
            if c["name"] == desired_name:
                return {"id": c["id"], "name": c["name"]}
        # Name specified but no match — fall through and warn.
        return None
    # No name specified — use first available.
    first = available[0]
    return {"id": first["id"], "name": first["name"]}


def _resolve_credentials(
    wf: dict, creds_by_type: dict[str, list[dict]]
) -> None:
    """Fill in credential references with IDs from n8n.

    Nodes in ``_NODE_CREDENTIAL_TYPES`` get a credential auto-attached if
    they don't already have one (e.g. the user wrote ``"credentials": {}``
    and expects the sync tool to resolve). For any node that already
    specifies a credentials block (e.g. an HTTP Request node with
    ``httpBearerAuth``), each entry is resolved in place by (type, name).
    """
    for node in wf.get("nodes", []):
        node_type = node.get("type", "")
        existing_creds = node.get("credentials") or {}

        # Resolve any credential entries already present on the node
        # (e.g. HTTP Request with generic auth types).
        for cred_key, cred_ref in list(existing_creds.items()):
            if not isinstance(cred_ref, dict):
                continue
            if cred_ref.get("id"):
                continue
            resolved = _resolve_cred_entry(cred_key, cred_ref, creds_by_type)
            if resolved:
                existing_creds[cred_key] = resolved
            else:
                name = cred_ref.get("name", "")
                print(
                    f"    WARNING: node '{node['name']}' needs "
                    f"{cred_key} credential"
                    f"{' named ' + repr(name) if name else ''}"
                    f" but none found in n8n"
                )

        # For nodes with a known default credential type (Telegram, HA,
        # etc.), auto-attach if the node didn't provide one.
        cred_key = _NODE_CREDENTIAL_TYPES.get(node_type)
        if cred_key and not existing_creds.get(cred_key, {}).get("id"):
            if cred_key in creds_by_type and creds_by_type[cred_key]:
                first = creds_by_type[cred_key][0]
                existing_creds[cred_key] = {
                    "id": first["id"], "name": first["name"]
                }
                node["credentials"] = existing_creds
            elif cred_key not in creds_by_type:
                print(
                    f"    WARNING: node '{node['name']}' needs "
                    f"{cred_key} credential but none found in n8n"
                )


def _fix_switch_conditions(wf: dict) -> None:
    """Normalize switch node conditions to the format n8n expects.

    n8n's Switch node v3 expects:
    - options.version = 1 (with caseSensitive, typeValidation: "strict")
    - combinator as a sibling of conditions/options (not nested in options)
    - Each condition has a UUID id field
    """
    for node in wf.get("nodes", []):
        if node.get("type") != "n8n-nodes-base.switch":
            continue
        for rule in node.get("parameters", {}).get("rules", {}).get("values", []):
            cond_block = rule.get("conditions", {})
            options = cond_block.get("options", {})

            # Extract combinator from options if nested there
            combinator = options.pop("combinator", None) or cond_block.get("combinator", "and")
            cond_block["combinator"] = combinator

            # Rewrite options to v1 format
            cond_block["options"] = {
                "caseSensitive": True,
                "leftValue": "",
                "typeValidation": "strict",
                "version": 1,
            }

            # Ensure each condition has an id
            for cond in cond_block.get("conditions", []):
                if "id" not in cond:
                    cond["id"] = str(uuid.uuid4())


def _resolve_subworkflow_ids(wf: dict, subworkflow_ids: dict[str, str]) -> None:
    """Replace %%SUBWORKFLOW:Name%% placeholders with real workflow IDs."""
    text = json.dumps(wf)
    if '%%SUBWORKFLOW:' not in text:
        return

    def replacer(match: re.Match) -> str:
        name = match.group(1)
        if name in subworkflow_ids:
            return subworkflow_ids[name]
        print(f"    WARNING: sub-workflow '{name}' not found in n8n")
        return match.group(0)

    resolved = SUBWORKFLOW_PLACEHOLDER_RE.sub(replacer, text)
    resolved_wf = json.loads(resolved)
    wf.clear()
    wf.update(resolved_wf)


def _resolve_error_workflow(wf: dict, error_workflow_id: str) -> None:
    """Set settings.errorWorkflow to the resolved error workflow ID."""
    settings = wf.setdefault("settings", {})
    if settings.get("errorWorkflow") == ERROR_WORKFLOW_PLACEHOLDER:
        settings["errorWorkflow"] = error_workflow_id


def _restore_error_workflow_placeholder(
    wf: dict, error_workflow_id: str
) -> None:
    """Replace resolved error workflow ID with %%ERROR_WORKFLOW%% placeholder."""
    settings = wf.get("settings", {})
    if settings.get("errorWorkflow") == error_workflow_id:
        settings["errorWorkflow"] = ERROR_WORKFLOW_PLACEHOLDER


def _get_data_table_ids() -> dict[str, str]:
    """Return {name: id} for all data tables in n8n."""
    resp = api_request("GET", "/data-tables?limit=100")
    return {t["name"]: t["id"] for t in resp.get("data", [])}


def _resolve_datatable_ids(wf: dict, datatable_ids: dict[str, str]) -> None:
    """Replace %%DATATABLE:name%% placeholders with real data table IDs."""
    text = json.dumps(wf)
    if '%%DATATABLE:' not in text:
        return

    def replacer(match: re.Match) -> str:
        name = match.group(1)
        if name in datatable_ids:
            return datatable_ids[name]
        print(f"    WARNING: data table '{name}' not found in n8n")
        return match.group(0)

    resolved = DATATABLE_PLACEHOLDER_RE.sub(replacer, text)
    resolved_wf = json.loads(resolved)
    wf.clear()
    wf.update(resolved_wf)


def _resolve_prompt_includes(wf: dict, package_dir: Path) -> None:
    """Replace %%PROMPT:filename%% placeholders with file contents.

    Reads prompt files from <package_dir>/prompts/<filename> and inlines
    them into the workflow JSON. The file contents are JSON-escaped so they
    can safely replace placeholders inside JSON string values.
    """
    text = json.dumps(wf)
    if '%%PROMPT:' not in text:
        return

    def replacer(match: re.Match) -> str:
        filename = match.group(1)
        prompt_path = package_dir / "prompts" / filename
        if not prompt_path.exists():
            print(f"    WARNING: prompt file '{filename}' not found in {package_dir / 'prompts'}")
            return match.group(0)
        content = prompt_path.read_text().rstrip("\n")
        # JSON-encode the string, then strip the surrounding quotes so it
        # can be dropped into the already-quoted JSON value.
        return json.dumps(content)[1:-1]

    resolved = PROMPT_PLACEHOLDER_RE.sub(replacer, text)
    resolved_wf = json.loads(resolved)
    wf.clear()
    wf.update(resolved_wf)


def _resolve_config_includes(wf: dict) -> None:
    """Replace %%CONFIG:filename%% placeholders with inlined JSON from config/.

    Reads `config/<filename>`, validates it parses as JSON, then embeds it as
    a compact JSON literal. Intended for dropping static config into Code
    nodes, e.g.:

        const config = %%CONFIG:my_config.json%%;

    The inlined form is valid JavaScript (a JSON literal) and is JSON-escaped
    so it can safely replace the placeholder inside an outer JSON string.
    """
    text = json.dumps(wf)
    if '%%CONFIG:' not in text:
        return

    def replacer(match: re.Match) -> str:
        filename = match.group(1)
        config_path = LOCAL_CONFIG_DIR / filename
        if not config_path.exists():
            print(f"    WARNING: config file '{filename}' not found in {LOCAL_CONFIG_DIR}")
            return match.group(0)
        try:
            obj = json.loads(config_path.read_text())
        except json.JSONDecodeError as e:
            print(f"    WARNING: config file '{filename}' is not valid JSON: {e}")
            return match.group(0)
        compact = json.dumps(obj, separators=(",", ":"))
        # JSON-encode for embedding inside the outer JSON string value.
        return json.dumps(compact)[1:-1]

    resolved = CONFIG_PLACEHOLDER_RE.sub(replacer, text)
    resolved_wf = json.loads(resolved)
    wf.clear()
    wf.update(resolved_wf)


def _restore_config_placeholders(wf: dict) -> None:
    """Extract inlined compact config JSON back to %%CONFIG:filename%% placeholders.

    On export, walks `config/*.json`, compact-serializes each, and if the
    resulting literal appears verbatim in the workflow text, replaces it
    with the corresponding placeholder. If a Code node was edited in the n8n
    UI such that the inlined JSON no longer matches, the placeholder is not
    restored and the inlined JSON is left as-is — the user will see a diff
    on export and can reconcile manually.
    """
    if not LOCAL_CONFIG_DIR.exists():
        return
    config_files = sorted(
        f for f in LOCAL_CONFIG_DIR.iterdir()
        if f.is_file() and f.suffix == ".json"
    )
    if not config_files:
        return

    text = json.dumps(wf)
    changed = False
    for path in config_files:
        try:
            obj = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        # Skip trivial content (empty container, primitive, or very short
        # compact form) — these would match unrelated snippets inside the
        # workflow JSON (e.g. "{}" matches every empty "parameters": {}).
        if not isinstance(obj, (dict, list)) or len(obj) == 0:
            continue
        compact = json.dumps(obj, separators=(",", ":"))
        if len(compact) < 20:
            continue
        escaped = json.dumps(compact)[1:-1]
        placeholder = f"%%CONFIG:{path.name}%%"
        if escaped in text:
            text = text.replace(escaped, placeholder)
            changed = True

    if changed:
        restored = json.loads(text)
        wf.clear()
        wf.update(restored)


def _restore_prompt_placeholders(wf: dict, package_dir: Path) -> None:
    """Extract inline prompts back to %%PROMPT:filename%% placeholders.

    On export, if the package has a prompts/ directory, compares each node's
    prompt text against the files. When a match is found, replaces the inline
    text with the placeholder and writes the file (in case the prompt was
    edited in the n8n UI).
    """
    prompts_dir = package_dir / "prompts"
    if not prompts_dir.exists():
        return

    prompt_files = {f.name: f for f in prompts_dir.iterdir() if f.is_file()}
    if not prompt_files:
        return

    # Read current file contents for comparison
    file_contents = {}
    for name, path in prompt_files.items():
        file_contents[name] = path.read_text().rstrip("\n")

    # Walk all string values in the workflow looking for prompt matches.
    # We operate on the serialized JSON to match the resolve approach.
    text = json.dumps(wf)

    for filename, content in file_contents.items():
        # JSON-encode the content (without quotes) to match how it appears
        escaped = json.dumps(content)[1:-1]
        placeholder = f"%%PROMPT:{filename}%%"
        if escaped in text:
            text = text.replace(escaped, placeholder)
        elif len(content) > 200:
            # Content may have been edited in n8n UI — find the node value
            # that most likely corresponds and update the file.
            _update_prompt_file_from_wf(wf, filename, prompts_dir)
            # Re-read updated content and replace
            updated = (prompts_dir / filename).read_text().rstrip("\n")
            updated_escaped = json.dumps(updated)[1:-1]
            if updated_escaped in text:
                text = text.replace(updated_escaped, placeholder)

    restored = json.loads(text)
    wf.clear()
    wf.update(restored)


def _update_prompt_file_from_wf(wf: dict, filename: str,
                                prompts_dir: Path) -> None:
    """Find the LLM node message that likely maps to a prompt file and save it.

    Heuristic: look for chainLlm nodes with a system message longer than 200
    chars. This handles the case where a prompt was edited in the n8n UI and
    the local file is now stale.
    """
    for node in wf.get("nodes", []):
        if "chainLlm" not in node.get("type", ""):
            continue
        for msg_val in (node.get("parameters", {})
                        .get("messages", {})
                        .get("messageValues", [])):
            message = msg_val.get("message", "")
            if len(message) > 200:
                (prompts_dir / filename).write_text(message + "\n")
                print(f"    Updated prompt file: prompts/{filename}")
                return


# ---------------------------------------------------------------------------
# Export transforms (applied when pulling from n8n to local files)
# ---------------------------------------------------------------------------

# Reverse map: credential type key → set of node types
_CREDENTIAL_TYPE_NODE_TYPES: dict[str, set[str]] = {}
for _node_type, _cred_key in _NODE_CREDENTIAL_TYPES.items():
    _CREDENTIAL_TYPE_NODE_TYPES.setdefault(_cred_key, set()).add(_node_type)


def _strip_credentials(wf: dict) -> None:
    """Strip resolved credential IDs from every credential ref.

    The n8n-assigned `id` is environment-specific (dev vs. prod) and
    shouldn't live in committed source. The credential `name` is kept so
    the source remains self-documenting about which credential each node
    expects; `_resolve_credentials` re-fills the id on sync by matching
    name (or falls back to the first credential of the given type).
    """
    for node in wf.get("nodes", []):
        creds = node.get("credentials")
        if not isinstance(creds, dict) or not creds:
            continue
        for cred_key, cred_ref in list(creds.items()):
            if not isinstance(cred_ref, dict):
                continue
            name = cred_ref.get("name")
            if name:
                creds[cred_key] = {"name": name}
            else:
                # No name to preserve — drop this entry so sync can
                # re-resolve by credential type alone.
                creds.pop(cred_key, None)


def _restore_subworkflow_placeholders(
    wf: dict, id_to_name: dict[str, str]
) -> None:
    """Replace resolved workflow IDs with %%SUBWORKFLOW:Name%% placeholders."""
    if not id_to_name:
        return
    text = json.dumps(wf)
    for wf_id, name in id_to_name.items():
        text = text.replace(wf_id, f"%%SUBWORKFLOW:{name}%%")
    restored = json.loads(text)
    wf.clear()
    wf.update(restored)


def _restore_datatable_placeholders(
    wf: dict, id_to_name: dict[str, str]
) -> None:
    """Replace resolved data table IDs with %%DATATABLE:name%% placeholders."""
    if not id_to_name:
        return
    text = json.dumps(wf)
    for dt_id, name in id_to_name.items():
        text = text.replace(dt_id, f"%%DATATABLE:{name}%%")
    restored = json.loads(text)
    wf.clear()
    wf.update(restored)


def _strip_n8n_metadata(wf: dict) -> None:
    """Remove n8n-generated fields that don't belong in source JSON."""
    for field in ("id", "versionId", "updatedAt", "createdAt", "meta",
                  "tags", "shared", "homeProject", "pinnedData",
                  "triggerCount", "usedCredentials", "staticData"):
        wf.pop(field, None)

    # Remove pinData from nodes
    for node in wf.get("nodes", []):
        node.pop("pinData", None)


# Fields to keep on exported workflows (drop everything else at top level)
_EXPORT_KEEP_FIELDS = {"name", "nodes", "connections", "settings", "active"}


def _clean_for_export(wf: dict) -> None:
    """Remove all top-level fields except the ones we store in source."""
    _strip_n8n_metadata(wf)
    for key in list(wf.keys()):
        if key not in _EXPORT_KEEP_FIELDS:
            wf.pop(key)

    # Normalize `active` to false. Publishing is a sync-time side effect
    # (`n8n_sync sync` always publishes), not source state — keeping
    # `active: true` in committed files would flip every time a workflow
    # is exported after a sync.
    wf["active"] = False

    # Strip n8n-added settings, keep only what we set in source
    _SOURCE_SETTINGS = {"executionOrder", "errorWorkflow"}
    settings = wf.get("settings", {})
    for key in list(settings.keys()):
        if key not in _SOURCE_SETTINGS:
            del settings[key]

    # Normalize key order: name, nodes, connections, settings, active
    ordered = {}
    for key in ("name", "nodes", "connections", "settings", "active"):
        if key in wf:
            ordered[key] = wf[key]
    wf.clear()
    wf.update(ordered)


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

def _get_existing_tags() -> dict[str, str]:
    """Return {name: id} for all tags in n8n."""
    result = api_request("GET", "/tags")
    return {t["name"]: t["id"] for t in result.get("data", [])}


def _get_or_create_tag(name: str, existing_tags: dict[str, str]) -> str:
    """Return the tag ID for the given name, creating it if needed."""
    if name in existing_tags:
        return existing_tags[name]
    result = api_request("POST", "/tags", {"name": name})
    tag_id = result["id"]
    existing_tags[name] = tag_id
    return tag_id


def _apply_tags(wf_id: str, tag_names: list[str],
                existing_tags: dict[str, str]) -> None:
    """Set the tags on a workflow, creating any that don't exist yet."""
    tag_ids = [
        {"id": _get_or_create_tag(name, existing_tags)}
        for name in tag_names
    ]
    api_request("PUT", f"/workflows/{wf_id}/tags", tag_ids)


# ---------------------------------------------------------------------------
# Sync command
# ---------------------------------------------------------------------------

def _deactivate_if_active(wf_id: str) -> bool:
    """Deactivate a workflow if it's active. Returns True if it was active."""
    try:
        wf = api_request("GET", f"/workflows/{wf_id}")
        if wf.get("active"):
            api_request("POST", f"/workflows/{wf_id}/deactivate")
            return True
    except urllib.error.HTTPError:
        pass
    return False


def _sync_workflow(wf: dict, existing: dict[str, str],
                   creds_by_type: dict[str, dict],
                   subworkflow_ids: dict[str, str] | None = None,
                   error_workflow_id: str | None = None,
                   label: str = "",
                   tag_names: list[str] | None = None,
                   existing_tags: dict[str, str] | None = None) -> str:
    """Sync a single workflow to n8n. Returns the workflow ID."""
    wf_name = wf.get("name", "unnamed")

    _resolve_credentials(wf, creds_by_type)
    _fix_switch_conditions(wf)
    if subworkflow_ids:
        _resolve_subworkflow_ids(wf, subworkflow_ids)
    if error_workflow_id:
        _resolve_error_workflow(wf, error_workflow_id)

    # Resolve data table placeholders if any
    text = json.dumps(wf)
    if '%%DATATABLE:' in text:
        datatable_ids = _get_data_table_ids()
        _resolve_datatable_ids(wf, datatable_ids)

    for field in ("active", "id"):
        wf.pop(field, None)
    wf.setdefault("settings", {"executionOrder": "v1"})

    if wf_name in existing:
        wf_id = existing[wf_name]
        _deactivate_if_active(wf_id)
        api_request("PUT", f"/workflows/{wf_id}", wf)
        print(f"  {label or wf_name}: updated (id={wf_id})")
    else:
        result = api_request("POST", "/workflows", wf)
        wf_id = result["id"]
        existing[wf_name] = wf_id
        print(f"  {label or wf_name}: created (id={wf_id})")

    if tag_names and existing_tags is not None:
        _apply_tags(wf_id, tag_names, existing_tags)

    return wf_id


def _all_subworkflow_files() -> list[Path]:
    """Collect subworkflow JSON files from engine and local directories."""
    files: list[Path] = []
    for d in [ENGINE_SUBWORKFLOWS_DIR, LOCAL_SUBWORKFLOWS_DIR]:
        if d.exists():
            files.extend(sorted(d.glob("*.json")))
    return files


def sync_subworkflows(existing: dict[str, str],
                      creds_by_type: dict[str, dict],
                      existing_tags: dict[str, str] | None = None,
                      error_workflow_id: str | None = None) -> dict[str, str]:
    """Sync sub-workflows and return {name: id} mapping.

    Sub-workflows may reference each other via %%SUBWORKFLOW:Name%%
    placeholders, so we sync in two passes: first without placeholder
    resolution to get IDs, then update any that had placeholders.
    """
    all_files = _all_subworkflow_files()
    if not all_files:
        return {}

    sub_tags = ["shared", "sub-workflow"]
    subworkflow_ids: dict[str, str] = {}
    needs_resyncing: list[Path] = []

    # First pass: sync all sub-workflows (creates them in n8n, gets IDs)
    for json_file in all_files:
        wf = json.loads(json_file.read_text())
        wf_name = wf.get("name", json_file.stem)
        text = json.dumps(wf)
        has_placeholders = '%%SUBWORKFLOW:' in text

        wf_id = _sync_workflow(wf, existing, creds_by_type,
                               error_workflow_id=error_workflow_id,
                               label=wf_name,
                               tag_names=sub_tags, existing_tags=existing_tags)
        subworkflow_ids[wf_name] = wf_id
        existing[wf_name] = wf_id

        if has_placeholders:
            needs_resyncing.append(json_file)

    # Second pass: re-sync sub-workflows that reference other sub-workflows
    for json_file in needs_resyncing:
        wf = json.loads(json_file.read_text())
        wf_name = wf.get("name", json_file.stem)
        wf_id = _sync_workflow(wf, existing, creds_by_type,
                               subworkflow_ids=subworkflow_ids,
                               error_workflow_id=error_workflow_id,
                               label=f"{wf_name} (resolving refs)",
                               tag_names=sub_tags, existing_tags=existing_tags)
        subworkflow_ids[wf_name] = wf_id

    return subworkflow_ids


def sync_package(package_name: str, existing: dict[str, str],
                 creds_by_type: dict[str, dict],
                 subworkflow_ids: dict[str, str] | None = None,
                 existing_tags: dict[str, str] | None = None,
                 error_workflow_id: str | None = None) -> None:
    workflow_paths = _package_workflow_paths(package_name)
    if not workflow_paths:
        print(f"  {package_name}: no workflow files, skipping")
        return

    package_dir = PACKAGES_DIR / package_name

    for workflow_path in workflow_paths:
        wf = json.loads(workflow_path.read_text())

        # Resolve %%PROMPT:file%% placeholders from prompts/ directory
        _resolve_prompt_includes(wf, package_dir)

        # Resolve %%CONFIG:file.json%% placeholders from repo-level config/
        _resolve_config_includes(wf)

        # Label: "pkg" for single-workflow packages, "pkg/workflow_name" for
        # multi-workflow packages so each sync line identifies which file.
        if len(workflow_paths) == 1:
            label = package_name
        else:
            label = f"{package_name}/{workflow_path.stem}"

        # Check for env var references
        used_vars = find_used_env_vars(wf)
        if used_vars:
            env_values = _load_env_file()
            merged = {**os.environ, **env_values}
            missing = [v for v in used_vars if not merged.get(v)]
            if missing:
                print(f"  {label}: WARNING — workflow uses $env.{', $env.'.join(missing)} but {'they are' if len(missing) > 1 else 'it is'} not set")

        _sync_workflow(wf, existing, creds_by_type,
                       subworkflow_ids=subworkflow_ids,
                       error_workflow_id=error_workflow_id, label=label,
                       tag_names=[package_name], existing_tags=existing_tags)


def sync_error_workflow(existing: dict[str, str],
                       creds_by_type: dict[str, dict],
                       existing_tags: dict[str, str] | None = None) -> str | None:
    """Sync the global error handler workflow and return its n8n ID."""
    if not ERROR_WORKFLOW_PATH.exists():
        return None
    wf = json.loads(ERROR_WORKFLOW_PATH.read_text())
    wf_id = _sync_workflow(wf, existing, creds_by_type,
                           label="Global Error Handler",
                           tag_names=["shared", "error-handler"],
                           existing_tags=existing_tags)
    return wf_id


def sync_retry_workflow(existing: dict[str, str],
                       creds_by_type: dict[str, dict],
                       error_workflow_id: str | None = None,
                       existing_tags: dict[str, str] | None = None) -> str | None:
    """Sync the retry failed workflows workflow and return its n8n ID."""
    if not RETRY_WORKFLOW_PATH.exists():
        return None
    wf = json.loads(RETRY_WORKFLOW_PATH.read_text())
    if error_workflow_id:
        _resolve_error_workflow(wf, error_workflow_id)
    wf_id = _sync_workflow(wf, existing, creds_by_type,
                           label="Retry Failed Workflows",
                           tag_names=["shared", "retry"],
                           existing_tags=existing_tags)
    return wf_id


def _publish_workflows(subworkflow_ids: dict[str, str],
                        packages: list[str],
                        existing: dict[str, str],
                        error_workflow_id: str | None = None,
                        retry_workflow_id: str | None = None,
                        version_name: str | None = None,
                        version_desc: str | None = None) -> None:
    """Publish workflows in dependency order (leaves first)."""
    # Build dependency graph for sub-workflows
    id_to_name = {v: k for k, v in subworkflow_ids.items()}
    deps: dict[str, set[str]] = {name: set() for name in subworkflow_ids}

    for json_file in _all_subworkflow_files():
        wf = json.loads(json_file.read_text())
        wf_name = wf.get("name", json_file.stem)
        if wf_name not in subworkflow_ids:
            continue
        # Find %%SUBWORKFLOW:X%% references
        text = json.dumps(wf)
        for match in SUBWORKFLOW_PLACEHOLDER_RE.finditer(text):
            ref_name = match.group(1)
            if ref_name != wf_name and ref_name in subworkflow_ids:
                deps[wf_name].add(ref_name)

    # Topological sort (Kahn's algorithm)
    in_degree = {name: 0 for name in deps}
    for name, dep_set in deps.items():
        for dep in dep_set:
            in_degree[name] += 1  # name depends on dep

    # Start with nodes that have no dependencies
    queue = [name for name, deg in in_degree.items() if deg == 0]
    ordered: list[str] = []
    while queue:
        queue.sort()  # deterministic order
        node = queue.pop(0)
        ordered.append(node)
        # Remove this node as a dependency
        for name, dep_set in deps.items():
            if node in dep_set:
                dep_set.remove(node)
                in_degree[name] -= 1
                if in_degree[name] == 0:
                    queue.append(name)

    publish_body: dict | None = None
    if version_name or version_desc:
        publish_body = {}
        if version_name:
            publish_body["name"] = version_name
        if version_desc:
            publish_body["description"] = version_desc

    # Publish error workflow first (must be active to receive errors)
    if error_workflow_id:
        try:
            api_request("POST", f"/workflows/{error_workflow_id}/activate",
                        publish_body)
            print(f"  Global Error Handler: published")
        except urllib.error.HTTPError as e:
            msg = e.read().decode() if hasattr(e, "read") else str(e)
            print(f"  Global Error Handler: FAILED — {msg}")

    # Publish retry workflow
    if retry_workflow_id:
        try:
            api_request("POST", f"/workflows/{retry_workflow_id}/activate",
                        publish_body)
            print(f"  Retry Failed Workflows: published")
        except urllib.error.HTTPError as e:
            msg = e.read().decode() if hasattr(e, "read") else str(e)
            print(f"  Retry Failed Workflows: FAILED — {msg}")

    # Publish sub-workflows in dependency order
    for name in ordered:
        wf_id = subworkflow_ids[name]
        try:
            api_request("POST", f"/workflows/{wf_id}/activate", publish_body)
            print(f"  {name}: published")
        except urllib.error.HTTPError as e:
            msg = e.read().decode() if hasattr(e, "read") else str(e)
            print(f"  {name}: FAILED — {msg}")

    # Publish package workflows last
    for pkg in packages:
        wf_paths = _package_workflow_paths(pkg)
        if not wf_paths:
            continue
        for wf_path in wf_paths:
            wf = json.loads(wf_path.read_text())
            wf_name = wf.get("name", wf_path.stem)
            wf_id = existing.get(wf_name)
            if not wf_id:
                continue
            label = pkg if len(wf_paths) == 1 else f"{pkg}/{wf_path.stem}"
            try:
                api_request("POST", f"/workflows/{wf_id}/activate", publish_body)
                print(f"  {label}: published")
            except urllib.error.HTTPError as e:
                msg = e.read().decode() if hasattr(e, "read") else str(e)
                print(f"  {label}: FAILED — {msg}")


def cmd_sync(args: argparse.Namespace) -> None:
    """Push local workflow JSON to n8n."""
    _require_api_key()

    packages = _discover_packages(args.packages or None)

    # Require version name and description when syncing a single package
    if len(packages) == 1 and not getattr(args, "no_publish", False) and not n8n_client.is_dev:
        missing = []
        if not getattr(args, "version_name", None):
            missing.append("-n/--version-name")
        if not getattr(args, "message", None):
            missing.append("-m/--message")
        if missing:
            print(f"Error: {' and '.join(missing)} required when syncing a "
                  f"single package. Provide a short version name (-n) and "
                  f"description (-m) for the published workflow version.")
            sys.exit(1)

    # Validate before syncing
    from validate_workflows import validate_file
    files: list[tuple[str, Path]] = []
    if ERROR_WORKFLOW_PATH.exists():
        files.append(("error-handler", ERROR_WORKFLOW_PATH))
    if RETRY_WORKFLOW_PATH.exists():
        files.append(("retry-handler", RETRY_WORKFLOW_PATH))
    for f in _all_subworkflow_files():
        files.append((f"subworkflow:{f.stem}", f))
    for pkg in packages:
        wf_paths = _package_workflow_paths(pkg)
        for wf_path in wf_paths:
            label = pkg if len(wf_paths) == 1 else f"{pkg}/{wf_path.stem}"
            files.append((label, wf_path))

    errors_found = False
    for label, path in files:
        errors = validate_file(path)
        if errors:
            if not errors_found:
                print("Validation errors:")
            errors_found = True
            print(f"\n  {label} ({_display_path(path)}):")
            for e in errors:
                print(f"  {e}")
    if errors_found:
        print("\nFix errors before syncing.\n")
        sys.exit(1)

    check_env_vars()

    existing = get_existing_workflow_ids()
    creds_by_type = get_credentials_by_type()
    existing_tags = _get_existing_tags()
    print(f"Found {len(existing)} existing workflow(s) and {len(creds_by_type)} credential type(s) in n8n\n")

    # Sync data tables first (so %%DATATABLE%% placeholders can resolve in all workflows)
    print("Syncing data tables:")
    sync_data_tables(args.packages or None)
    print()

    # Sync error workflow (so its ID can be set on all other workflows)
    print("Syncing error workflow:")
    error_workflow_id = sync_error_workflow(existing, creds_by_type,
                                           existing_tags)
    if not error_workflow_id:
        print("  (none found)")
    print()

    # Sync retry workflow
    print("Syncing retry workflow:")
    retry_workflow_id = sync_retry_workflow(existing, creds_by_type,
                                           error_workflow_id, existing_tags)
    if not retry_workflow_id:
        print("  (none found)")
    print()

    # Sync sub-workflows
    print("Syncing sub-workflows:")
    subworkflow_ids = sync_subworkflows(existing, creds_by_type, existing_tags,
                                       error_workflow_id=error_workflow_id)
    if not subworkflow_ids:
        print("  (none found)")
    print()

    if not packages:
        print("No packages with workflow files found.")
        return

    print(f"Syncing {len(packages)} package(s):")
    for pkg in packages:
        sync_package(pkg, existing, creds_by_type, subworkflow_ids,
                     existing_tags, error_workflow_id=error_workflow_id)

    no_publish = getattr(args, "no_publish", False) or n8n_client.is_dev
    if not no_publish:
        print("\nPublishing workflows:")
        _publish_workflows(
            subworkflow_ids, packages, existing,
            error_workflow_id=error_workflow_id,
            retry_workflow_id=retry_workflow_id,
            version_name=getattr(args, "version_name", None),
            version_desc=getattr(args, "message", None),
        )
    elif n8n_client.is_dev:
        print("\nSkipping publish (SCRIPTS_IS_DEV=TRUE).")

    ui_url = n8n_client.n8n_url.rstrip("/")
    print(f"\nDone. Open {ui_url} to test workflows in the n8n UI.")


# ---------------------------------------------------------------------------
# Validate command
# ---------------------------------------------------------------------------

def cmd_validate(args: argparse.Namespace) -> None:
    """Validate workflow JSON files for structural correctness."""
    from validate_workflows import validate_file

    files: list[tuple[str, Path]] = []

    if args.packages:
        pkgs = args.packages
    else:
        pkgs = [
            d.name for d in sorted(PACKAGES_DIR.iterdir())
            if d.is_dir() and _has_workflows(d)
        ]
    for pkg in pkgs:
        wf_paths = _package_workflow_paths(pkg)
        if not wf_paths:
            print(f"WARNING: no workflow files found for package '{pkg}'")
            continue
        for wf_path in wf_paths:
            label = pkg if len(wf_paths) == 1 else f"{pkg}/{wf_path.stem}"
            files.append((label, wf_path))

    # Always include subworkflows, templates, and shared workflows when no specific packages given
    if not args.packages:
        if ERROR_WORKFLOW_PATH.exists():
            files.append(("error-handler", ERROR_WORKFLOW_PATH))
        if RETRY_WORKFLOW_PATH.exists():
            files.append(("retry-handler", RETRY_WORKFLOW_PATH))
        for f in _all_subworkflow_files():
            files.append((f"subworkflow:{f.stem}", f))
        base = TEMPLATES_DIR / "workflow_base.json"
        if base.exists():
            files.append(("template:workflow_base", base))

    if not files:
        print("No workflow files found.")
        return

    total_errors = 0
    for label, path in files:
        errors = validate_file(path)
        if errors:
            print(f"\n{label} ({_display_path(path)}):")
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


# ---------------------------------------------------------------------------
# Export command
# ---------------------------------------------------------------------------

# Known sub-workflow names and their source files
def _subworkflow_source_map() -> dict[str, Path]:
    """Return {workflow_name: local_json_path} for sub-workflows."""
    result = {}
    for f in _all_subworkflow_files():
        wf = json.loads(f.read_text())
        result[wf.get("name", f.stem)] = f
    return result


def _package_source_map() -> dict[str, Path]:
    """Return {workflow_name: local_json_path} for package workflows.

    Walks every package directory and each workflow file within it
    (single `workflow.json` at root, or multiple `workflows/*.json`),
    keying by the workflow's `name` field so export can match on
    workflow name rather than package name.
    """
    result = {}
    for d in sorted(PACKAGES_DIR.iterdir()):
        if not d.is_dir():
            continue
        for wf_path in _package_workflow_paths(d.name):
            wf = json.loads(wf_path.read_text())
            result[wf.get("name", wf_path.stem)] = wf_path
    return result


def _export_workflow(wf: dict, dest: Path, id_to_name: dict[str, str],
                     dt_id_to_name: dict[str, str] | None = None,
                     package_dir: Path | None = None,
                     error_workflow_id: str | None = None) -> None:
    """Clean and write a workflow dict to a local file."""
    _clean_for_export(wf)
    _strip_credentials(wf)
    _restore_subworkflow_placeholders(wf, id_to_name)
    if dt_id_to_name:
        _restore_datatable_placeholders(wf, dt_id_to_name)
    if error_workflow_id:
        _restore_error_workflow_placeholder(wf, error_workflow_id)
    if package_dir:
        _restore_prompt_placeholders(wf, package_dir)
    _restore_config_placeholders(wf)
    dest.write_text(json.dumps(wf, indent=2) + "\n")


def cmd_export(args: argparse.Namespace) -> None:
    """Pull workflow JSON from n8n and write to local files."""
    _require_api_key()

    # Fetch all workflows from n8n (we need full data for export)
    all_workflows = get_existing_workflows()

    # Build id→name map for sub-workflow placeholder restoration
    subworkflow_sources = _subworkflow_source_map()
    subworkflow_names = set(subworkflow_sources.keys())
    id_to_name: dict[str, str] = {}
    for name, wf_data in all_workflows.items():
        if name in subworkflow_names:
            id_to_name[wf_data["id"]] = name

    # Build id→name map for data table placeholder restoration
    dt_ids = _get_data_table_ids()
    dt_id_to_name = {dt_id: name for name, dt_id in dt_ids.items()}

    # Find error workflow ID for placeholder restoration
    error_wf_name = None
    error_workflow_id = None
    if ERROR_WORKFLOW_PATH.exists():
        error_wf = json.loads(ERROR_WORKFLOW_PATH.read_text())
        error_wf_name = error_wf.get("name")
        if error_wf_name and error_wf_name in all_workflows:
            error_workflow_id = all_workflows[error_wf_name]["id"]

    package_sources = _package_source_map()
    exported = 0

    # Export error workflow
    if error_wf_name and not args.packages and not args.subworkflows:
        print("Exporting error workflow:")
        if error_wf_name in all_workflows:
            wf_id = all_workflows[error_wf_name]["id"]
            wf = api_request("GET", f"/workflows/{wf_id}")
            _export_workflow(wf, ERROR_WORKFLOW_PATH, id_to_name,
                             dt_id_to_name)
            print(f"  {error_wf_name} → {_display_path(ERROR_WORKFLOW_PATH)}")
            exported += 1
        else:
            print(f"  {error_wf_name}: not found in n8n, skipping")
        print()

    # Export retry workflow
    retry_wf_name = None
    if RETRY_WORKFLOW_PATH.exists():
        retry_wf = json.loads(RETRY_WORKFLOW_PATH.read_text())
        retry_wf_name = retry_wf.get("name")
    if retry_wf_name and not args.packages and not args.subworkflows:
        print("Exporting retry workflow:")
        if retry_wf_name in all_workflows:
            wf_id = all_workflows[retry_wf_name]["id"]
            wf = api_request("GET", f"/workflows/{wf_id}")
            _export_workflow(wf, RETRY_WORKFLOW_PATH, id_to_name,
                             dt_id_to_name,
                             error_workflow_id=error_workflow_id)
            print(f"  {retry_wf_name} → {_display_path(RETRY_WORKFLOW_PATH)}")
            exported += 1
        else:
            print(f"  {retry_wf_name}: not found in n8n, skipping")
        print()

    # Export sub-workflows
    if args.subworkflows or (not args.packages):
        print("Exporting sub-workflows:")
        for name, local_path in subworkflow_sources.items():
            if name not in all_workflows:
                print(f"  {name}: not found in n8n, skipping")
                continue
            wf_id = all_workflows[name]["id"]
            wf = api_request("GET", f"/workflows/{wf_id}")
            _export_workflow(wf, local_path, id_to_name, dt_id_to_name,
                             error_workflow_id=error_workflow_id)
            print(f"  {name} → {_display_path(local_path)}")
            exported += 1
        if not subworkflow_sources:
            print("  (none)")
        print()

    # Export package workflows
    if args.packages:
        targets = args.packages
    elif not args.subworkflows:
        targets = [
            d.name for d in sorted(PACKAGES_DIR.iterdir())
            if d.is_dir() and _has_workflows(d)
        ]
    else:
        targets = []

    if targets:
        print("Exporting packages:")
        for pkg_name in targets:
            wf_paths = _package_workflow_paths(pkg_name)
            if not wf_paths:
                print(f"  {pkg_name}: no local workflow files, skipping")
                continue
            for wf_path in wf_paths:
                # Find by matching the workflow name from local JSON
                local_wf = json.loads(wf_path.read_text())
                wf_name = local_wf.get("name", wf_path.stem)
                label = (pkg_name if len(wf_paths) == 1
                         else f"{pkg_name}/{wf_path.stem}")
                if wf_name not in all_workflows:
                    print(f"  {label}: workflow '{wf_name}' not found in n8n")
                    continue
                wf_id = all_workflows[wf_name]["id"]
                wf = api_request("GET", f"/workflows/{wf_id}")
                _export_workflow(wf, wf_path, id_to_name, dt_id_to_name,
                                 package_dir=PACKAGES_DIR / pkg_name,
                                 error_workflow_id=error_workflow_id)
                print(f"  {label} → {_display_path(wf_path)}")
                exported += 1

    print(f"\nExported {exported} workflow(s)")
    if exported:
        print("Run 'python tooling/n8n_sync.py validate' to check exported files.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="n8n_sync",
        description="Manage n8n workflows: sync, validate, and export.",
    )
    parser.add_argument("--prod", action="store_true",
                        help="Target production n8n (uses N8N_PROD_URL + N8N_PROD_API_KEY)")
    sub = parser.add_subparsers(dest="command")

    # sync
    p_sync = sub.add_parser("sync", help="Push local workflows to n8n")
    p_sync.add_argument("packages", nargs="*", help="Package names (default: all)")
    p_sync.add_argument("--no-publish", action="store_true",
                        help="Skip publishing after sync (for testing)")
    p_sync.add_argument("-n", "--version-name", type=str, default=None,
                        help="Version name for published workflows")
    p_sync.add_argument("-m", "--message", type=str, default=None,
                        help="Version description for published workflows")
    p_sync.set_defaults(func=cmd_sync)

    # validate
    p_val = sub.add_parser("validate", help="Check workflow JSON for errors")
    p_val.add_argument("packages", nargs="*", help="Package names (default: all)")
    p_val.set_defaults(func=cmd_validate)

    # export
    p_exp = sub.add_parser("export", help="Pull workflows from n8n to local files")
    p_exp.add_argument("packages", nargs="*", help="Package names (default: all)")
    p_exp.add_argument("--subworkflows", action="store_true",
                       help="Export only sub-workflows")
    p_exp.set_defaults(func=cmd_export)

    # reset-healing
    p_reset = sub.add_parser("reset-healing",
                             help="Clear healing state from the healer_state data table")
    p_reset.add_argument("--attempts-only", action="store_true",
                         help="Only clear attempt counts, keep error tracking")
    p_reset.add_argument("package", nargs="?", default=None,
                         help="Reset a specific package (default: all packages)")
    p_reset.set_defaults(func=cmd_reset_healing)

    # sync-tables
    p_synctables = sub.add_parser("sync-tables",
                                  help="Create data tables from package datatable.json schemas")
    p_synctables.add_argument("packages", nargs="*", help="Package names (default: all)")
    p_synctables.set_defaults(func=cmd_sync_tables)

    # setup-healer-table
    p_table = sub.add_parser("setup-healer-table",
                             help="Create the healer_state data table in n8n")
    p_table.set_defaults(func=cmd_setup_healer_table)

    # setup-error-table
    p_errtable = sub.add_parser("setup-error-table",
                                help="Create the workflow_errors data table in n8n")
    p_errtable.set_defaults(func=cmd_setup_error_table)

    # reset-errors
    p_reset_err = sub.add_parser("reset-errors",
                                 help="Clear state from the workflow_errors data table")
    p_reset_err.add_argument("workflow", nargs="?", default=None,
                             help="Reset a specific workflow name (default: all)")
    p_reset_err.set_defaults(func=cmd_reset_errors)

    return parser


def _find_data_table(name: str) -> str | None:
    """Find a data table by name, return its ID or None."""
    resp = api_request("GET", f"/data-tables?filter={urllib.parse.quote(json.dumps({'name': name}))}")
    tables = resp.get("data", [])
    return tables[0]["id"] if tables else None


def _get_table_rows(table_id: str, package_name: str | None = None) -> list[dict]:
    """Get rows from a data table, optionally filtered by package_name."""
    params = "?limit=100"
    if package_name:
        filt = json.dumps({"type": "and", "filters": [
            {"columnName": "package_name", "condition": "eq", "value": package_name}
        ]})
        params += f"&filter={urllib.parse.quote(filt)}"
    resp = api_request("GET", f"/data-tables/{table_id}/rows{params}")
    return resp.get("data", [])


def cmd_reset_healing(args):
    """Clear healing state from the healer_state data table."""
    _require_api_key()

    table_id = _find_data_table("healer_state")
    if not table_id:
        print("Error: 'healer_state' data table not found in n8n.")
        print("Create it first: python tooling/n8n_sync.py setup-healer-table")
        sys.exit(1)

    rows = _get_table_rows(table_id, args.package)
    if not rows:
        pkg_msg = f" for '{args.package}'" if args.package else ""
        print(f"No healing state found{pkg_msg}. Nothing to reset.")
        return

    for row in rows:
        pkg = row.get("package_name", "unknown")
        if args.attempts_only:
            # Clear attempts, keep error tracking
            filt = json.dumps({"type": "and", "filters": [
                {"columnName": "package_name", "condition": "eq", "value": pkg}
            ]})
            api_request("PATCH", f"/data-tables/{table_id}/rows/update", {
                "filter": json.loads(filt),
                "data": {"heal_attempts": "[]"},
            })
            print(f"  {pkg}: attempt counts cleared (error tracking preserved)")
        else:
            # Delete the row entirely
            filt = json.dumps({"type": "and", "filters": [
                {"columnName": "package_name", "condition": "eq", "value": pkg}
            ]})
            api_request("DELETE",
                        f"/data-tables/{table_id}/rows/delete?filter={urllib.parse.quote(filt)}")
            print(f"  {pkg}: all healing state cleared")

    label = "attempts" if args.attempts_only else "all state"
    pkg_msg = f" for '{args.package}'" if args.package else ""
    print(f"Reset complete: {label} cleared{pkg_msg} ({len(rows)} row(s))")


def cmd_setup_healer_table(args):
    """Create the healer_state data table in n8n."""
    _require_api_key()

    existing = _find_data_table("healer_state")
    if existing:
        print(f"Table 'healer_state' already exists (id: {existing})")
        return

    schema = next(t for t in FRAMEWORK_TABLES if t["name"] == "healer_state")
    table = api_request("POST", "/data-tables", {
        "name": schema["name"],
        "columns": schema["columns"],
    })
    print(f"Created 'healer_state' data table (id: {table['id']})")


def cmd_setup_error_table(args):
    """Create the workflow_errors data table in n8n."""
    _require_api_key()

    existing = _find_data_table("workflow_errors")
    if existing:
        print(f"Table 'workflow_errors' already exists (id: {existing})")
        return

    schema = next(t for t in FRAMEWORK_TABLES if t["name"] == "workflow_errors")
    table = api_request("POST", "/data-tables", {
        "name": schema["name"],
        "columns": schema["columns"],
    })
    print(f"Created 'workflow_errors' data table (id: {table['id']})")


def cmd_reset_errors(args):
    """Clear state from the workflow_errors data table."""
    _require_api_key()

    table_id = _find_data_table("workflow_errors")
    if not table_id:
        print("Error: 'workflow_errors' data table not found in n8n.")
        print("Create it first: python tooling/n8n_sync.py setup-error-table")
        sys.exit(1)

    rows = _get_table_rows(table_id)
    if args.workflow:
        rows = [r for r in rows if r.get("workflow_name") == args.workflow]

    if not rows:
        wf_msg = f" for '{args.workflow}'" if args.workflow else ""
        print(f"No error state found{wf_msg}. Nothing to reset.")
        return

    for row in rows:
        wf = row.get("workflow_name", "unknown")
        filt = json.dumps({"type": "and", "filters": [
            {"columnName": "error_message", "condition": "eq",
             "value": row.get("error_message", "")},
        ]})
        api_request("DELETE",
                    f"/data-tables/{table_id}/rows/delete?filter={urllib.parse.quote(filt)}")
        print(f"  {wf}: error state cleared ({row.get('error_message', '')[:60]})")

    wf_msg = f" for '{args.workflow}'" if args.workflow else ""
    print(f"Reset complete: {len(rows)} row(s) cleared{wf_msg}")


FRAMEWORK_TABLES = [
    {
        "name": "healer_state",
        "columns": [
            {"name": "package_name", "type": "string"},
            {"name": "error_type", "type": "string"},
            {"name": "first_seen", "type": "string"},
            {"name": "occurrence_count", "type": "number"},
            {"name": "heal_attempts", "type": "string"},
        ],
    },
    {
        "name": "workflow_errors",
        "columns": [
            {"name": "error_message", "type": "string"},
            {"name": "workflow_name", "type": "string"},
            {"name": "workflow_id", "type": "string"},
            {"name": "node_name", "type": "string"},
            {"name": "last_notified", "type": "string"},
            {"name": "occurrence_count", "type": "number"},
        ],
    },
]


def sync_data_tables(packages: list[str] | None = None) -> None:
    """Create framework and package data tables that don't already exist.

    Framework tables (healer_state, workflow_errors) are always ensured.
    Package tables are created from datatable.json schema files.
    """
    created = 0
    skipped = 0

    # Framework tables
    for schema in FRAMEWORK_TABLES:
        name = schema["name"]
        existing_id = _find_data_table(name)
        if existing_id:
            print(f"  {name}: already exists (id={existing_id})")
            skipped += 1
            continue
        table = api_request("POST", "/data-tables", {
            "name": name,
            "columns": schema["columns"],
        })
        print(f"  {name}: created (id={table['id']})")
        created += 1

    # Package tables
    dirs = sorted(PACKAGES_DIR.iterdir()) if not packages else [
        PACKAGES_DIR / p for p in packages
    ]

    for pkg_dir in dirs:
        dt_path = pkg_dir / "datatable.json"
        if not dt_path.exists():
            continue

        schema = json.loads(dt_path.read_text())
        name = schema["name"]
        existing_id = _find_data_table(name)
        if existing_id:
            print(f"  {name}: already exists (id={existing_id})")
            skipped += 1
            continue

        table = api_request("POST", "/data-tables", {
            "name": name,
            "columns": schema["columns"],
        })
        print(f"  {name}: created (id={table['id']})")
        created += 1

    if created == 0 and skipped == 0:
        print("  (no datatable.json files found)")
    elif created == 0:
        print(f"  All {skipped} table(s) already exist.")


def cmd_sync_tables(args: argparse.Namespace) -> None:
    """Create data tables from package datatable.json schemas."""
    _require_api_key()
    print("Syncing data tables:")
    sync_data_tables(args.packages or None)


def main():
    parser = build_parser()
    args = parser.parse_args()

    # Configure n8n client (must happen before any API calls)
    n8n_client.configure(prod=getattr(args, "prod", False))

    if not args.command:
        # Backward compat: bare invocation = sync
        args.packages = []
        args.command = "sync"
        args.func = cmd_sync

    args.func(args)


if __name__ == "__main__":
    main()
