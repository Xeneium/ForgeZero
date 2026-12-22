"""Run the trusted sandbox probe before enabling generated-code execution."""

import json
import re
import subprocess
import sys
from pathlib import Path

from forgezero.paths import resolve_workspace_path
from forgezero.sandbox import _clean_host_env


def verify_current_sandbox(root: Path, image: str) -> str:
    """Run the trusted isolation probes before enabling candidate execution."""
    probe = resolve_workspace_path("scripts/sandbox/verify_sandbox.py", root)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}", image):
        raise ValueError("Invalid Docker image reference.")
    safe_env = _clean_host_env()
    inspect = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        cwd=root,
        capture_output=True,
        check=False,
        timeout=10,
        shell=False,
        env=safe_env,
    )
    image_id = inspect.stdout.decode("ascii", errors="replace").strip()
    if inspect.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise RuntimeError("Docker cannot resolve the trusted sandbox image.")
    proc = subprocess.run(
        [sys.executable, str(probe), "--confirm-live-docker", "--image", image_id],
        cwd=root,
        capture_output=True,
        check=False,
        timeout=180,
        shell=False,
        env=safe_env,
    )
    try:
        report = json.loads(proc.stdout)
    except (ValueError, TypeError) as exc:
        raise RuntimeError("Sandbox verification probe returned invalid JSON.") from exc
    if not isinstance(report, dict):
        raise RuntimeError("Sandbox verification probe returned a non-object JSON payload.")
    checks = report.get("checks", {})
    digest = checks.get("base_image_digest", {}).get("image_id", "")
    required = {
        "docker_daemon",
        "base_image_digest",
        "python_version",
        "isolation_suite",
        "output_bounding",
        "timeout_and_cleanup",
    }
    if (
        proc.returncode
        or report.get("status") != "LIVE_VERIFIED"
        or not required.issubset(checks)
        or any(check.get("status") != "PASS" for check in checks.values())
        or digest != image_id
        or not checks.get("isolation_suite", {}).get("gpu_flags_omitted")
    ):
        raise RuntimeError("Current Docker isolation or image identity could not be verified.")
    return digest
