"""Exact-commit SENTINEL verifier, defect parser, and Phase 4 handoff helper."""

from __future__ import annotations

import re
import shutil
import uuid
from collections.abc import Iterable
from pathlib import Path

from forgezero.agents.handoffs import HandoffEnvelope, render_band_message
from forgezero.agents.permissions import HandoffType
from forgezero.agents.roles import AgentRole
from forgezero.inference.errors import sanitize_error_message
from forgezero.paths import resolve_workspace_path
from forgezero.planning.models import TaskItem
from forgezero.planning.tracker import TaskTracker
from forgezero.sandbox import SandboxController
from forgezero.tools.execution import ExecutionTools
from forgezero.tools.git_ops import GitTools
from forgezero.verification.models import (
    COMMIT_SHA_RE,
    CheckResultSummary,
    DefectItem,
    DefectReport,
    DefectSeverity,
    GeneratedAcceptanceSuite,
    VerificationStatus,
    VerificationVerdict,
)

_PYTEST_FAILED_RE = re.compile(r"^FAILED\s+(.+)$")
_RUFF_LINE_RE = re.compile(r"^(.+?:\d+:\d+:\s+[A-Z]+\d+\s+.+)$")


def _excerpt(text: object, limit: int, extra_secrets: tuple[str, ...]) -> str:
    raw = str(text or "")
    redacted = sanitize_error_message(raw, secrets=extra_secrets).strip()
    if len(redacted) <= limit:
        return redacted
    return redacted[: limit - 3] + "..."


def _to_check_summary(
    raw: dict[str, object],
    *,
    operation: str,
    extra_secrets: tuple[str, ...],
) -> CheckResultSummary:
    op = "pytest" if operation == "pytest" else "ruff"
    exit_code_val = raw.get("exit_code")
    cleanup_val = raw.get("cleanup_ok")
    return CheckResultSummary(
        operation=op,
        ok=bool(raw.get("ok")),
        status=str(raw.get("status", "unknown")),
        exit_code=int(exit_code_val) if isinstance(exit_code_val, int) else None,
        timed_out=bool(raw.get("timed_out", False)),
        truncated=bool(raw.get("truncated", False)),
        cleanup_ok=bool(cleanup_val) if isinstance(cleanup_val, bool) else None,
        stdout_excerpt=_excerpt(raw.get("stdout") or raw.get("error"), 4000, extra_secrets),
        stderr_excerpt=_excerpt(raw.get("stderr"), 4000, extra_secrets),
    )


def _extract_defects(
    checks: list[CheckResultSummary],
    *,
    extra_secrets: tuple[str, ...],
) -> list[DefectItem]:
    defects: list[DefectItem] = []
    idx = 1

    for check in checks:
        if check.ok and not check.timed_out and check.cleanup_ok is True:
            continue

        if check.timed_out:
            defects.append(
                DefectItem(
                    defect_id=f"D-{idx:03d}",
                    severity=DefectSeverity.HIGH,
                    source_check=check.operation,
                    criterion_ref="execution_timeout",
                    summary=f"{check.operation} timed out inside sandbox.",
                    evidence_excerpt=_excerpt(
                        check.stderr_excerpt or check.stdout_excerpt, 2000, extra_secrets
                    ),
                )
            )
            idx += 1
            continue

        if check.cleanup_ok is not True:
            defects.append(
                DefectItem(
                    defect_id=f"D-{idx:03d}",
                    severity=DefectSeverity.HIGH,
                    source_check="sandbox",
                    criterion_ref="container_cleanup",
                    summary=f"Sandbox cleanup_ok={check.cleanup_ok} after {check.operation}.",
                    evidence_excerpt=_excerpt(check.stderr_excerpt, 2000, extra_secrets),
                )
            )
            idx += 1
            continue

        combined = "\n".join(p for p in (check.stdout_excerpt, check.stderr_excerpt) if p)
        matched_lines: list[str] = []
        for line in combined.splitlines():
            stripped = line.strip()
            if check.operation == "pytest" and (
                _PYTEST_FAILED_RE.match(stripped)
                or "AssertionError" in stripped
                or stripped.startswith("E   ")
                or "Error:" in stripped
            ):
                matched_lines.append(stripped)
            elif check.operation == "ruff" and _RUFF_LINE_RE.match(stripped):
                matched_lines.append(stripped)
            if len(matched_lines) >= 5:
                break

        if matched_lines:
            shared_excerpt = _excerpt(combined, 1000, extra_secrets)
            for line_pos, mline in enumerate(matched_lines):
                if len(defects) >= 10:
                    break
                defect_id = f"D-{idx:03d}"
                defects.append(
                    DefectItem(
                        defect_id=defect_id,
                        severity=(
                            DefectSeverity.HIGH
                            if check.operation == "pytest"
                            else DefectSeverity.MEDIUM
                        ),
                        source_check=check.operation,
                        criterion_ref=check.operation,
                        summary=mline[:300],
                        evidence_excerpt=(
                            shared_excerpt
                            if line_pos == 0
                            else f"See {defects[-line_pos].defect_id} ({check.operation}) excerpt."
                        ),
                    )
                )
                idx += 1
        else:
            defects.append(
                DefectItem(
                    defect_id=f"D-{idx:03d}",
                    severity=DefectSeverity.HIGH,
                    source_check=check.operation,
                    criterion_ref=check.operation,
                    summary=f"{check.operation} exited with code {check.exit_code}.",
                    evidence_excerpt=_excerpt(combined, 1000, extra_secrets),
                )
            )
            idx += 1

    return defects[:10]


