"""Tests for the HTTP state stage/read endpoints on the FastAPI server.

These endpoints exist for workflow-only packages whose n8n workflow reads
and stages state directly, without going through a Python script. They are
thin wrappers over `shared.state` — the exhaustive token/race tests live in
`test_state.py`.
"""

import json

import pytest
from fastapi.testclient import TestClient

from server import app as server_app
from shared import state as state_mod


@pytest.fixture
def fake_packages(tmp_path, monkeypatch):
    """Redirect both server.app and shared.state to a tmp packages dir.

    Creates one empty package `demo` so `_validate_package` passes.
    """
    (tmp_path / "demo" / "state").mkdir(parents=True)
    monkeypatch.setattr(server_app, "PACKAGES_DIR", tmp_path)
    monkeypatch.setattr(state_mod, "PACKAGES_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def client():
    return TestClient(server_app.app)


# ---------------------------------------------------------------------------
# GET /packages/{name}/state
# ---------------------------------------------------------------------------


def test_get_state_empty_when_no_file(fake_packages, client):
    resp = client.get("/packages/demo/state")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"package": "demo", "has_state": False, "state": {}}


def test_get_state_returns_committed(fake_packages, client):
    state_mod.write_state("demo", {"last_run": "2026-04-10", "count": 3})

    resp = client.get("/packages/demo/state")
    assert resp.status_code == 200
    body = resp.json()
    assert body["package"] == "demo"
    assert body["has_state"] is True
    assert body["state"] == {"last_run": "2026-04-10", "count": 3}


def test_get_state_unknown_package_404(fake_packages, client):
    resp = client.get("/packages/nope/state")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /packages/{name}/state/stage
# ---------------------------------------------------------------------------


def test_stage_writes_pending(fake_packages, client):
    resp = client.post(
        "/packages/demo/state/stage",
        json={"execution_id": "exec-1", "state": {"x": 1}},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"status": "ok", "package": "demo", "execution_id": "exec-1"}

    pending = json.loads(state_mod.get_pending_path("demo").read_text())
    assert pending["execution_id"] == "exec-1"
    assert pending["state"] == {"x": 1}


def test_stage_overwrites_prior_pending(fake_packages, client):
    client.post(
        "/packages/demo/state/stage",
        json={"execution_id": "exec-1", "state": {"x": 1}},
    )
    client.post(
        "/packages/demo/state/stage",
        json={"execution_id": "exec-2", "state": {"x": 2}},
    )

    pending = json.loads(state_mod.get_pending_path("demo").read_text())
    assert pending["execution_id"] == "exec-2"
    assert pending["state"] == {"x": 2}


def test_stage_then_commit_promotes(fake_packages, client):
    client.post(
        "/packages/demo/state/stage",
        json={"execution_id": "exec-1", "state": {"x": 1}},
    )

    commit = client.post("/packages/demo/state/commit/exec-1")
    assert commit.status_code == 200
    assert commit.json()["committed"] is True

    # State is now visible via the GET endpoint
    resp = client.get("/packages/demo/state")
    assert resp.json() == {
        "package": "demo",
        "has_state": True,
        "state": {"x": 1},
    }


def test_stage_rejects_missing_execution_id(fake_packages, client):
    resp = client.post(
        "/packages/demo/state/stage",
        json={"state": {"x": 1}},
    )
    assert resp.status_code == 422  # pydantic validation error


def test_stage_unknown_package_404(fake_packages, client):
    resp = client.post(
        "/packages/nope/state/stage",
        json={"execution_id": "exec-1", "state": {"x": 1}},
    )
    assert resp.status_code == 404
