"""Healer entry point — invokes Claude Code CLI to fix broken package scripts.

Called by the FastAPI server's /packages/{name}/heal endpoint.
Receives the package name and error JSON, runs Claude Code non-interactively,
and returns a structured result for n8n to process.
"""

import json
import logging
import os
import pwd
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

HEALER_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(HEALER_DIR.parent))
from shared.paths import ENGINE_ROOT, LOCAL_ROOT, PACKAGES_DIR

# Only one heal at a time — Claude Code touches the git working tree,
# so concurrent heals would conflict on branch operations and file edits.
_heal_lock = threading.Lock()

HEAL_TIMEOUT_SECONDS = 900  # 15 minutes


def _build_prompt(package_name: str, error: dict[str, Any]) -> str:
    """Build the Claude Code prompt for healing."""
    package_dir = PACKAGES_DIR / package_name

    return f"""You are healing a broken package script. Follow the heal-package skill instructions.

## Package
Name: {package_name}
Directory: {package_dir}

## Error
```json
{json.dumps(error, indent=2)}
```

## Instructions
1. Read {package_dir}/SPEC.md to understand the package
2. Read the failing script and existing fixtures
3. Connect to CloakBrowser and investigate the actual page
4. Diagnose what changed
5. Fix the script with minimal changes
6. Save new page data as a new fixture version
7. Update tests to cover the new fixture
8. Run tests and verify the fix works against the live site
9. If fixed: commit to branch heal/{package_name}/{error.get("type", "unknown")}
10. If not fixed after several iterations: report what was tried

IMPORTANT: Investigate before fixing. Do not guess.
IMPORTANT: Do NOT merge the heal branch to main. Only create the branch and commit. The caller handles merging after verifying tests pass."""


def _describe_stream_event(line: str) -> str | None:
    """Extract a human-readable description from a stream-json line.

    Returns None for events that should be silently accumulated (thinking,
    tool results) or that can't be parsed.
    """
    try:
        event = json.loads(line)
    except (json.JSONDecodeError, TypeError):
        return None

    etype = event.get("type")

    if etype == "result":
        text = event.get("result", "")
        if text:
            # Trim to a reasonable preview
            preview = text[:300].replace("\n", " ")
            return f"[result] {preview}"
        return "[result] (empty)"

    if etype == "assistant":
        msg = event.get("message", {})
        content = msg.get("content", [])
        if not isinstance(content, list):
            return None
        parts = []
        for block in content:
            btype = block.get("type")
            if btype == "text":
                text = block.get("text", "")
                if text.strip():
                    preview = text[:300].replace("\n", " ")
                    parts.append(f"[text] {preview}")
            elif btype == "tool_use":
                name = block.get("name", "?")
                inp = block.get("input", {})
                # Show the tool name and a brief hint of what it's doing
                if name in ("Read", "Glob", "Grep"):
                    target = inp.get("file_path") or inp.get("pattern") or ""
                    parts.append(f"[tool] {name}: {target}")
                elif name == "Bash":
                    cmd = inp.get("command", "")
                    parts.append(f"[tool] Bash: {cmd[:120]}")
                elif name == "Edit":
                    fp = inp.get("file_path", "")
                    parts.append(f"[tool] Edit: {fp}")
                elif name == "Write":
                    fp = inp.get("file_path", "")
                    parts.append(f"[tool] Write: {fp}")
                else:
                    parts.append(f"[tool] {name}")
            # Skip "thinking" blocks — too noisy
        if parts:
            return " | ".join(parts)
        return None

    # "user" type = tool results — skip (noisy), but note them at debug
    if etype == "user":
        return None

    return None


