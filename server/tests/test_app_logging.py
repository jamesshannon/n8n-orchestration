"""Tests for API endpoint response structure (logs and metadata)."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from server import app as server_app
from server.app import app

client = TestClient(app)

PKG_NAME = "test_pkg"


@pytest.fixture(autouse=True)
def fake_packages(tmp_path, monkeypatch):
    """Create a fake package dir with scripts/main.py so validation passes."""
    pkg = tmp_path / PKG_NAME
    (pkg / "scripts").mkdir(parents=True)
    (pkg / "scripts" / "main.py").write_text("")
    monkeypatch.setattr(server_app, "PACKAGES_DIR", tmp_path)


class TestExecuteResponseStructure:
    """Test /execute endpoint returns logs and metadata."""

    @patch("server.app.run_script")
    def test_has_logs_and_metadata(self, mock_run):
        from server.runner import ScriptResult

        mock_run.return_value = ScriptResult(
            script_response={"status": "success", "data": {}},
            logs=["INFO:script:doing work"],
            duration_ms=150,
            exit_code=0,
        )

        resp = client.post(f"/packages/{PKG_NAME}/execute")
        assert resp.status_code == 200
        body = resp.json()

        assert "script_response" in body
        assert "logs" in body
        assert "metadata" in body

    @patch("server.app.run_script")
    def test_metadata_fields(self, mock_run):
        from server.runner import ScriptResult

        mock_run.return_value = ScriptResult(
            script_response={"status": "success", "data": {}},
            logs=[],
            duration_ms=42,
            exit_code=0,
        )

        resp = client.post(f"/packages/{PKG_NAME}/execute")
        meta = resp.json()["metadata"]

        assert "timestamp" in meta
        assert "duration_ms" in meta
        assert meta["package"] == PKG_NAME
        assert "exit_code" in meta

    @patch("server.app.run_script")
    def test_script_stderr_in_logs(self, mock_run):
        from server.runner import ScriptResult

        mock_run.return_value = ScriptResult(
            script_response={"status": "success", "data": {}},
            logs=["INFO:script:line from stderr"],
            duration_ms=10,
            exit_code=0,
        )

        resp = client.post(f"/packages/{PKG_NAME}/execute")
        logs = resp.json()["logs"]

        # Script stderr logs are present in the response
        assert "INFO:script:line from stderr" in logs


class TestHealResponseStructure:
    """Test /heal endpoint returns heal_response, logs, and metadata."""

    @patch("healer.heal.heal")
    def test_has_heal_response_logs_metadata(self, mock_heal):
        mock_heal.return_value = {
            "status": "heal_failed",
            "reason": "test failure",
        }

        resp = client.post(
            f"/packages/{PKG_NAME}/heal",
            json={"error": {"type": "test", "message": "test"}},
        )
        assert resp.status_code == 200
        body = resp.json()

        assert "heal_response" in body
        assert "logs" in body
        assert "metadata" in body

    @patch("healer.heal.heal")
    def test_heal_response_contains_result(self, mock_heal):
        mock_heal.return_value = {
            "status": "heal_failed",
            "reason": "Claude Code exited with code 1",
            "output": "some error",
        }

        resp = client.post(
            f"/packages/{PKG_NAME}/heal",
            json={"error": {"type": "selector_not_found", "message": "oops"}},
        )
        body = resp.json()

        assert body["heal_response"]["status"] == "heal_failed"
        assert body["heal_response"]["reason"] == "Claude Code exited with code 1"

    @patch("healer.heal.heal")
    def test_metadata_fields(self, mock_heal):
        mock_heal.return_value = {"status": "heal_failed", "reason": "test"}

        resp = client.post(
            f"/packages/{PKG_NAME}/heal",
            json={"error": {"type": "test_type", "message": "msg"}},
        )
        meta = resp.json()["metadata"]

        assert "timestamp" in meta
        assert "duration_ms" in meta
        assert meta["package"] == PKG_NAME
        assert meta["error_type"] == "test_type"

    @patch("healer.heal.heal")
    def test_logs_is_list(self, mock_heal):
        """Logs field should always be a list."""
        mock_heal.return_value = {"status": "heal_failed", "reason": "test"}

        resp = client.post(
            f"/packages/{PKG_NAME}/heal",
            json={"error": {"type": "test", "message": "test"}},
        )
        assert isinstance(resp.json()["logs"], list)


class TestHealEndpoint404:
    """Test /heal with invalid package."""

    def test_unknown_package_returns_404(self):
        resp = client.post(
            "/packages/nonexistent_pkg/heal",
            json={"error": {"type": "test", "message": "test"}},
        )
        assert resp.status_code == 404
