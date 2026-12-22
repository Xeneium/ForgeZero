"""Read-only reproducible setup and readiness diagnostic CLI (Phase 10)."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from forgezero.agents.roles import AgentRole, default_team_specs
from forgezero.band.credentials import CredentialStore
from forgezero.env import diagnose_env_key, read_dotenv_filtered
from forgezero.paths import resolve_workspace_path
from forgezero.reliability.limits import list_forgezero_containers
from forgezero.sandbox import _clean_host_env
from forgezero.sandbox_policy import SandboxPolicy

_REQUIRED_GITIGNORE_RULES = (
    ".env",
    ".forgezero/",
    ".uv_cache/",
    ".pytest_tmp/",
    "*.secret.json",
    "*.db",
    "*.sqlite*",
)


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"check": name, "status": status, "detail": detail}


def run_doctor(
    *,
    workspace_root: Path,
    dotenv_rel: str = ".env",
    check_docker: bool = False,
    docker_image: str = "forgezero-sandbox:phase1",
) -> dict[str, Any]:
    """Run read-only environment, security, lockfile, credential, and Docker checks."""
    checks: list[dict[str, str]] = []

    # 1. Python 3.13 & project-local .venv
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info.major == 3 and sys.version_info.minor == 13
    checks.append(_check("python_3_13", "PASS" if py_ok else "FAIL", f"Python {py_ver}"))

    venv_dir = workspace_root / ".venv"
    in_workspace_venv = venv_dir.is_dir() and Path(sys.prefix).resolve().is_relative_to(
        workspace_root.resolve()
    )
    checks.append(
        _check(
            "project_venv",
            "PASS" if in_workspace_venv else "WARN",
            "Active interpreter inside .venv" if in_workspace_venv else "Not running from .venv",
        )
    )

    # 2. uv & uv.lock check
    uv_bin = shutil.which("uv")
    if uv_bin:
        try:
            safe_env = _clean_host_env()
            ver_proc = subprocess.run(
                ["uv", "--version"],
                capture_output=True,
                timeout=5.0,
                shell=False,
                env=safe_env,
            )
            uv_ver = (ver_proc.stdout or b"").decode("utf-8", errors="replace").strip()
            lock_proc = subprocess.run(
                ["uv", "lock", "--check"],
                cwd=workspace_root,
                capture_output=True,
                timeout=15.0,
                shell=False,
                env={**safe_env, "UV_CACHE_DIR": str(workspace_root / ".uv_cache")},
            )
            checks.append(
                _check(
                    "uv_lock",
                    "PASS" if lock_proc.returncode == 0 else "FAIL",
                    f"{uv_ver} (lock_exit={lock_proc.returncode})",
                )
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            checks.append(_check("uv_lock", "FAIL", f"uv check failed: {exc}"))
    else:
        checks.append(_check("uv_lock", "FAIL", "uv CLI not found on PATH"))

    # 3. Git & .gitignore hygiene
    git_bin = shutil.which("git")
    checks.append(_check("git_cli", "PASS" if git_bin else "FAIL", git_bin or "git missing"))

    gi_path = workspace_root / ".gitignore"
    if gi_path.is_file():
        gi_text = gi_path.read_text(encoding="utf-8", errors="replace")
        missing = [r for r in _REQUIRED_GITIGNORE_RULES if r not in gi_text]
        checks.append(
            _check(
                "gitignore_rules",
                "PASS" if not missing else "WARN",
                "All required ignore rules present"
                if not missing
                else f"Missing ignore rules: {missing}",
            )
        )
    else:
        checks.append(_check("gitignore_rules", "FAIL", ".gitignore missing"))

    # 4. Library safety invariant
    allow_exec = SandboxPolicy().allow_execution
    checks.append(
        _check(
            "allow_execution_default_false",
            "PASS" if allow_exec is False else "FAIL",
            f"SandboxPolicy().allow_execution={allow_exec}",
        )
    )

    # 5. Workspace-local .env structure/BOM/key presence (never prints values!)
    dotenv_path = resolve_workspace_path(dotenv_rel, workspace_root)
    if dotenv_path.is_file():
        raw_bytes = dotenv_path.read_bytes()
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        dotenv_vals = read_dotenv_filtered(
            dotenv_path,
            workspace_root,
            allowed_keys=("GROQ_API_KEY", "BAND_USER_API_KEY"),
        )
        proc_upper = {k.upper(): v for k, v in os.environ.items()}
        groq_dotenv = diagnose_env_key(dotenv_vals.get("GROQ_API_KEY"))
        groq_proc = diagnose_env_key(proc_upper.get("GROQ_API_KEY"))
        band_dotenv = diagnose_env_key(dotenv_vals.get("BAND_USER_API_KEY"))
        band_proc = diagnose_env_key(proc_upper.get("BAND_USER_API_KEY"))
        groq_present = bool(groq_dotenv["present"] or groq_proc["present"])
        band_present = bool(band_dotenv["present"] or band_proc["present"])
        checks.append(
            _check(
                "dotenv_structure",
                "WARN" if has_bom else "PASS",
                f"present=True, utf8_bom={has_bom}, groq_key_present={groq_present}, "
                f"band_user_key_present={band_present}",
            )
        )
        shadow_flags = []
        if groq_proc["present"] and groq_dotenv["present"]:
            if proc_upper.get("GROQ_API_KEY") != dotenv_vals.get("GROQ_API_KEY"):
                shadow_flags.append("GROQ_API_KEY")
        if band_proc["present"] and band_dotenv["present"]:
            if proc_upper.get("BAND_USER_API_KEY") != dotenv_vals.get("BAND_USER_API_KEY"):
                shadow_flags.append("BAND_USER_API_KEY")
        checks.append(
            _check(
                "env_shadow_warning",
                "WARN" if shadow_flags else "PASS",
                f"Process env differs from .env for: {shadow_flags}"
                if shadow_flags
                else "No process env shadow conflict detected",
            )
        )
    else:
        checks.append(_check("dotenv_structure", "WARN", ".env file not present"))

    # 6. Dockerfile base digest & pinned tools (cross-checked against uv.lock)
    df_path = workspace_root / "docker" / "sandbox" / "Dockerfile"
    if df_path.is_file():
        df_text = df_path.read_text(encoding="utf-8", errors="replace")
        has_digest = bool(re.search(r"python:3\.13-slim@sha256:[0-9a-f]{64}", df_text))
        df_pytest = re.search(r"pytest==([0-9]+\.[0-9]+\.[0-9]+)", df_text)
        df_ruff = re.search(r"ruff==([0-9]+\.[0-9]+\.[0-9]+)", df_text)
        has_pytest_pin = bool(df_pytest)
        has_ruff_pin = bool(df_ruff)
        lock_match_detail = ""
        lock_ok = True
        lock_path = workspace_root / "uv.lock"
        if lock_path.is_file() and (df_pytest or df_ruff):
            lock_text = lock_path.read_text(encoding="utf-8", errors="replace")
            for pkg, match in (("pytest", df_pytest), ("ruff", df_ruff)):
                if not match:
                    continue
                lm = re.search(rf'name = "{pkg}"\s+version = "([^"]+)"', lock_text)
                if lm and lm.group(1) != match.group(1):
                    lock_ok = False
                    lock_match_detail += f", {pkg}_drift={match.group(1)}!={lm.group(1)}"
        status = "PASS" if (has_digest and has_pytest_pin and has_ruff_pin and lock_ok) else "WARN"
        checks.append(
            _check(
                "dockerfile_pins",
                status,
                f"base_sha256_pinned={has_digest}, pytest_pinned={has_pytest_pin}, "
                f"ruff_pinned={has_ruff_pin}, lock_match={lock_ok}{lock_match_detail}",
            )
        )
    else:
        checks.append(_check("dockerfile_pins", "FAIL", "docker/sandbox/Dockerfile missing"))

    # 7. Local BAND credential presence & storage scheme (no secret values!)
    store = CredentialStore(workspace_root)
    specs = default_team_specs()
    cred_schemes = {r.value: store.inspect_storage_scheme(specs[r].agent_name) for r in AgentRole}
    cred_status = {r.value: (cred_schemes[r.value] is not None) for r in AgentRole}
    all_creds = all(cred_status.values())
    has_plaintext = any(s == "plaintext_legacy" for s in cred_schemes.values())
    acl_note = " (Windows: NTFS ACLs not independently verified)" if os.name == "nt" else ""
    checks.append(
        _check(
            "band_agent_credentials",
            "PASS" if (all_creds and not has_plaintext) else "WARN",
            f"present={cred_status}, schemes={cred_schemes}{acl_note}",
        )
    )

    # 8. Docker CLI & optional daemon/image/orphan check
    docker_bin = shutil.which("docker")
    if not docker_bin:
        checks.append(_check("docker_cli", "WARN", "Docker CLI not found on PATH"))
    elif not check_docker:
        checks.append(_check("docker_cli", "PASS", docker_bin))
        checks.append(_check("docker_daemon", "SKIPPED", "Pass --check-docker to query daemon"))
    else:
        try:
            docker_env = _clean_host_env()
            info_proc = subprocess.run(
                ["docker", "info", "--format", "{{.OSType}} {{.ServerVersion}}"],
                capture_output=True,
                timeout=8.0,
                shell=False,
                env=docker_env,
            )
            if info_proc.returncode == 0:
                detail = (info_proc.stdout or b"").decode("utf-8", errors="replace").strip()
                checks.append(_check("docker_daemon", "PASS", detail))
                img_proc = subprocess.run(
                    ["docker", "images", docker_image, "--format", "{{.Repository}}:{{.Tag}}"],
                    capture_output=True,
                    timeout=8.0,
                    shell=False,
                    env=docker_env,
                )
                img_found = bool(
                    img_proc.returncode == 0
                    and (img_proc.stdout or b"").decode("utf-8", errors="replace").strip()
                )
                checks.append(
                    _check(
                        "docker_image",
                        "PASS" if img_found else "FAIL",
                        f"{docker_image} present={img_found}",
                    )
                )
                orphans = list_forgezero_containers(prefixes=("forgezero-sbx-", "forgezero-svc-"))
                checks.append(
                    _check(
                        "orphan_containers",
                        "PASS" if not orphans else "WARN",
                        f"count={len(orphans)}",
                    )
                )
            else:
                err = (info_proc.stderr or b"").decode("utf-8", errors="replace").strip()
                checks.append(_check("docker_daemon", "FAIL", err[:240] or "daemon unreachable"))
        except (OSError, subprocess.TimeoutExpired) as exc:
            checks.append(_check("docker_daemon", "FAIL", f"docker check failed: {exc}"))

    has_fail = any(c["status"] == "FAIL" for c in checks)
    has_warn = any(c["status"] == "WARN" for c in checks)
    overall = "FAIL" if has_fail else ("PASS_WITH_WARNINGS" if has_warn else "PASS")
    return {
        "phase": "PHASE_10",
        "tool": "doctor",
        "status": overall,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="ForgeZero read-only preflight doctor.")
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--check-docker", action="store_true")
    parser.add_argument("--docker-image", default="forgezero-sandbox:phase1")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args()

    root = Path.cwd().resolve()
    report = run_doctor(
        workspace_root=root,
        dotenv_rel=args.dotenv,
        check_docker=args.check_docker,
        docker_image=args.docker_image,
    )
    if args.write_report:
        out = resolve_workspace_path(Path(args.write_report), root)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0 if report["status"] != "FAIL" else 1


if __name__ == "__main__":
    raise SystemExit(main())