def _run_claude(cmd: list[str], preexec_fn=None) -> dict[str, Any]:
    """Run Claude Code with streaming output capture.

    Uses Popen to read stdout/stderr incrementally, logging parsed
    progress events so healing runs are visible in docker logs.

    Returns dict with exit_code, stdout, stderr.
    """
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(ENGINE_ROOT),
        preexec_fn=preexec_fn,
    )

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    start = time.monotonic()

    # Read stderr in a separate thread so we don't block on stdout
    def _read_stderr():
        assert proc.stderr is not None
        for line in proc.stderr:
            line = line.rstrip("\n")
            stderr_lines.append(line)
            logger.info("claude stderr: %s", line)

    stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
    stderr_thread.start()

    assert proc.stdout is not None
    last_log_time = start
    event_count = 0
    for line in proc.stdout:
        line = line.rstrip("\n")
        stdout_lines.append(line)
        event_count += 1
        elapsed = int(time.monotonic() - start)

        # Parse and log meaningful events
        desc = _describe_stream_event(line)
        if desc:
            logger.info("claude (%ds): %s", elapsed, desc)
            last_log_time = time.monotonic()
        else:
            # For unparseable/skipped events, emit a heartbeat every 60s
            if time.monotonic() - last_log_time > 60:
                logger.info("claude (%ds): ... working (%d events)", elapsed, event_count)
                last_log_time = time.monotonic()

        if time.monotonic() - start > HEAL_TIMEOUT_SECONDS:
            logger.info("Claude Code exceeded %ds timeout, terminating", HEAL_TIMEOUT_SECONDS)
            proc.kill()
            break

    # Wait for process and stderr thread to finish
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    stderr_thread.join(timeout=5)

    elapsed_s = int(time.monotonic() - start)
    stdout = "\n".join(stdout_lines)
    stderr = "\n".join(stderr_lines)

    if proc.returncode is None or proc.returncode < 0:
        logger.info("Claude Code killed after %ds", elapsed_s)
        return {"exit_code": -1, "stdout": stdout, "stderr": stderr, "timed_out": True}

    logger.info("Claude Code completed in %ds (%d events)", elapsed_s, event_count)
    return {"exit_code": proc.returncode, "stdout": stdout, "stderr": stderr, "timed_out": False}


def heal(package_name: str, error: dict[str, Any]) -> dict[str, Any]:
    """Run the healer for a package.

    Args:
        package_name: Name of the package to heal.
        error: The healable error JSON from the failed script run.

    Returns:
        Result dict with status 'healed' or 'heal_failed'.
    """
    package_dir = PACKAGES_DIR / package_name
    error_type = error.get("type", "unknown")

    logger.info(
        "Starting healing for package=%s error_type=%s", package_name, error_type
    )

    # --- Guard: only one heal at a time ---
    if not _heal_lock.acquire(blocking=False):
        logger.info("Another healing session is already running, rejecting request")
        return {
            "status": "heal_failed",
            "reason": "Another healing session is already in progress",
        }

    try:
        return _heal_locked(package_name, package_dir, error, error_type)
    finally:
        _heal_lock.release()


