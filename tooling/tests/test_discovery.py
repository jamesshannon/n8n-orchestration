"""Tests for n8n_sync package + workflow discovery.

Covers the single `workflow.json` (flat) layout and the multi-workflow
`workflows/*.json` subdirectory layout, plus the backward-compat
discovery helpers.
"""

import importlib.util
import json
from pathlib import Path

import pytest


_SYNC_PATH = Path(__file__).resolve().parent.parent / "n8n_sync.py"
_spec = importlib.util.spec_from_file_location("n8n_sync", _SYNC_PATH)
n8n_sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(n8n_sync)


@pytest.fixture
def fake_packages_dir(tmp_path, monkeypatch):
    """Redirect n8n_sync.PACKAGES_DIR to a tmp dir and return it."""
    pkgs = tmp_path / "packages"
    pkgs.mkdir()
    monkeypatch.setattr(n8n_sync, "PACKAGES_DIR", pkgs)
    return pkgs


def _make_flat_package(pkgs_dir: Path, name: str) -> Path:
    pkg = pkgs_dir / name
    pkg.mkdir()
    wf = pkg / "workflow.json"
    wf.write_text(json.dumps({"name": name, "nodes": [], "connections": {}}))
    return pkg


def _make_multi_package(pkgs_dir: Path, name: str,
                        workflow_names: list[str]) -> Path:
    pkg = pkgs_dir / name
    pkg.mkdir()
    wf_dir = pkg / "workflows"
    wf_dir.mkdir()
    for wf_name in workflow_names:
        (wf_dir / f"{wf_name}.json").write_text(
            json.dumps({"name": f"{name} {wf_name}",
                        "nodes": [], "connections": {}})
        )
    return pkg


# ---------------------------------------------------------------------------
# _package_workflow_paths
# ---------------------------------------------------------------------------


def test_flat_package_returns_single_workflow(fake_packages_dir):
    _make_flat_package(fake_packages_dir, "demo")

    paths = n8n_sync._package_workflow_paths("demo")

    assert len(paths) == 1
    assert paths[0].name == "workflow.json"


def test_multi_package_returns_sorted_workflows(fake_packages_dir):
    _make_multi_package(fake_packages_dir, "hvac", ["on", "off"])

    paths = n8n_sync._package_workflow_paths("hvac")

    assert [p.name for p in paths] == ["off.json", "on.json"]


def test_multi_package_ignores_flat_workflow_json(fake_packages_dir):
    """If `workflows/` dir exists, the flat workflow.json is ignored.

    A package is either single-file or multi-file, never a mix — this
    keeps the layout unambiguous.
    """
    pkg = _make_multi_package(fake_packages_dir, "hvac", ["on"])
    # Stray flat file from an earlier refactor.
    (pkg / "workflow.json").write_text(
        json.dumps({"name": "stray", "nodes": [], "connections": {}})
    )

    paths = n8n_sync._package_workflow_paths("hvac")

    assert [p.name for p in paths] == ["on.json"]


def test_package_with_no_workflows_returns_empty(fake_packages_dir):
    pkg = fake_packages_dir / "empty"
    pkg.mkdir()

    assert n8n_sync._package_workflow_paths("empty") == []


# ---------------------------------------------------------------------------
# _has_workflows
# ---------------------------------------------------------------------------


def test_has_workflows_flat(fake_packages_dir):
    pkg = _make_flat_package(fake_packages_dir, "demo")
    assert n8n_sync._has_workflows(pkg) is True


def test_has_workflows_multi(fake_packages_dir):
    pkg = _make_multi_package(fake_packages_dir, "hvac", ["on"])
    assert n8n_sync._has_workflows(pkg) is True


def test_has_workflows_empty_workflows_dir(fake_packages_dir):
    pkg = fake_packages_dir / "empty"
    pkg.mkdir()
    (pkg / "workflows").mkdir()
    assert n8n_sync._has_workflows(pkg) is False


def test_has_workflows_no_files(fake_packages_dir):
    pkg = fake_packages_dir / "empty"
    pkg.mkdir()
    assert n8n_sync._has_workflows(pkg) is False


# ---------------------------------------------------------------------------
# _discover_packages
# ---------------------------------------------------------------------------


def test_discover_finds_both_layouts(fake_packages_dir):
    _make_flat_package(fake_packages_dir, "my_scraper")
    _make_multi_package(fake_packages_dir, "hvac", ["on", "off"])
    # Directory without any workflow files should be skipped.
    (fake_packages_dir / "empty").mkdir()

    assert n8n_sync._discover_packages() == ["hvac", "my_scraper"]


def test_discover_honors_explicit_names(fake_packages_dir):
    _make_flat_package(fake_packages_dir, "a")
    _make_flat_package(fake_packages_dir, "b")

    assert n8n_sync._discover_packages(["b"]) == ["b"]


# ---------------------------------------------------------------------------
# _package_source_map
# ---------------------------------------------------------------------------


def test_source_map_keys_on_workflow_name(fake_packages_dir):
    _make_flat_package(fake_packages_dir, "my_scraper")
    _make_multi_package(fake_packages_dir, "hvac", ["on", "off"])

    source_map = n8n_sync._package_source_map()

    # Flat packages: keyed by the JSON `name` field (matches prior behavior).
    assert "my_scraper" in source_map
    assert source_map["my_scraper"].name == "workflow.json"

    # Multi-workflow packages: each file contributes its own key.
    assert "hvac on" in source_map
    assert "hvac off" in source_map
    assert source_map["hvac on"].name == "on.json"
    assert source_map["hvac off"].name == "off.json"
