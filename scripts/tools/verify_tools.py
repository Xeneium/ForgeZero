"""Practical smoke verification script for Phase 5 coding, Git, and sandbox tools."""

import argparse
import asyncio
import json
import shutil
import uuid
from pathlib import Path

from forgezero.agents.roles import AgentRole
from forgezero.inference import GroqInferenceConfig, InferenceGateway, load_inference_config
from forgezero.inference.errors import sanitize_error_message
from forgezero.paths import resolve_workspace_path
from forgezero.sandbox import SandboxController
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools import (
    ExecutionTools,
    GitTools,
    WorkspaceTools,
    build_role_tool_registry,
)


def compute_phase5_status(
    *,
    confirm_live_docker: bool,
    docker_checks: dict[str, object],
    groq_probe: dict[str, object] | None = None,
) -> str:
    """Compute honest top-level Phase 5 report status from Docker and Groq outcomes."""
    if not confirm_live_docker:
        return "LOCAL_VERIFIED_DOCKER_BLOCKED"

    results = [
        docker_checks.get("python_version"),
        docker_checks.get("ruff"),
        docker_checks.get("pytest"),
    ]
    if any(isinstance(r, dict) and r.get("status") == "execution_blocked" for r in results):
        return "LOCAL_VERIFIED_DOCKER_BLOCKED"
    if not all(isinstance(r, dict) and bool(r.get("ok")) for r in results):
        return "DOCKER_PARTIAL_OR_FAILED"
    if groq_probe is not None and groq_probe.get("status") != "LIVE_VERIFIED":
        return "GROQ_PROBE_FAILED"
    return "LIVE_VERIFIED"


def run_local_smoke(
    *,
    project_root: Path,
    confirm_live_docker: bool = False,
    keep: bool = False,
) -> tuple[dict[str, object], Path | None]:
    """Run real local file + Git flow and optional live Docker execution on snapshot."""
    base_dir = project_root / ".forgezero" / "tmp" / f"phase5_smoke_{uuid.uuid4().hex[:8]}"
    repo_dir = base_dir / "repo"
    snap_dir = base_dir / "snapshot"
    repo_dir.mkdir(parents=True, exist_ok=True)

    try:
        ws = WorkspaceTools(repo_dir, workspace_root=project_root)
        git = GitTools(repo_dir, workspace_root=project_root)

        assert git.init_repo()["ok"] is True
        ws.write_file("calc.py", "def add(a: int, b: int) -> int:\n    return a - b\n")
        ws.write_file(
            "test_calc.py",
            "from calc import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
        )
        rep = ws.replace_in_file("calc.py", "return a - b", "return a + b")
        assert rep["ok"] is True

        commit_res = git.git_commit("Add calc module and test")
        assert commit_res["ok"] is True
        commit_sha = str(commit_res["commit_sha"])

        # Dirty working-tree edit must NOT leak into SENTINEL's committed snapshot
        ws.write_file("calc.py", "def add(a: int, b: int) -> int:\n    return 999  # DIRTY\n")
        snap_res = git.export_commit_snapshot(commit_sha, snap_dir)
        assert snap_res["ok"] is True
        snap_text = (snap_dir / "calc.py").read_text(encoding="utf-8")
        assert "DIRTY" not in snap_text
        assert "return a + b" in snap_text

        # Default fail-closed sandbox check
        default_ctrl = SandboxController(project_root)
        default_exe = ExecutionTools(default_ctrl, snap_dir)
        blocked_res = default_exe.run_pytest()

        docker_checks: dict[str, object] = {"default_gate": blocked_res}
        if confirm_live_docker:
            live_policy = SandboxPolicy(allow_execution=True, timeout_seconds=20.0)
            live_ctrl = SandboxController(project_root, policy=live_policy)
            sentinel_exe = ExecutionTools(live_ctrl, snap_dir)
            docker_checks["python_version"] = sentinel_exe.run_python_version()
            docker_checks["ruff"] = sentinel_exe.run_ruff(["check", "--ignore", "EXE002", "."])
            docker_checks["pytest"] = sentinel_exe.run_pytest(["-q"])

        report: dict[str, object] = {
            "phase": "PHASE_5",
            "local_workspace_and_git": {
                "status": "LIVE_VERIFIED",
                "commit_sha": commit_sha,
                "snapshot_excludes_dirty_edit": True,
                "snapshot_file_count": snap_res["file_count"],
            },
            "execution": docker_checks,
            "default_allow_execution": SandboxPolicy().allow_execution,
            "status": compute_phase5_status(
                confirm_live_docker=confirm_live_docker,
                docker_checks=docker_checks,
            ),
        }
        return report, (base_dir if keep else None)
    finally:
        if not keep:
            shutil.rmtree(base_dir, ignore_errors=True)