def _heal_locked(
    package_name: str,
    package_dir: Path,
    error: dict[str, Any],
    error_type: str,
) -> dict[str, Any]:
    """Core healing logic, called while holding _heal_lock."""

    # Validate package exists
    if not package_dir.exists():
        logger.info("Package directory not found: %s", package_dir)
        return {
            "status": "heal_failed",
            "reason": f"Package directory not found: {package_dir}",
        }

    # Build the prompt
    prompt = _build_prompt(package_name, error)

    # --- Pre-flight: resolve claude binary ---
    claude_bin = shutil.which("claude")
    if not claude_bin:
        logger.info("Claude Code CLI not found in PATH")
        return {
            "status": "heal_failed",
            "reason": "Claude Code CLI not found — is it installed?",
        }
    logger.info("Claude binary: %s", claude_bin)

    # --- Pre-flight: resolve healer user ---
    try:
        pw = pwd.getpwnam("healer")
        logger.info("Healer user: uid=%d gid=%d home=%s", pw.pw_uid, pw.pw_gid, pw.pw_dir)
    except KeyError:
        logger.info("User 'healer' not found — running as current user")
        pw = None

    # --- Pre-flight: git safe.directory ---
    if pw:
        for safe_dir in [ENGINE_ROOT, LOCAL_ROOT]:
            try:
                subprocess.run(
                    ["su", "healer", "-c",
                     f"git config --global --add safe.directory {safe_dir}"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                logger.debug("Set git safe.directory for healer user: %s", safe_dir)
            except subprocess.CalledProcessError as e:
                logger.info("Failed to set git safe.directory %s: %s", safe_dir, e.stderr.strip())

    # --- Record HEAD before running Claude ---
    head_before = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True, text=True, cwd=str(LOCAL_ROOT),
    ).stdout.strip()
    logger.debug("HEAD before healing: %s", head_before)

    # --- Run Claude Code ---
    cmd = [claude_bin, "--print", "--permission-mode", "bypassPermissions",
           "--verbose", "--output-format", "stream-json", prompt]
    logger.info(
        "Running: %s --print --verbose --output-format stream-json <prompt>",
        claude_bin,
    )

    def _demote_to_healer() -> None:
        """Pre-exec: drop to the 'healer' user."""
        if pw:
            os.setgid(pw.pw_gid)
            os.setuid(pw.pw_uid)
            os.environ["HOME"] = pw.pw_dir

    result = _run_claude(cmd, preexec_fn=_demote_to_healer if pw else None)

    stdout = result["stdout"].strip()
    stderr = result["stderr"].strip()

    logger.info(
        "Claude Code finished: exit_code=%d stdout=%d bytes stderr=%d bytes",
        result["exit_code"], len(stdout), len(stderr),
    )
    logger.debug("Claude stdout (last 1000): %s", stdout[-1000:])
    logger.debug("Claude stderr (last 1000): %s", stderr[-1000:])

    if result["timed_out"]:
        logger.info("Claude Code timed out after %d seconds", HEAL_TIMEOUT_SECONDS)
        return {
            "status": "heal_failed",
            "reason": f"Claude Code timed out after {HEAL_TIMEOUT_SECONDS}s",
            "output": stdout[-1000:] if stdout else stderr[-1000:],
        }

    if result["exit_code"] != 0:
        # Include both stdout and stderr — the error could be in either
        output_preview = stderr[-1000:] if stderr else stdout[-1000:]
        logger.info(
            "Claude Code failed (exit %d): %s", result["exit_code"], output_preview[:200]
        )
        return {
            "status": "heal_failed",
            "reason": f"Claude Code exited with code {result['exit_code']}",
            "output": output_preview,
        }

    # --- Extract final text from stream-json output ---
    # stream-json outputs one JSON object per line. The final assistant
    # message has type "result". Fall back to raw stdout if parsing fails.
    final_text = _extract_stream_result(stdout)

    # --- Check for heal branch ---
    branch_name = f"heal/{package_name}/{error_type}"
    logger.info("Checking for heal branch: %s", branch_name)

    branch_check = subprocess.run(
        ["git", "branch", "--list", branch_name],
        capture_output=True,
        text=True,
        cwd=str(LOCAL_ROOT),
    )

    if branch_check.stdout.strip():
        # Expected path: Claude created the heal branch
        commit_result = subprocess.run(
            ["git", "rev-parse", branch_name],
            capture_output=True, text=True, cwd=str(LOCAL_ROOT),
        )
        commit_hash = commit_result.stdout.strip()
        logger.info("Heal branch found: %s commit=%s", branch_name, commit_hash)

        merge_result = _try_merge(branch_name, package_name)
        if merge_result:
            _push_to_bare_repo()

        return {
            "status": "healed",
            "commit": commit_hash,
            "branch": branch_name,
            "merged": merge_result,
            "summary": final_text[-500:] if len(final_text) > 500 else final_text,
        }

    # Fallback: check if Claude committed directly to current branch
    head_after = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True, text=True, cwd=str(LOCAL_ROOT),
    ).stdout.strip()

    if head_after != head_before:
        logger.info(
            "No heal branch, but HEAD moved: %s → %s (Claude committed to current branch)",
            head_before[:8], head_after[:8],
        )
        _push_to_bare_repo()
        return {
            "status": "healed",
            "commit": head_after,
            "branch": None,
            "merged": True,
            "summary": final_text[-500:] if len(final_text) > 500 else final_text,
        }

    logger.info("No heal branch created and HEAD unchanged — Claude did not commit a fix")
    return {
        "status": "heal_failed",
        "reason": "Claude Code completed but no fix was committed",
        "output": final_text[-1000:] if len(final_text) > 1000 else final_text,
    }


