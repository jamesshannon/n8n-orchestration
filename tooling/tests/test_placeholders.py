"""Tests for n8n_sync placeholder resolve/restore functions.

Focused on the %%CONFIG:filename.json%% placeholder added to support
workflow-only packages that want to read static repo-level config
(unit maps, entity names, etc.) from inside Code nodes.
"""

import json
from pathlib import Path

import pytest

# Import the module under test. It lives in tooling/ which isn't a package,
# so we import by path.
import importlib.util

_SYNC_PATH = Path(__file__).resolve().parent.parent / "n8n_sync.py"
_spec = importlib.util.spec_from_file_location("n8n_sync", _SYNC_PATH)
n8n_sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(n8n_sync)


@pytest.fixture
def fake_config_dir(tmp_path, monkeypatch):
    """Redirect n8n_sync.CONFIG_DIR to a tmp dir."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    monkeypatch.setattr(n8n_sync, "LOCAL_CONFIG_DIR", cfg)
    return cfg


def _make_code_node(js: str) -> dict:
    """Build a minimal workflow dict with one Code node containing the given JS."""
    return {
        "name": "Test",
        "nodes": [
            {
                "id": "code-1",
                "name": "Code",
                "type": "n8n-nodes-base.code",
                "position": [0, 0],
                "parameters": {"jsCode": js},
                "typeVersion": 2,
            }
        ],
        "connections": {},
    }


# ---------------------------------------------------------------------------
# _resolve_config_includes
# ---------------------------------------------------------------------------


def test_resolve_inlines_compact_json(fake_config_dir):
    (fake_config_dir / "units.json").write_text(
        json.dumps({"main": {"thermostat": "climate.t9"}}, indent=2)
    )
    wf = _make_code_node("const units = %%CONFIG:units.json%%;\nreturn [];")

    n8n_sync._resolve_config_includes(wf)

    js = wf["nodes"][0]["parameters"]["jsCode"]
    assert "%%CONFIG:" not in js
    # Inlined as compact JSON, regardless of pretty-printing in the source file
    assert 'const units = {"main":{"thermostat":"climate.t9"}};' in js


def test_resolve_nested_object_round_trips_as_js_literal(fake_config_dir):
    cfg = {
        "main": {
            "min_temp_c": 19,
            "patterns": ["^Maria", "^\\d{2}/\\d{2}"],
            "nested": {"a": 1, "b": None},
        }
    }
    (fake_config_dir / "units.json").write_text(json.dumps(cfg))
    wf = _make_code_node("const u = %%CONFIG:units.json%%;")

    n8n_sync._resolve_config_includes(wf)

    js = wf["nodes"][0]["parameters"]["jsCode"]
    # Extract the literal and re-parse it to confirm it survived escaping.
    literal = js[len("const u = ") : -1]
    assert json.loads(literal) == cfg


def test_resolve_missing_file_leaves_placeholder(fake_config_dir, capsys):
    wf = _make_code_node("const u = %%CONFIG:missing.json%%;")

    n8n_sync._resolve_config_includes(wf)

    assert "%%CONFIG:missing.json%%" in wf["nodes"][0]["parameters"]["jsCode"]
    out = capsys.readouterr().out
    assert "WARNING" in out
    assert "missing.json" in out


def test_resolve_invalid_json_leaves_placeholder(fake_config_dir, capsys):
    (fake_config_dir / "bad.json").write_text("{not json")
    wf = _make_code_node("const u = %%CONFIG:bad.json%%;")

    n8n_sync._resolve_config_includes(wf)

    assert "%%CONFIG:bad.json%%" in wf["nodes"][0]["parameters"]["jsCode"]
    out = capsys.readouterr().out
    assert "WARNING" in out


def test_resolve_no_placeholder_is_noop(fake_config_dir):
    wf = _make_code_node("return [{json: {}}];")
    original = json.dumps(wf)

    n8n_sync._resolve_config_includes(wf)

    assert json.dumps(wf) == original


# ---------------------------------------------------------------------------
# _restore_config_placeholders
# ---------------------------------------------------------------------------


def test_restore_compact_inlined_json(fake_config_dir):
    cfg = {"main": {"thermostat": "climate.t9", "min_temp_c": 19}}
    (fake_config_dir / "units.json").write_text(json.dumps(cfg, indent=2))
    compact = json.dumps(cfg, separators=(",", ":"))
    wf = _make_code_node(f"const u = {compact};\nreturn [];")

    n8n_sync._restore_config_placeholders(wf)

    js = wf["nodes"][0]["parameters"]["jsCode"]
    assert "%%CONFIG:units.json%%" in js
    assert compact not in js


def test_restore_leaves_mismatched_content_alone(fake_config_dir):
    (fake_config_dir / "units.json").write_text(
        json.dumps({"main": {"thermostat": "climate.t9"}})
    )
    # Inlined content differs from the file — simulates a UI edit
    wf = _make_code_node(
        'const u = {"main":{"thermostat":"climate.EDITED"}};'
    )

    n8n_sync._restore_config_placeholders(wf)

    js = wf["nodes"][0]["parameters"]["jsCode"]
    assert "%%CONFIG:" not in js
    assert "climate.EDITED" in js


def test_restore_empty_config_dir_is_noop(fake_config_dir):
    wf = _make_code_node('const u = {"x":1};')
    original = json.dumps(wf)

    n8n_sync._restore_config_placeholders(wf)

    assert json.dumps(wf) == original


def test_restore_skips_trivial_config_content(fake_config_dir):
    """An empty {} config must not match unrelated empty objects in the workflow.

    Regression: `{}` used to get replaced with `%%CONFIG:empty.json%%`
    everywhere — including inside "parameters": {}, which broke the JSON
    round-trip.
    """
    (fake_config_dir / "empty.json").write_text("{}")
    (fake_config_dir / "short.json").write_text('{"a":1}')
    wf = _make_code_node("return [{json: {}}];")
    # Workflow has plenty of empty objects in its structure.
    original = json.dumps(wf)

    n8n_sync._restore_config_placeholders(wf)

    # No substitution happened — trivial content is skipped.
    assert json.dumps(wf) == original
    assert "%%CONFIG:" not in json.dumps(wf)


# ---------------------------------------------------------------------------
# Round-trip
# ---------------------------------------------------------------------------


def test_resolve_then_restore_round_trip(fake_config_dir):
    cfg = {
        "main": {
            "thermostat": "climate.t9",
            "min_temp_c": 19,
            "max_temp_c": 24,
            "lock_sensor": "sensor.front_door",
        },
        "adu": {
            "thermostat": "climate.adu",
            "min_temp_c": 19,
            "max_temp_c": 24,
        },
    }
    (fake_config_dir / "units.json").write_text(json.dumps(cfg, indent=2))

    original_js = "const units = %%CONFIG:units.json%%;\nreturn [];"
    wf = _make_code_node(original_js)
    original = json.dumps(wf)

    n8n_sync._resolve_config_includes(wf)
    assert "%%CONFIG:" not in json.dumps(wf)

    n8n_sync._restore_config_placeholders(wf)
    assert json.dumps(wf) == original
