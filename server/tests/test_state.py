"""Tests for shared.state pending/promote helpers."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from shared import state as state_mod


@pytest.fixture
def fake_packages_dir(tmp_path, monkeypatch):
    """Redirect PACKAGES_DIR to a temp dir and create one fake package."""
    pkg = tmp_path / "demo"
    (pkg / "state").mkdir(parents=True)
    monkeypatch.setattr(state_mod, "PACKAGES_DIR", tmp_path)
    return tmp_path


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text())


# ---------------------------------------------------------------------------
# stage_pending
# ---------------------------------------------------------------------------


def test_stage_pending_writes_payload(fake_packages_dir):
    state_mod.stage_pending("demo", "exec-1", {"x": 1})

    pending = _read_json(state_mod.get_pending_path("demo"))
    assert pending["execution_id"] == "exec-1"
    assert pending["state"] == {"x": 1}
    assert "staged_at" in pending


def test_stage_pending_overwrites_prior(fake_packages_dir):
    state_mod.stage_pending("demo", "exec-1", {"x": 1})
    state_mod.stage_pending("demo", "exec-2", {"x": 2})

    pending = _read_json(state_mod.get_pending_path("demo"))
    assert pending["execution_id"] == "exec-2"
    assert pending["state"] == {"x": 2}


# ---------------------------------------------------------------------------
# stage convenience helper
# ---------------------------------------------------------------------------


def test_stage_noop_without_execution_id(fake_packages_dir):
    state_mod.stage({"package_name": "demo"}, {"x": 1})
    assert not state_mod.get_pending_path("demo").exists()


def test_stage_noop_without_package_name(fake_packages_dir):
    state_mod.stage({"execution_id": "exec-1"}, {"x": 1})
    assert not state_mod.get_pending_path("demo").exists()


def test_stage_writes_when_both_present(fake_packages_dir):
    state_mod.stage(
        {"package_name": "demo", "execution_id": "exec-1"}, {"x": 1}
    )
    pending = _read_json(state_mod.get_pending_path("demo"))
    assert pending["execution_id"] == "exec-1"
    assert pending["state"] == {"x": 1}


# ---------------------------------------------------------------------------
# promote_pending
# ---------------------------------------------------------------------------


def test_promote_no_pending(fake_packages_dir):
    result = state_mod.promote_pending("demo", "exec-1")
    assert result == {"committed": False, "reason": "no_pending"}
    assert not state_mod.get_state_path("demo").exists()


def test_promote_token_match_commits_and_clears_pending(fake_packages_dir):
    state_mod.stage_pending("demo", "exec-1", {"x": 1})
    result = state_mod.promote_pending("demo", "exec-1")

    assert result == {"committed": True, "reason": "committed"}
    assert _read_json(state_mod.get_state_path("demo")) == {"x": 1}
    assert not state_mod.get_pending_path("demo").exists()


def test_promote_token_mismatch_refuses(fake_packages_dir):
    state_mod.stage_pending("demo", "exec-2", {"x": 2})
    result = state_mod.promote_pending("demo", "exec-1")

    assert result == {"committed": False, "reason": "token_mismatch"}
    # State.json untouched
    assert not state_mod.get_state_path("demo").exists()
    # Pending still present (the rightful owner can still commit it)
    pending = _read_json(state_mod.get_pending_path("demo"))
    assert pending["execution_id"] == "exec-2"


def test_promote_invalid_pending(fake_packages_dir):
    state_mod.get_pending_path("demo").write_text("not json{")
    result = state_mod.promote_pending("demo", "exec-1")
    assert result == {"committed": False, "reason": "invalid_pending"}


def test_race_scenario_late_commit_refused(fake_packages_dir):
    """Run A stages, Run B overwrites, Run B fails, Run A commits → refused."""
    # Initial committed state
    state_mod.write_state("demo", {"seen": ["a"]})

    # Run A stages
    state_mod.stage_pending("demo", "exec-A", {"seen": ["a"]})
    # Run B stages (newer observation), overwriting A
    state_mod.stage_pending("demo", "exec-B", {"seen": ["a", "b"]})
    # Run B fails — does NOT call promote
    # Run A succeeds and tries to commit with its own token
    result = state_mod.promote_pending("demo", "exec-A")

    # Refused — Run A doesn't own the current pending
    assert result["committed"] is False
    assert result["reason"] == "token_mismatch"
    # State.json is unchanged from before either run
    assert _read_json(state_mod.get_state_path("demo")) == {"seen": ["a"]}


def test_race_scenario_b_commits_first_then_a_noops(fake_packages_dir):
    """Out-of-order success: B commits → A's commit becomes a no-op."""
    state_mod.stage_pending("demo", "exec-A", {"seen": ["a"]})
    state_mod.stage_pending("demo", "exec-B", {"seen": ["a", "b"]})

    # B commits successfully
    r1 = state_mod.promote_pending("demo", "exec-B")
    assert r1["committed"] is True

    # A then tries to commit — pending is gone
    r2 = state_mod.promote_pending("demo", "exec-A")
    assert r2 == {"committed": False, "reason": "no_pending"}

    # Final state is B's observation
    assert _read_json(state_mod.get_state_path("demo")) == {"seen": ["a", "b"]}
