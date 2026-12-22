"""Bounded, crash-recoverable self-healing repair loop (Phase 8)."""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any

from forgezero.agents.permissions import HandoffType
from forgezero.agents.roles import AgentRole
from forgezero.inference.errors import BudgetExceededError, sanitize_error_message
from forgezero.planning.models import TaskItem, TaskStatus
from forgezero.planning.tracker import TaskTracker
from forgezero.repair.models import (
    COMMIT_SHA_RE,
    RepairAttemptRecord,
    RepairRunState,
    RepairState,
    utc_now_iso,
)
from forgezero.repair.repairer import RepairWorker
from forgezero.repair.store import RepairStore
from forgezero.tools.git_ops import GitTools
from forgezero.verification.models import (
    DefectItem,
    DefectReport,
    GeneratedAcceptanceSuite,
    VerificationStatus,
    VerificationVerdict,
)
from forgezero.verification.verifier import SentinelVerifier, build_verification_handoff

HandoffHook = Callable[[str, dict[str, Any]], Awaitable[None]]


def _defect_signature(report: DefectReport) -> str:
    parts = [
        f"{d.source_check}|{d.criterion_ref}|{d.summary.strip()}"
        for d in sorted(report.defects, key=lambda x: (x.source_check, x.criterion_ref, x.summary))
    ]
    joined = "\n".join(parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


class SelfHealingLoop:
    """Orchestrates bounded FORGE repair -> exact-commit SENTINEL re-verification."""

    def __init__(
        self,
        *,
        task: TaskItem,
        acceptance_suite: GeneratedAcceptanceSuite,
        regression_suites: Sequence[GeneratedAcceptanceSuite] = (),
        verifier: SentinelVerifier,
        repairer: RepairWorker,
        git_tools: GitTools,
        store: RepairStore,
        tracker: TaskTracker | None = None,
        max_attempts: int = 3,
        stop_on_repeated_defect: bool = True,
        max_run_seconds: float = 180.0,
        extra_secrets: Iterable[str] = (),
        on_handoff: HandoffHook | None = None,
    ) -> None:
        if not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be between 1 and 5.")
        self.task = task
        self.acceptance_suite = acceptance_suite
        self.regression_suites = list(regression_suites)
        self.verifier = verifier
        self.repairer = repairer
        self.git_tools = git_tools
        self.store = store
        self.tracker = tracker
        self.max_attempts = max_attempts
        self.stop_on_repeated_defect = stop_on_repeated_defect
        self.max_run_seconds = max_run_seconds
        self.extra_secrets = tuple(extra_secrets)
        self.on_handoff = on_handoff

    def _save(self, run: RepairRunState) -> None:
        run.updated_at = utc_now_iso()
        self.store.save(run)

    async def _emit_handoff(
        self,
        run: RepairRunState,
        *,
        handoff_type: HandoffType,
        from_role: AgentRole,
        to_role: AgentRole,
        commit_sha: str,
        note: str,
        verdict: VerificationVerdict | None = None,
    ) -> None:
        hop = len(run.handoff_log) + 1
        entry: dict[str, Any] = {
            "handoff_type": handoff_type.value,
            "from_role": from_role.value,
            "to_role": to_role.value,
            "hop_count": hop,
            "commit_sha": commit_sha,
            "note": sanitize_error_message(note, secrets=self.extra_secrets)[:300],
        }
        run.handoff_log.append(entry)
        if self.on_handoff is not None:
            payload: dict[str, Any] = dict(entry)
            if verdict is not None:
                envelope, rendered = build_verification_handoff(
                    verdict=verdict,
                    correlation_id=run.correlation_id,
                    to_role=to_role,
                    hop_count=hop,
                )
                payload["handoff_id"] = envelope.handoff_id
                payload["rendered_message"] = rendered
            await self.on_handoff(handoff_type.value, payload)

    def _verify_all_suites(
        self,
        commit_sha: str,
    ) -> tuple[VerificationVerdict, list[dict[str, str | bool]], DefectReport | None]:
        acc_verdict = self.verifier.verify_commit(
            task=self.task,
            commit_sha=commit_sha,
            acceptance_suite=self.acceptance_suite,
            tracker=None,
        )
        if acc_verdict.status in {
            VerificationStatus.EXECUTION_BLOCKED,
            VerificationStatus.EXECUTION_UNAVAILABLE,
            VerificationStatus.ERROR,
        }:
            return acc_verdict, [], acc_verdict.defect_report

        if acc_verdict.status == VerificationStatus.REJECTED:
            return acc_verdict, [], acc_verdict.defect_report

        regression_records: list[dict[str, str | bool]] = []
        combined_defects: list[DefectItem] = []

        for reg_suite in self.regression_suites:
            reg_verdict = self.verifier.verify_commit(
                task=self.task,
                commit_sha=commit_sha,
                acceptance_suite=reg_suite,
                tracker=None,
            )
            if reg_verdict.status in {
                VerificationStatus.EXECUTION_BLOCKED,
                VerificationStatus.EXECUTION_UNAVAILABLE,
            }:
                return reg_verdict, regression_records, None

            regression_records.append(
                {
                    "task_id": reg_suite.task_id,
                    "status": reg_verdict.status.value,
                    "ok": reg_verdict.approved,
                }
            )
            if not reg_verdict.approved and reg_verdict.defect_report is not None:
                for d in reg_verdict.defect_report.defects:
                    if len(combined_defects) >= 10:
                        break
                    combined_defects.append(
                        DefectItem(
                            defect_id=f"D-{len(combined_defects) + 1:03d}",
                            severity=d.severity,
                            source_check="pytest",
                            criterion_ref=f"regression:{reg_suite.task_id}",
                            summary=d.summary,
                            evidence_excerpt=d.evidence_excerpt,
                        )
                    )

        if combined_defects:
            combined_report = DefectReport(
                report_id=f"rep-{uuid.uuid4().hex[:8]}",
                task_id=self.task.task_id,
                commit_sha=commit_sha,
                summary=(
                    f"Commit {commit_sha[:12]} passed acceptance tests but failed "
                    f"{len(combined_defects)} regression check(s)."
                ),
                defects=combined_defects,
                reproduction_command=f"pytest -q (regression suites on {commit_sha[:12]})",
            )
            rejected = VerificationVerdict(
                task_id=self.task.task_id,
                commit_sha=commit_sha,
                status=VerificationStatus.REJECTED,
                approved=False,
                test_file=self.acceptance_suite.test_filename,
                test_code_sha256=self.acceptance_suite.code_sha256,
                checks=acc_verdict.checks,
                defect_report=combined_report,
            )
            return rejected, regression_records, combined_report

        return acc_verdict, regression_records, None

    async def run(
        self,
        *,
        run_id: str,
        correlation_id: str,
        initial_commit_sha: str,
        initial_defect_report: DefectReport | None = None,
    ) -> RepairRunState:
        """Start a new bounded self-healing run for *initial_commit_sha*."""
        cleaned_sha = initial_commit_sha.strip()
        if not COMMIT_SHA_RE.fullmatch(cleaned_sha):
            raise ValueError(f"Invalid initial_commit_sha {initial_commit_sha!r}.")

        run = RepairRunState(
            run_id=run_id,
            task_id=self.task.task_id,
            correlation_id=correlation_id,
            state=RepairState.INIT,
            max_attempts=self.max_attempts,
            attempts_used=0,
            initial_commit_sha=cleaned_sha,
            current_commit_sha=cleaned_sha,
        )
        self._save(run)

        if initial_defect_report is not None:
            run.latest_defect_report = initial_defect_report.model_dump(mode="json")
            run.state = RepairState.WAITING_FOR_REPAIR
            await self._emit_handoff(
                run,
                handoff_type=HandoffType.DEFECT_REPORT,
                from_role=AgentRole.SENTINEL,
                to_role=AgentRole.FORGE,
                commit_sha=cleaned_sha,
                note=initial_defect_report.summary,
            )
            self._save(run)
        else:
            verdict, _, report = self._verify_all_suites(cleaned_sha)
            if verdict.status == VerificationStatus.EXECUTION_BLOCKED:
                run.state = RepairState.EXECUTION_BLOCKED
                run.failure_reason = "Sandbox execution disabled (allow_execution=False)."
                self._save(run)
                return run
            if verdict.status == VerificationStatus.EXECUTION_UNAVAILABLE:
                run.state = RepairState.EXECUTION_UNAVAILABLE
                run.failure_reason = "Sandbox execution unavailable."
                self._save(run)
                return run
            if verdict.status == VerificationStatus.ERROR:
                run.state = RepairState.REPAIR_ERROR
                run.failure_reason = (
                    report.summary if report is not None else "Initial verification error."
                )
                self._save(run)
                return run
            if verdict.approved:
                if self.tracker is not None and self.task.status == TaskStatus.SUBMITTED:
                    self.tracker.record_verification(
                        self.task.task_id,
                        passed=True,
                        notes=f"SENTINEL approved commit {cleaned_sha[:12]}.",
                        verifier=AgentRole.SENTINEL,
                    )
                run.final_verified_commit_sha = cleaned_sha
                run.state = RepairState.REPAIRED_AND_VERIFIED
                await self._emit_handoff(
                    run,
                    handoff_type=HandoffType.VERIFICATION_APPROVED,
                    from_role=AgentRole.SENTINEL,
                    to_role=AgentRole.ATLAS,
                    commit_sha=cleaned_sha,
                    note=f"Initial commit {cleaned_sha[:12]} approved.",
                    verdict=verdict,
                )
                self._save(run)
                return run

            if report is None:
                raise RuntimeError("Missing defect report after verification rejection.")
            if self.tracker is not None and self.task.status == TaskStatus.SUBMITTED:
                self.tracker.record_verification(
                    self.task.task_id,
                    passed=False,
                    notes=report.summary,
                    verifier=AgentRole.SENTINEL,
                )
            run.latest_defect_report = report.model_dump(mode="json")
            run.state = RepairState.WAITING_FOR_REPAIR
            await self._emit_handoff(
                run,
                handoff_type=HandoffType.DEFECT_REPORT,
                from_role=AgentRole.SENTINEL,
                to_role=AgentRole.FORGE,
                commit_sha=cleaned_sha,
                note=report.summary,
                verdict=verdict,
            )
            self._save(run)

        return await self._drive(run)

    async def resume(self, run_id: str, *, retry_interrupted: bool = False) -> RepairRunState:
        """Resume an interrupted or mid-flight repair run from its checkpoint."""
        run = self.store.load(run_id)
        if run.state == RepairState.INTERRUPTED:
            if not retry_interrupted:
                return run
            if run.attempts and run.attempts[-1].candidate_commit_sha is not None:
                run.state = RepairState.REPAIR_COMMITTED
            elif run.attempts_used >= run.max_attempts:
                run.state = RepairState.REPAIR_EXHAUSTED
                run.failure_reason = f"Exhausted max_attempts={run.max_attempts}."
                self._save(run)
                return run
            else:
                run.state = RepairState.WAITING_FOR_REPAIR
            self._save(run)

        if run.is_terminal:
            return run

        return await self._drive(run)

    async def _drive(self, run: RepairRunState) -> RepairRunState:
        started = time.monotonic()

        while run.state in (
            RepairState.WAITING_FOR_REPAIR,
            RepairState.REPAIR_COMMITTED,
            RepairState.VERIFYING,
        ):
            if (time.monotonic() - started) > self.max_run_seconds:
                run.state = RepairState.BUDGET_EXCEEDED
                run.failure_reason = f"Exceeded max_run_seconds={self.max_run_seconds}."
                self._save(run)
                return run

            if run.state == RepairState.WAITING_FOR_REPAIR:
                if run.attempts_used >= run.max_attempts:
                    run.state = RepairState.REPAIR_EXHAUSTED
                    run.failure_reason = f"Exhausted max_attempts={run.max_attempts}."
                    self._save(run)
                    return run

                if run.latest_defect_report is None:
                    run.state = RepairState.REPAIR_ERROR
                    run.failure_reason = "Missing latest_defect_report for WAITING_FOR_REPAIR."
                    self._save(run)
                    return run

                defect_report = DefectReport.model_validate(run.latest_defect_report)
                attempt_num = run.attempts_used + 1
                run.attempts_used = attempt_num
                attempt_rec = RepairAttemptRecord(
                    attempt_number=attempt_num,
                    base_commit_sha=run.current_commit_sha,
                )
                run.attempts.append(attempt_rec)

                if self.tracker is not None and self.task.status in (
                    TaskStatus.ASSIGNED,
                    TaskStatus.CHANGES_REQUESTED,
                ):
                    self.tracker.start_task(self.task.task_id, actor=AgentRole.FORGE)

                # Save checkpoint BEFORE invoking FORGE so crash never resets attempts_used.
                self._save(run)

                try:
                    outcome = await self.repairer.attempt_repair(
                        task=self.task,
                        base_commit_sha=run.current_commit_sha,
                        defect_report=defect_report,
                        attempt_number=attempt_num,
                    )
                except BudgetExceededError as exc:
                    attempt_rec.error = sanitize_error_message(str(exc), secrets=self.extra_secrets)
                    attempt_rec.finished_at = utc_now_iso()
                    run.state = RepairState.BUDGET_EXCEEDED
                    run.failure_reason = attempt_rec.error
                    self._save(run)
                    return run
                except (asyncio.CancelledError, KeyboardInterrupt):
                    attempt_rec.error = "Interrupted during repair attempt."
                    attempt_rec.finished_at = utc_now_iso()
                    run.state = RepairState.INTERRUPTED
                    run.failure_reason = "Interrupted during repair attempt."
                    self._save(run)
                    raise
                except Exception as exc:  # noqa: BLE001
                    attempt_rec.error = sanitize_error_message(str(exc), secrets=self.extra_secrets)
                    attempt_rec.finished_at = utc_now_iso()
                    run.state = RepairState.REPAIR_ERROR
                    run.failure_reason = attempt_rec.error
                    self._save(run)
                    return run

                attempt_rec.forge_summary = outcome.summary[:790]
                attempt_rec.root_cause = outcome.root_cause[:790]

                if outcome.error:
                    attempt_rec.error = outcome.error[:790]
                    attempt_rec.finished_at = utc_now_iso()
                    run.state = RepairState.REPAIR_ERROR
                    run.failure_reason = outcome.error
                    self._save(run)
                    return run

                if outcome.blocked_reason:
                    attempt_rec.error = outcome.blocked_reason[:790]
                    attempt_rec.finished_at = utc_now_iso()
                    run.state = RepairState.REPAIR_ERROR
                    run.failure_reason = outcome.blocked_reason
                    self._save(run)
                    return run

                if (
                    outcome.no_change
                    or not outcome.new_commit_sha
                    or outcome.new_commit_sha == run.current_commit_sha
                ):
                    st = self.git_tools.git_status()
                    attempt_rec.dirty_working_tree = bool(st.get("ok")) and not bool(
                        st.get("clean", True)
                    )
                    attempt_rec.error = "No new commit produced by FORGE."
                    attempt_rec.finished_at = utc_now_iso()
                    run.state = RepairState.STALLED_NO_CHANGE
                    run.failure_reason = (
                        "FORGE produced no new commit SHA (dirty working tree preserved)."
                        if attempt_rec.dirty_working_tree
                        else "FORGE produced no new commit SHA."
                    )
                    self._save(run)
                    return run

                new_sha = outcome.new_commit_sha
                attempt_rec.candidate_commit_sha = new_sha
                run.current_commit_sha = new_sha
                if self.tracker is not None and self.task.status == TaskStatus.IN_PROGRESS:
                    self.tracker.submit_task(
                        self.task.task_id,
                        commit_sha=new_sha,
                        notes=outcome.summary,
                        actor=AgentRole.FORGE,
                    )

                run.state = RepairState.REPAIR_COMMITTED
                await self._emit_handoff(
                    run,
                    handoff_type=HandoffType.REPAIR_SUBMISSION,
                    from_role=AgentRole.FORGE,
                    to_role=AgentRole.SENTINEL,
                    commit_sha=new_sha,
                    note=outcome.summary or f"Repair commit {new_sha[:12]}",
                )
                self._save(run)

            if run.state in (RepairState.REPAIR_COMMITTED, RepairState.VERIFYING):
                run.state = RepairState.VERIFYING
                self._save(run)

                try:
                    verdict, reg_records, combined_report = self._verify_all_suites(
                        run.current_commit_sha
                    )
                except (asyncio.CancelledError, KeyboardInterrupt):
                    run.state = RepairState.INTERRUPTED
                    run.failure_reason = "Interrupted during SENTINEL verification."
                    self._save(run)
                    raise

                current_attempt = run.attempts[-1] if run.attempts else None
                if current_attempt is not None:
                    current_attempt.acceptance_verdict_status = verdict.status.value
                    current_attempt.regression_results = reg_records

                if verdict.status == VerificationStatus.EXECUTION_BLOCKED:
                    run.state = RepairState.EXECUTION_BLOCKED
                    run.failure_reason = "Sandbox execution disabled (allow_execution=False)."
                    self._save(run)
                    return run

                if verdict.status == VerificationStatus.EXECUTION_UNAVAILABLE:
                    run.state = RepairState.EXECUTION_UNAVAILABLE
                    run.failure_reason = "Sandbox execution unavailable."
                    self._save(run)
                    return run

                if verdict.status == VerificationStatus.ERROR:
                    if current_attempt is not None:
                        current_attempt.finished_at = utc_now_iso()
                    run.state = RepairState.REPAIR_ERROR
                    run.failure_reason = (
                        combined_report.summary if combined_report else "Verification error."
                    )
                    self._save(run)
                    return run

                if verdict.approved:
                    if current_attempt is not None:
                        current_attempt.finished_at = utc_now_iso()
                    if self.tracker is not None and self.task.status == TaskStatus.SUBMITTED:
                        self.tracker.record_verification(
                            self.task.task_id,
                            passed=True,
                            notes=f"SENTINEL approved repair commit {run.current_commit_sha[:12]}.",
                            verifier=AgentRole.SENTINEL,
                        )
                    run.final_verified_commit_sha = run.current_commit_sha
                    run.state = RepairState.REPAIRED_AND_VERIFIED
                    await self._emit_handoff(
                        run,
                        handoff_type=HandoffType.VERIFICATION_APPROVED,
                        from_role=AgentRole.SENTINEL,
                        to_role=AgentRole.ATLAS,
                        commit_sha=run.current_commit_sha,
                        note=f"Repair commit {run.current_commit_sha[:12]} approved.",
                        verdict=verdict,
                    )
                    self._save(run)
                    return run

                # Rejected (acceptance or regression failure)
                if combined_report is None:
                    raise RuntimeError("Missing defect report after verification rejection.")
                sig = _defect_signature(combined_report)
                prev_sigs = [
                    a.defect_signature for a in run.attempts[:-1] if a.defect_signature is not None
                ]
                if current_attempt is not None:
                    current_attempt.defect_signature = sig
                    current_attempt.finished_at = utc_now_iso()

                if self.tracker is not None and self.task.status == TaskStatus.SUBMITTED:
                    self.tracker.record_verification(
                        self.task.task_id,
                        passed=False,
                        notes=combined_report.summary,
                        verifier=AgentRole.SENTINEL,
                    )

                run.latest_defect_report = combined_report.model_dump(mode="json")

                if self.stop_on_repeated_defect and prev_sigs and sig == prev_sigs[-1]:
                    run.state = RepairState.STALLED_NO_CHANGE
                    run.failure_reason = (
                        f"Repeated identical defect signature {sig} across consecutive attempts."
                    )
                    self._save(run)
                    return run

                run.state = RepairState.WAITING_FOR_REPAIR
                await self._emit_handoff(
                    run,
                    handoff_type=HandoffType.DEFECT_REPORT,
                    from_role=AgentRole.SENTINEL,
                    to_role=AgentRole.FORGE,
                    commit_sha=run.current_commit_sha,
                    note=combined_report.summary,
                    verdict=verdict,
                )
                self._save(run)

        return run
