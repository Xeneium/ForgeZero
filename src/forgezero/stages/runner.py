"""Additive sequential multi-stage runner reusing Phase 5-9 modules verbatim."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from forgezero.inference.errors import sanitize_error_message
from forgezero.paths import WorkspaceBoundaryError, resolve_workspace_path
from forgezero.sandbox import _clean_host_env
from forgezero.stages.models import (
    MultiStageConfig,
    MultiStageSummary,
    StageOutcome,
    StageSpec,
)
from forgezero.tools.git_ops import GitTools
from forgezero.verification.models import GeneratedAcceptanceSuite
from forgezero.verification.service_verifier import ServiceContainerVerifier, ServiceProbeSpec

_STAGE_SPEC_RE = re.compile(r"^stage-([1-9][0-9]*)\.(md|txt|json)$", re.IGNORECASE)

StageExecutor = Callable[
    [StageSpec, str | None, Path, Sequence[GeneratedAcceptanceSuite]],
    Awaitable[tuple[bool, str | None, GeneratedAcceptanceSuite | None, str | None]],
]


def discover_stage_specs(
    spec_dir: Path, workspace_root: Path, *, load_text: bool = True
) -> list[StageSpec]:
    """Discover contiguous stage-1.*, stage-2.*, ... specs strictly inside workspace."""
    resolved_dir = resolve_workspace_path(spec_dir, workspace_root)
    if not resolved_dir.is_dir():
        raise FileNotFoundError(f"Stage spec directory not found: {spec_dir}")

    found: dict[int, Path] = {}
    for entry in sorted(resolved_dir.iterdir()):
        if not entry.is_file():
            continue
        match = _STAGE_SPEC_RE.fullmatch(entry.name)
        if match:
            number = int(match.group(1))
            if number in found:
                raise ValueError(f"Duplicate stage specification for stage {number}.")
            found[number] = resolve_workspace_path(entry, workspace_root)

    if not found:
        raise ValueError(f"No stage-1.* spec files found in {spec_dir}.")

    ordered_nums = sorted(found)
    expected_nums = list(range(1, len(ordered_nums) + 1))
    if ordered_nums != expected_nums:
        raise ValueError(f"Stage specs must be contiguous starting at stage-1; got {ordered_nums}.")

    return [
        StageSpec(
            stage_number=num,
            stage_name=f"stage-{num}",
            spec_path=found[num].relative_to(workspace_root.resolve()).as_posix(),
            spec_text=found[num].read_text(encoding="utf-8") if load_text else None,
        )
        for num in ordered_nums
    ]


def validate_harness_command(
    harness_cmd: Sequence[str],
    workspace_root: Path,
) -> list[str]:
    """Validate an allowlisted 'python -m harness ...' command (shell=False)."""
    if not harness_cmd:
        raise ValueError("Harness command must not be empty.")
    exe = Path(harness_cmd[0]).name.lower()
    if (
        exe not in {"python", "python.exe", "python3"}
        or len(harness_cmd) < 3
        or harness_cmd[1] != "-m"
        or harness_cmd[2] != "harness"
    ):
        raise ValueError("Harness command must invoke 'python -m harness ...' with shell=False.")
    if not resolve_workspace_path("harness", workspace_root).is_dir():
        raise ValueError("Requested harness command but no 'harness/' directory exists.")
    if any(arg.split("=", 1)[0] in {"--repo", "--stage", "--all"} for arg in harness_cmd[3:]):
        raise ValueError("The stage runner supplies the harness repository and stage.")
    return [str(part) for part in harness_cmd]


def _atomic_write_json(target: Path, content: str, workspace_root: Path) -> None:
    resolved = resolve_workspace_path(target, workspace_root)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{resolved.name}.",
        suffix=".tmp",
        dir=str(resolved.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, resolved)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


class MultiStageRunner:
    """Runs ordered stage-1..stage-N specs against a single evolving repo cleanly."""

    def __init__(
        self,
        *,
        workspace_root: Path,
        config: MultiStageConfig,
        result_repo_dir: Path,
        output_root: Path,
        service_verifier: ServiceContainerVerifier | None = None,
        harness_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
        harness_dir: Path | None = None,
    ) -> None:
        self.workspace_root = workspace_root.resolve()
        self.config = config
        self.result_repo_dir = resolve_workspace_path(result_repo_dir, self.workspace_root)
        self.output_root = resolve_workspace_path(output_root, self.workspace_root)
        self.service_verifier = service_verifier
        self._harness_runner = harness_runner
        self.harness_dir = resolve_workspace_path(
            harness_dir or self.workspace_root, self.workspace_root
        )

    async def _check_harness(self, argv: list[str]) -> tuple[int, str]:
        timeout = self.config.harness_timeout_seconds
        safe_env = _clean_host_env()
        if self._harness_runner is not None:
            result = self._harness_runner(
                argv,
                cwd=self.harness_dir,
                capture_output=True,
                timeout=timeout,
                shell=False,
                env=safe_env,
            )
            output = result.stdout[:16384] + result.stderr[:16384]
            return result.returncode, sanitize_error_message(output.decode(errors="replace"))

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-E",
            *argv[1:],
            cwd=self.harness_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=safe_env,
        )
        if proc.stdout is None:
            raise RuntimeError("Harness subprocess did not expose stdout pipe.")
        output = bytearray()
        try:
            async with asyncio.timeout(timeout):
                while chunk := await proc.stdout.read(8192):
                    output.extend(chunk[: 32768 - len(output)])
                code = await proc.wait()
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        return code, sanitize_error_message(output.decode(errors="replace"))

    async def execute(
        self,
        *,
        stages: Sequence[StageSpec],
        stage_executor: StageExecutor,
        service_probes_by_stage: dict[str, Sequence[ServiceProbeSpec]] | None = None,
    ) -> MultiStageSummary:
        """Execute stages sequentially; stop honestly at the first failing stage."""
        if not stages:
            raise ValueError("At least one StageSpec is required.")
        if [(s.stage_number, s.stage_name) for s in stages] != [
            (n, f"stage-{n}") for n in range(1, len(stages) + 1)
        ]:
            raise ValueError("Stage names and numbers must be contiguous starting at stage-1.")

        if self.config.harness_cmd is not None:
            validate_harness_command(self.config.harness_cmd, self.harness_dir)

        self.result_repo_dir.mkdir(parents=True, exist_ok=True)
        self.output_root.mkdir(parents=True, exist_ok=True)
        if (
            any((self.output_root / s.stage_name).exists() for s in stages)
            or (self.output_root / "stage_summary.json").exists()
        ):
            raise FileExistsError("Stage output already exists. Use a fresh output directory.")

        outcomes: list[StageOutcome] = []
        regression_suites: list[GeneratedAcceptanceSuite] = []
        current_sha: str | None = None
        highest_verified = 0
        all_ok = True

        for stage in stages:
            if stage.spec_text is None:
                path = resolve_workspace_path(stage.spec_path, self.workspace_root)
                stage = StageSpec.model_validate(
                    {**stage.model_dump(), "spec_text": path.read_text(encoding="utf-8")}
                )
            ok, new_sha, suite, err = await stage_executor(
                stage, current_sha, self.result_repo_dir, tuple(regression_suites)
            )
            if not ok or not new_sha:
                outcomes.append(
                    StageOutcome(
                        stage_number=stage.stage_number,
                        stage_name=stage.stage_name,
                        status="FAILED",
                        base_commit_sha=current_sha,
                        verified_commit_sha=new_sha,
                        regression_suites_total=len(regression_suites),
                        error=err or "Stage failed verification.",
                    )
                )
                all_ok = False
                break

            # Export clean committed snapshot (normalized 0o644/0o755, zero .git/.env)
            stage_dest = resolve_workspace_path(stage.stage_name, self.output_root)
            pending_root = Path(tempfile.mkdtemp(prefix=".stage-pending-", dir=self.output_root))
            pending_stage = pending_root / stage.stage_name
            try:
                git = GitTools(self.result_repo_dir, workspace_root=self.workspace_root)
                head = git.git_log(max_count=1)
                commits = head.get("commits")
                if not isinstance(commits, list) or not commits or commits[0]["sha"] != new_sha:
                    export_res = {
                        "ok": False,
                        "error": "Candidate must match the exact result HEAD.",
                    }
                elif current_sha == new_sha:
                    export_res = {"ok": False, "error": "Stage did not produce a new commit."}
                else:
                    export_res = git.export_commit_snapshot(new_sha, pending_stage)
                    if export_res.get("ok") and self.config.require_harness_stage_claim:
                        for previous in outcomes:
                            if previous.verified_commit_sha is None:
                                raise RuntimeError(
                                    f"Missing verified_commit_sha for {previous.stage_name}."
                                )
                            export_res = git.export_commit_snapshot(
                                previous.verified_commit_sha, pending_root / previous.stage_name
                            )
                            if not export_res.get("ok"):
                                break
            except WorkspaceBoundaryError as exc:
                export_res = {"ok": False, "error": str(exc)}

            if not export_res.get("ok"):
                outcomes.append(
                    StageOutcome(
                        stage_number=stage.stage_number,
                        stage_name=stage.stage_name,
                        status="FAILED",
                        base_commit_sha=current_sha,
                        verified_commit_sha=new_sha,
                        error=f"Snapshot export failed: {export_res.get('error')}",
                    )
                )
                all_ok = False
                break

            svc_status: str | None = None
            probes = (service_probes_by_stage or {}).get(stage.stage_name)
            if probes and self.service_verifier is not None:
                svc_res = self.service_verifier.verify_service(
                    run_id=f"{self.config.run_id}-{stage.stage_name}",
                    snapshot_dir=pending_stage,
                    probes=probes,
                )
                svc_status = svc_res.status
                if not svc_res.approved:
                    outcomes.append(
                        StageOutcome(
                            stage_number=stage.stage_number,
                            stage_name=stage.stage_name,
                            status="SERVICE_FAILED",
                            base_commit_sha=current_sha,
                            verified_commit_sha=new_sha,
                            service_check_status=svc_status,
                            error=svc_res.error or f"Service check {svc_status}.",
                        )
                    )
                    all_ok = False
                    break

            harness_rc: int | None = None
            harness_output: str | None = None
            harness_command: list[str] | None = None
            harness_report: str | None = None
            if self.config.harness_cmd is not None:
                cmd = validate_harness_command(self.config.harness_cmd, self.harness_dir)
                harness_command = [
                    *cmd,
                    "--repo",
                    str(pending_root),
                    "--stage",
                    str(stage.stage_number),
                ]
                report_dir = self.output_root / f"{stage.stage_name}-harness"
                if self.config.require_harness_stage_claim:
                    harness_command.extend(["--out", str(report_dir)])
                try:
                    harness_rc, harness_output = await self._check_harness(harness_command)
                    harness_error = f"Harness exited with code {harness_rc}."
                    if harness_rc == 0 and self.config.require_harness_stage_claim:
                        report_path = resolve_workspace_path(
                            report_dir / "report.json", self.output_root
                        )
                        harness_report = report_path.relative_to(self.workspace_root).as_posix()
                        with report_path.open("rb") as handle:
                            body = json.loads(handle.read(262145))
                        if (
                            not isinstance(body, dict)
                            or body.get("state") != "completed"
                            or body.get("claimed_stage") != stage.stage_number
                            or body.get("mode") != "isolated"
                        ):
                            harness_error = (
                                "Harness did not report a completed claim for this stage."
                            )
                        else:
                            harness_error = ""
                    elif harness_rc == 0:
                        harness_error = ""
                except (TimeoutError, subprocess.TimeoutExpired):
                    harness_error = "Harness timed out."
                except (OSError, ValueError):
                    harness_error = "Harness could not start or its report could not be validated."
                if harness_error:
                    outcomes.append(
                        StageOutcome(
                            stage_number=stage.stage_number,
                            stage_name=stage.stage_name,
                            status="HARNESS_FAILED",
                            base_commit_sha=current_sha,
                            verified_commit_sha=new_sha,
                            service_check_status=svc_status,
                            harness_exit_code=harness_rc,
                            harness_output=harness_output,
                            harness_command=harness_command,
                            harness_report=harness_report,
                            error=harness_error,
                        )
                    )
                    all_ok = False
                    break

            # Preserve the tested inputs and publish a fresh copy from Git so harness
            # side effects, such as generated files, cannot become deliverable content.
            publication_root = Path(
                tempfile.mkdtemp(prefix=".stage-publish-", dir=self.output_root)
            )
            publication = publication_root / stage.stage_name
            try:
                published = git.export_commit_snapshot(new_sha, publication)
                if not published.get("ok"):
                    raise OSError("Commit could not be exported for publication.")
                publication.rename(stage_dest)
            except OSError:
                outcomes.append(
                    StageOutcome(
                        stage_number=stage.stage_number,
                        stage_name=stage.stage_name,
                        status="FAILED",
                        base_commit_sha=current_sha,
                        verified_commit_sha=new_sha,
                        harness_exit_code=harness_rc,
                        harness_output=harness_output,
                        harness_command=harness_command,
                        harness_report=harness_report,
                        error="Snapshot publication failed.",
                    )
                )
                all_ok = False
                break
            publication_root.rmdir()
            outcomes.append(
                StageOutcome(
                    stage_number=stage.stage_number,
                    stage_name=stage.stage_name,
                    status="VERIFIED",
                    base_commit_sha=current_sha,
                    verified_commit_sha=new_sha,
                    snapshot_dir=str(stage_dest.relative_to(self.workspace_root)),
                    regression_suites_passed=len(regression_suites),
                    regression_suites_total=len(regression_suites),
                    service_check_status=svc_status,
                    harness_exit_code=harness_rc,
                    harness_output=harness_output,
                    harness_command=harness_command,
                    harness_report=harness_report,
                )
            )
            current_sha = new_sha
            highest_verified = stage.stage_number
            if suite is not None:
                regression_suites.append(suite)

        summary = MultiStageSummary(
            run_id=self.config.run_id,
            highest_verified_stage=highest_verified,
            total_stages=len(stages),
            all_stages_verified=all_ok and len(outcomes) == len(stages),
            result_repo_dir=self.result_repo_dir.relative_to(self.workspace_root).as_posix(),
            stages=outcomes,
            interventions=[],
        )
        _atomic_write_json(
            self.output_root / "stage_summary.json",
            summary.model_dump_json(indent=2) + "\n",
            self.workspace_root,
        )
        _atomic_write_json(
            self.output_root / "interventions.json",
            "[]\n",
            self.workspace_root,
        )
        return summary