class SentinelVerifier:
    """Runs independent acceptance tests against an exact committed snapshot."""

    def __init__(
        self,
        *,
        git_tools: GitTools,
        sandbox_controller: SandboxController,
        snapshot_parent_dir: Path | None = None,
        run_ruff: bool = True,
        ignore_exe002: bool = False,
        cleanup_snapshot: bool = True,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self.git_tools = git_tools
        self.sandbox_controller = sandbox_controller
        self.workspace_root = git_tools.workspace_root
        default_parent = resolve_workspace_path(
            ".forgezero/tmp/sentinel_snapshots",
            self.workspace_root,
        )
        self.snapshot_parent_dir = (
            resolve_workspace_path(snapshot_parent_dir, self.workspace_root)
            if snapshot_parent_dir is not None
            else default_parent
        )
        self.run_ruff = run_ruff
        self.ignore_exe002 = ignore_exe002
        self.cleanup_snapshot = cleanup_snapshot
        self.extra_secrets = tuple(extra_secrets)

    def verify_commit(
        self,
        *,
        task: TaskItem,
        commit_sha: str,
        acceptance_suite: GeneratedAcceptanceSuite,
        tracker: TaskTracker | None = None,
    ) -> VerificationVerdict:
        """Export *commit_sha*, run SENTINEL tests in sandbox, and return a Verdict."""
        cleaned_sha = commit_sha.strip()
        if not COMMIT_SHA_RE.fullmatch(cleaned_sha):
            raise ValueError(
                f"Invalid commit_sha {commit_sha!r}; expected exact 7-40 hex SHA (not HEAD)."
            )

        self.snapshot_parent_dir.mkdir(parents=True, exist_ok=True)
        snap_dir = resolve_workspace_path(
            f"{task.task_id}_{cleaned_sha[:8]}_{uuid.uuid4().hex[:8]}",
            self.snapshot_parent_dir,
        )

        try:
            export_res = self.git_tools.export_commit_snapshot(cleaned_sha, snap_dir)
            if not export_res.get("ok"):
                err_txt = _excerpt(export_res.get("error"), 1500, self.extra_secrets)
                return VerificationVerdict(
                    task_id=task.task_id,
                    commit_sha=cleaned_sha,
                    status=VerificationStatus.ERROR,
                    approved=False,
                    test_file=acceptance_suite.test_filename,
                    test_code_sha256=acceptance_suite.code_sha256,
                    checks=[],
                    defect_report=DefectReport(
                        report_id=f"rep-{uuid.uuid4().hex[:8]}",
                        task_id=task.task_id,
                        commit_sha=cleaned_sha,
                        summary=f"Failed to export snapshot for commit {cleaned_sha[:12]}.",
                        defects=[
                            DefectItem(
                                defect_id="D-001",
                                severity=DefectSeverity.CRITICAL,
                                source_check="snapshot",
                                criterion_ref="exact_commit_export",
                                summary=err_txt[:390] or "Snapshot export failed.",
                                evidence_excerpt=err_txt,
                            )
                        ],
                        reproduction_command=f"git archive --format=tar {cleaned_sha}",
                    ),
                )

            tests_dir = resolve_workspace_path(".sentinel_tests", snap_dir)
            tests_dir.mkdir(parents=True, exist_ok=True)
            test_path = resolve_workspace_path(acceptance_suite.test_filename, tests_dir)
            test_path.write_text(acceptance_suite.test_code, encoding="utf-8", newline="\n")

            exe = ExecutionTools(self.sandbox_controller, snap_dir)
            rel_test_arg = f".sentinel_tests/{acceptance_suite.test_filename}"
            pytest_raw = exe.run_pytest(["-q", "-o", "pythonpath=.", rel_test_arg])
            pytest_summary = _to_check_summary(
                pytest_raw,
                operation="pytest",
                extra_secrets=self.extra_secrets,
            )

            if pytest_summary.status == "execution_blocked":
                return VerificationVerdict(
                    task_id=task.task_id,
                    commit_sha=cleaned_sha,
                    status=VerificationStatus.EXECUTION_BLOCKED,
                    approved=False,
                    test_file=acceptance_suite.test_filename,
                    test_code_sha256=acceptance_suite.code_sha256,
                    checks=[pytest_summary],
                )

            if pytest_summary.status in {"execution_unavailable", "policy_violation"}:
                return VerificationVerdict(
                    task_id=task.task_id,
                    commit_sha=cleaned_sha,
                    status=VerificationStatus.EXECUTION_UNAVAILABLE,
                    approved=False,
                    test_file=acceptance_suite.test_filename,
                    test_code_sha256=acceptance_suite.code_sha256,
                    checks=[pytest_summary],
                )

            checks: list[CheckResultSummary] = [pytest_summary]
            if self.run_ruff:
                ruff_args = ["check", "--output-format=concise", "--exclude", ".sentinel_tests"]
                if self.ignore_exe002:
                    ruff_args.extend(["--ignore", "EXE002"])
                ruff_args.append(".")
                ruff_raw = exe.run_ruff(ruff_args)
                ruff_summary = _to_check_summary(
                    ruff_raw,
                    operation="ruff",
                    extra_secrets=self.extra_secrets,
                )
                checks.append(ruff_summary)

            all_passed = all(c.ok and not c.timed_out and c.cleanup_ok is True for c in checks)
            if all_passed:
                verdict = VerificationVerdict(
                    task_id=task.task_id,
                    commit_sha=cleaned_sha,
                    status=VerificationStatus.APPROVED,
                    approved=True,
                    test_file=acceptance_suite.test_filename,
                    test_code_sha256=acceptance_suite.code_sha256,
                    checks=checks,
                    defect_report=None,
                )
                note = f"SENTINEL approved commit {cleaned_sha[:12]}."
            else:
                defects = _extract_defects(checks, extra_secrets=self.extra_secrets)
                defect_report = DefectReport(
                    report_id=f"rep-{uuid.uuid4().hex[:8]}",
                    task_id=task.task_id,
                    commit_sha=cleaned_sha,
                    summary=(
                        f"Commit {cleaned_sha[:12]} failed independent verification "
                        f"({len(defects)} defect(s))."
                    ),
                    defects=defects,
                    reproduction_command=f"pytest -q {rel_test_arg}",
                )
                verdict = VerificationVerdict(
                    task_id=task.task_id,
                    commit_sha=cleaned_sha,
                    status=VerificationStatus.REJECTED,
                    approved=False,
                    test_file=acceptance_suite.test_filename,
                    test_code_sha256=acceptance_suite.code_sha256,
                    checks=checks,
                    defect_report=defect_report,
                )
                note = defect_report.summary

            if tracker is not None:
                tracker.record_verification(
                    task.task_id,
                    passed=verdict.approved,
                    notes=note,
                    verifier=AgentRole.SENTINEL,
                )

            return verdict
        finally:
            if self.cleanup_snapshot:
                shutil.rmtree(snap_dir, ignore_errors=True)


def build_verification_handoff(
    *,
    verdict: VerificationVerdict,
    correlation_id: str,
    to_role: AgentRole | None = None,
    hop_count: int = 1,
    recipient_agent_name: str | None = None,
    handoff_id: str | None = None,
    max_message_bytes: int = 16384,
) -> tuple[HandoffEnvelope, str]:
    """Build a Phase 4-compatible HandoffEnvelope and rendered BAND message."""
    if verdict.status == VerificationStatus.APPROVED:
        resolved_type = HandoffType.VERIFICATION_APPROVED
        target_role = to_role or AgentRole.ATLAS
        summary = f"[{verdict.task_id}] Commit {verdict.commit_sha[:12]} approved by SENTINEL."
    elif verdict.status == VerificationStatus.REJECTED:
        resolved_type = HandoffType.DEFECT_REPORT
        target_role = to_role or AgentRole.FORGE
        summary = (
            verdict.defect_report.summary
            if verdict.defect_report is not None
            else f"[{verdict.task_id}] Commit {verdict.commit_sha[:12]} rejected."
        )
    else:
        resolved_type = HandoffType.ESCALATION_BLOCKED
        target_role = to_role or AgentRole.ATLAS
        summary = (
            f"[{verdict.task_id}] Verification {verdict.status.value} for "
            f"{verdict.commit_sha[:12]}."
        )

    evidence_refs = [
        f"commit:{verdict.commit_sha[:12]}",
        f"verdict:{verdict.status.value.lower()}",
    ]
    if verdict.test_code_sha256:
        evidence_refs.append(f"tests:{verdict.test_code_sha256[:12]}")

    details: dict[str, str | int | bool | list[str]] = {
        "task_id": verdict.task_id,
        "commit_sha": verdict.commit_sha,
        "status": verdict.status.value,
        "approved": verdict.approved,
    }
    if verdict.defect_report is not None:
        details["defect_summaries"] = [
            f"{d.defect_id}: {d.summary[:160]}" for d in verdict.defect_report.defects[:5]
        ]

    envelope = HandoffEnvelope(
        handoff_id=handoff_id or f"ver-{verdict.task_id}-{uuid.uuid4().hex[:8]}",
        correlation_id=correlation_id,
        hop_count=hop_count,
        handoff_type=resolved_type,
        from_role=AgentRole.SENTINEL,
        to_role=target_role,
        coordination_only=True,
        summary=summary,
        details=details,
        evidence_refs=evidence_refs,
    )
    rendered = render_band_message(
        envelope,
        recipient_agent_name=recipient_agent_name,
        max_message_bytes=max_message_bytes,
    )
    return envelope, rendered
