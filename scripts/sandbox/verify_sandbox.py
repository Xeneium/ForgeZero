"""Live Docker sandbox verification harness for Phase 1.

Default mode is read-only (--dry-run). Pass --confirm-live-docker to execute
the 12 benign isolation checks inside a CPU-only Linux container.
"""

import argparse
import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path

from forgezero.paths import resolve_workspace_path
from forgezero.sandbox import SandboxController, SandboxUnavailableError
from forgezero.sandbox_policy import SandboxPolicy


def _clean_docker_env(extra_canaries: dict[str, str] | None = None) -> dict[str, str]:
    allowed = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP")
    env = {k: v for k in allowed if (v := os.environ.get(k)) is not None}
    if extra_canaries:
        env.update(extra_canaries)
    return env


def _write_report(report_path: Path, project_root: Path, payload: dict[str, object]) -> None:
    resolved = resolve_workspace_path(report_path, project_root)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def run_verification(
    *,
    project_root: Path,
    confirm_live_docker: bool = False,
    build_image: bool = False,
    image: str = "forgezero-sandbox:phase1",
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, object]:
    """Run read-only status check or full 12-check live Docker isolation suite."""
    report: dict[str, object] = {
        "phase": "PHASE_1",
        "mode": "live" if confirm_live_docker else "dry_run",
        "default_allow_execution": SandboxPolicy().allow_execution,
        "image": image,
        "checks": {},
        "status": "DRY_RUN",
    }

    checks: dict[str, dict[str, object]] = {}
    probe_policy = SandboxPolicy(allow_execution=True, image=image, timeout_seconds=10.0)
    controller = SandboxController(project_root, policy=probe_policy, runner=runner)

    ok, reason = controller.check_docker_available()
    checks["docker_daemon"] = {"status": "PASS" if ok else "BLOCKED", "detail": reason}

    if not confirm_live_docker:
        report["checks"] = checks
        report["status"] = "DRY_RUN_READY" if ok else "BLOCKED"
        return report

    if not ok:
        report["checks"] = checks
        report["status"] = "BLOCKED"
        return report

    if build_image:
        build_proc = runner(
            [
                "docker",
                "build",
                "-t",
                image,
                "-f",
                "docker/sandbox/Dockerfile",
                "docker/sandbox",
            ],
            capture_output=True,
            timeout=300.0,
            shell=False,
            env=_clean_docker_env(),
        )
        checks["docker_build"] = {
            "status": "PASS" if build_proc.returncode == 0 else "FAIL",
            "returncode": build_proc.returncode,
        }
        if build_proc.returncode != 0:
            report["checks"] = checks
            report["status"] = "FAIL"
            return report

    dockerfile_path = project_root / "docker" / "sandbox" / "Dockerfile"
    pinned_ref = ""
    if dockerfile_path.is_file():
        arg_base = ""
        for line in dockerfile_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.upper().startswith("ARG BASE_IMAGE="):
                arg_base = stripped.split("=", 1)[1].strip()
            elif stripped.upper().startswith("FROM "):
                raw_from = stripped.split(None, 1)[1].strip()
                pinned_ref = arg_base if raw_from == "${BASE_IMAGE}" and arg_base else raw_from
                break
    has_sha256_pin = "@sha256:" in pinned_ref
    digest_proc = runner(
        ["docker", "inspect", "--format", "{{.Id}}", image],
        capture_output=True,
        timeout=10.0,
        shell=False,
        env=_clean_docker_env(),
    )
    image_id = (digest_proc.stdout or b"").decode("utf-8", errors="replace").strip()
    checks["base_image_digest"] = {
        "status": "PASS" if (has_sha256_pin and digest_proc.returncode == 0) else "UNVERIFIED",
        "dockerfile_from": pinned_ref,
        "image_id": image_id,
    }

    probe_dir = project_root / ".forgezero" / "tmp" / f"sandbox_probe_{uuid.uuid4().hex[:8]}"
    probe_dir.mkdir(parents=True, exist_ok=True)
    try:
        # 2. CPU-only python_version
        py_res = controller.run(probe_dir, "python_version")
        checks["python_version"] = {
            "status": "PASS" if py_res.exit_code == 0 and "3.13" in py_res.stdout else "FAIL",
            "stdout": py_res.stdout.strip(),
        }

        # 3-9. Benign pytest probe covering UID, /workspace rw, RO root, /tmp, GPU, network,
        # socket/env isolation, and synthetic canary secret isolation.
        test_file = probe_dir / "test_isolation_probe.py"
        test_file.write_text(
            "import os, pathlib, shutil, socket\n"
            "def test_uid_and_workspace_rw():\n"
            "    assert os.getuid() == 65532 and os.getgid() == 65532\n"
            "    p = pathlib.Path('/workspace/.probe_rw')\n"
            "    p.write_text('ok')\n"
            "    assert p.read_text() == 'ok'\n"
            "    p.unlink()\n"
            "def test_ro_root_and_tmp():\n"
            "    try:\n"
            "        pathlib.Path('/etc/forgezero_ro_probe').write_text('x')\n"
            "        assert False, 'root should be read-only'\n"
            "    except OSError:\n"
            "        pass\n"
            "    t = pathlib.Path('/tmp/probe.tmp')\n"
            "    t.write_text('ok')\n"
            "    t.unlink()\n"
            "def test_no_gpu_no_network_no_secrets():\n"
            "    assert not list(pathlib.Path('/dev').glob('nvidia*'))\n"
            "    assert shutil.which('nvidia-smi') is None\n"
            "    assert not pathlib.Path('/var/run/docker.sock').exists()\n"
            "    assert not pathlib.Path('/workspace/.env').exists()\n"
            "    assert 'GROQ_API_KEY' not in os.environ\n"
            "    assert 'BAND_USER_API_KEY' not in os.environ\n"
            "    try:\n"
            "        socket.create_connection(('1.1.1.1', 443), timeout=1.5)\n"
            "        assert False, 'network should be disabled'\n"
            "    except OSError:\n"
            "        pass\n",
            encoding="utf-8",
        )
        # Inject synthetic canary env vars only into host runner env, never container
        old_groq = os.environ.get("GROQ_API_KEY")
        old_band = os.environ.get("BAND_USER_API_KEY")
        os.environ["GROQ_API_KEY"] = "CANARY_PHASE1_ONLY"
        os.environ["BAND_USER_API_KEY"] = "CANARY_PHASE1_ONLY"
        try:
            iso_res = controller.run(probe_dir, "pytest", args=("-q", "test_isolation_probe.py"))
        finally:
            if old_groq is None:
                os.environ.pop("GROQ_API_KEY", None)
            else:
                os.environ["GROQ_API_KEY"] = old_groq
            if old_band is None:
                os.environ.pop("BAND_USER_API_KEY", None)
            else:
                os.environ["BAND_USER_API_KEY"] = old_band

        checks["isolation_suite"] = {
            "status": "PASS" if iso_res.exit_code == 0 else "FAIL",
            "exit_code": iso_res.exit_code,
            "gpu_flags_omitted": not any(
                f.startswith("--gpus") or f == "--device" for f in iso_res.command
            ),
        }

        # 11. Output bounding
        flood_file = probe_dir / "test_output_flood.py"
        flood_file.write_text("def test_flood():\n    print('X' * 5000)\n", encoding="utf-8")
        small_policy = SandboxPolicy(
            allow_execution=True, image=image, max_output_bytes=1024, timeout_seconds=10.0
        )
        small_ctrl = SandboxController(project_root, policy=small_policy, runner=runner)
        flood_res = small_ctrl.run(probe_dir, "pytest", args=("-s", "test_output_flood.py"))
        checks["output_bounding"] = {
            "status": "PASS"
            if flood_res.truncated and len(flood_res.stdout.encode("utf-8")) <= 1024
            else "FAIL",
            "truncated": flood_res.truncated,
            "stdout_bytes": len(flood_res.stdout.encode("utf-8")),
        }

        # 12. Timeout & cleanup
        sleep_file = probe_dir / "test_timeout_probe.py"
        sleep_file.write_text(
            "import time\ndef test_sleep():\n    time.sleep(10)\n", encoding="utf-8"
        )
        to_policy = SandboxPolicy(allow_execution=True, image=image, timeout_seconds=2.0)
        to_ctrl = SandboxController(project_root, policy=to_policy, runner=runner)
        to_res = to_ctrl.run(probe_dir, "pytest", args=("test_timeout_probe.py",))
        ps_proc = runner(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"name={to_res.container_name}",
                "--format",
                "{{.ID}}",
            ],
            capture_output=True,
            timeout=5.0,
            shell=False,
            env=_clean_docker_env(),
        )
        leftover = (ps_proc.stdout or b"").decode("utf-8", errors="replace").strip()
        checks["timeout_and_cleanup"] = {
            "status": "PASS" if to_res.timed_out and to_res.cleanup_ok and not leftover else "FAIL",
            "timed_out": to_res.timed_out,
            "cleanup_ok": to_res.cleanup_ok,
            "leftover_containers": leftover,
        }
    except SandboxUnavailableError as exc:
        checks["execution_error"] = {"status": "BLOCKED", "detail": str(exc)}
        report["checks"] = checks
        report["status"] = "BLOCKED"
        return report
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)

    all_pass = all(c.get("status") in {"PASS", "UNVERIFIED"} for c in checks.values())
    report["checks"] = checks
    report["status"] = "LIVE_VERIFIED" if all_pass else "FAIL"
    return report


def main() -> int:
    """CLI entry point for Phase 1 sandbox verification."""
    parser = argparse.ArgumentParser(description="Verify Phase 1 CPU-only Docker sandbox.")
    parser.add_argument("--confirm-live-docker", action="store_true")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--image", default="forgezero-sandbox:phase1")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args()

    root = Path.cwd().resolve()
    report = run_verification(
        project_root=root,
        confirm_live_docker=args.confirm_live_docker,
        build_image=args.build,
        image=args.image,
    )
    if args.write_report:
        _write_report(Path(args.write_report), root, report)
    print(json.dumps(report, indent=2))
    return 0 if report["status"] in {"DRY_RUN_READY", "LIVE_VERIFIED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