async def _run_groq_tool_probe(
    *,
    project_root: Path,
    dotenv_path: str | None,
    prefer_dotenv: bool,
) -> dict[str, object]:
    base_dir = project_root / ".forgezero" / "tmp" / f"phase5_groq_{uuid.uuid4().hex[:8]}"
    base_dir.mkdir(parents=True, exist_ok=True)
    try:
        ws = WorkspaceTools(base_dir, workspace_root=project_root)
        ws.write_file("hello.py", 'def greet() -> str:\n    return "hi"\n')
        registry = build_role_tool_registry(
            AgentRole.ATLAS,
            task_workspace=base_dir,
            workspace_root=project_root,
            max_calls_per_run=4,
        )
        base_cfg = load_inference_config(
            dotenv_path=Path(dotenv_path) if dotenv_path else None,
            workspace_root=project_root,
            prefer_dotenv=prefer_dotenv,
        )
        cfg = GroqInferenceConfig(
            api_key=base_cfg.api_key,
            provider=base_cfg.provider,
            model=base_cfg.model,
            api_base_url=base_cfg.api_base_url,
            max_requests_per_run=3,
            max_tokens_per_run=4000,
            max_output_tokens=512,
        )
        gw = InferenceGateway(cfg)
        try:
            res = await gw.run(
                "Call `list_files` and then `read_file` on `hello.py`, "
                "and summarize what it returns.",
                tools=registry,
            )
            return {
                "ok": res.tool_calls_made >= 1,
                "status": "LIVE_VERIFIED" if res.tool_calls_made >= 1 else "FAILED",
                "tool_calls_made": res.tool_calls_made,
                "tools_invoked": [name for name, _, _ in registry.call_log],
                "total_tokens": res.total_tokens,
            }
        finally:
            await gw.aclose()
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "status": "failed",
            "error": sanitize_error_message(str(exc)),
        }
    finally:
        shutil.rmtree(base_dir, ignore_errors=True)


def main() -> int:
    """CLI entry point for Phase 5 tool smoke verification."""
    parser = argparse.ArgumentParser(description="Verify Phase 5 coding, Git, and sandbox tools.")
    parser.add_argument("--confirm-live-docker", action="store_true")
    parser.add_argument("--check-groq-tool-call", action="store_true")
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--prefer-dotenv", action="store_true")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args()

    root = Path.cwd().resolve()
    report, kept_dir = run_local_smoke(
        project_root=root,
        confirm_live_docker=args.confirm_live_docker,
        keep=args.keep,
    )
    if kept_dir is not None:
        report["kept_dir"] = str(kept_dir)

    if args.check_groq_tool_call:
        groq_probe = asyncio.run(
            _run_groq_tool_probe(
                project_root=root,
                dotenv_path=args.dotenv,
                prefer_dotenv=args.prefer_dotenv,
            )
        )
        report["groq_tool_probe"] = groq_probe
        report["status"] = compute_phase5_status(
            confirm_live_docker=args.confirm_live_docker,
            docker_checks=report["execution"],  # type: ignore[arg-type]
            groq_probe=groq_probe,
        )

    if args.write_report:
        out_path = resolve_workspace_path(Path(args.write_report), root)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