def _extract_stream_result(raw_stdout: str) -> str:
    """Extract the final result text from stream-json output.

    stream-json outputs one JSON object per line. We look for the "result"
    event which contains the final assistant message. Falls back to raw
    stdout if parsing fails.
    """
    result_text = ""
    for line in raw_stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        # "result" event has the final message
        if event.get("type") == "result":
            result_text = event.get("result", "")
            break
        # "assistant" events have intermediate content
        if event.get("type") == "assistant":
            content = event.get("content", "")
            if isinstance(content, str):
                result_text = content
    return result_text or raw_stdout


def _push_to_bare_repo() -> None:
    """Push main to the local bare repo if mounted at /local-repo.

    In production, the bare repo is mounted from the NAS. Pushing ensures
    healer fixes persist across container restarts and are available for
    the developer to pull.
    """
    repo_dir = Path("/local-repo")
    if not (repo_dir / "HEAD").exists():
        return
    result = subprocess.run(
        ["git", "push", str(repo_dir), "main"],
        capture_output=True, text=True, cwd=str(LOCAL_ROOT),
    )
    if result.returncode == 0:
        logger.info("Pushed healed main to local bare repo")
    else:
        logger.warning("Failed to push to local bare repo: %s", result.stderr)


def _try_merge(branch_name: str, package_name: str) -> bool:
    """Try to merge the heal branch to main.

    Runs tests first. Only merges if tests pass.
    Returns True if merged successfully, False otherwise.
    """
    package_dir = PACKAGES_DIR / package_name
    test_dir = package_dir / "tests"

    # Run tests on the heal branch if tests exist
    if test_dir.exists():
        logger.info("Running tests for %s before merge", package_name)
        test_result = subprocess.run(
            ["python", "-m", "pytest", str(test_dir), "-v"],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(LOCAL_ROOT),
        )

        if test_result.returncode != 0:
            logger.info(
                "Tests failed on heal branch %s (exit %d), not merging",
                branch_name,
                test_result.returncode,
            )
            logger.debug("Test output: %s", test_result.stdout[-500:])
            return False

        logger.info("Tests passed for %s", package_name)

    # Merge to main
    try:
        subprocess.run(
            ["git", "checkout", "main"],
            capture_output=True,
            text=True,
            check=True,
            cwd=str(LOCAL_ROOT),
        )
        subprocess.run(
            ["git", "merge", branch_name, "--no-edit"],
            capture_output=True,
            text=True,
            check=True,
            cwd=str(LOCAL_ROOT),
        )
        logger.info("Successfully merged %s to main", branch_name)
        return True

    except subprocess.CalledProcessError as e:
        logger.info("Failed to merge %s: %s", branch_name, e.stderr)
        # Abort merge if it failed
        subprocess.run(
            ["git", "merge", "--abort"],
            capture_output=True,
            text=True,
            cwd=str(LOCAL_ROOT),
        )
        subprocess.run(
            ["git", "checkout", "main"],
            capture_output=True,
            text=True,
            cwd=str(LOCAL_ROOT),
        )
        return False


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python heal.py <package_name>", file=sys.stderr)
        print("  Reads error JSON from stdin", file=sys.stderr)
        sys.exit(1)

    logging.basicConfig(level=logging.DEBUG, stream=sys.stderr)

    pkg_name = sys.argv[1]
    error_json = json.load(sys.stdin)
    result = heal(pkg_name, error_json)
    json.dump(result, sys.stdout, indent=2)
    print()
