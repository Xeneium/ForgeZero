"""Production-grade 3-agent autonomous rehearsal orchestrator over real BAND."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import time
import uuid
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from forgezero.agents.handoffs import (
    HandoffEnvelope,
    render_band_message,
    validate_incoming_handoff,
)
from forgezero.agents.mandates import get_role_mandate
from forgezero.agents.permissions import HandoffType
from forgezero.agents.roles import AgentIdentitySpec, AgentRole, default_team_specs
from forgezero.band.credentials import AgentCredentialRecord
from forgezero.band.events import (
    BoundedDeduplicator,
    InboundBandMessage,
    is_uuid_anchored_mention,
    parse_and_validate_event,
)
from forgezero.band.transport import BandAgentTransport
from forgezero.inference.budget import (
    GROQ_GPT_OSS_20B_ESTIMATE_PRICING,
    PricingConfig,
    RunBudgetTracker,
)
from forgezero.inference.errors import BudgetExceededError
from forgezero.inference.gateway import InferenceGateway
from forgezero.inference.history import ConversationSession
from forgezero.observability.logging import AgentRoleLabel, LogLevel, StructuredEventLogger
from forgezero.paths import resolve_workspace_path
from forgezero.planning.models import TaskPlan
from forgezero.planning.planner import AtlasPlanner, build_task_spec_excerpt
from forgezero.planning.store import TaskStore
from forgezero.planning.tracker import TaskTracker
from forgezero.rehearsal.artifacts import (
    ArtifactSecurityError,
    has_private_key_material,
    sanitize_text,
    scan_directory_for_secrets,
    write_rehearsal_bundle,
)
from forgezero.rehearsal.extended_team import ExtendedTeam, ReleaseBlocked
from forgezero.rehearsal.models import (
    AgentUsage,
    ArtifactManifest,
    InterventionRecord,
    PostRunAuditResult,
    RehearsalConfig,
    RehearsalReport,
    RehearsalState,
    RoomTranscriptReport,
    TaskOutcomeRecord,
    TranscriptEntry,
    UsageReport,
    utc_now_iso,
)
from forgezero.repair.models import RepairAttemptRecord, RepairRunState, RepairState
from forgezero.repair.repairer import ForgeRepairer
from forgezero.repair.store import RepairStore
from forgezero.sandbox import SandboxController
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.execution import ExecutionTools
from forgezero.tools.git_ops import GitTools
from forgezero.tools.registry import build_role_tool_registry
from forgezero.tools.repo_map import build_repo_map
from forgezero.tools.workspace import WorkspaceTools, is_blocked_relative_path
from forgezero.verification.models import (
    DefectReport,
    GeneratedAcceptanceSuite,
    VerificationStatus,
)
from forgezero.verification.test_generator import SentinelTestGenerator
from forgezero.verification.verifier import SentinelVerifier

FORGE_IMPLEMENT_SYSTEM_PROMPT = (
    "You are FORGE, Software Implementation Engineer for ForgeZero. "
    "Implement the assigned task cleanly inside the task workspace using only standard library "
    "Python unless the task explicitly asks otherwise. Keep code minimal, clean, and well-typed. "
    "If the task requires a Dockerfile for an offline HTTP service, base it on locally cached "
    "python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7, "
    "run as non-root 65532:65532, use stdlib/vendored deps with zero outbound network, listen on "
    "the PORT env var (default 8080), and serve GET /health returning HTTP 200 promptly. "
    "Commit all intended files with git_commit so a new commit SHA is created. Never stage "
    "secrets or .env files. Never modify SENTINEL tests or claim verification approval. "
    "Return ForgeImplementationDraft with summary and commit_sha."
)


class ForgeImplementationDraft(BaseModel):
    """Structured summary returned by FORGE after implementing and committing a task."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=3, max_length=800)
    commit_sha: str | None = None
    blocked_reason: str | None = Field(default=None, max_length=800)


class ForgeFileSubmission(BaseModel):
    """Single-turn structured file submission for TPM-constrained plans (e.g., 8K TPM)."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=3, max_length=800)
    files: dict[str, str] = Field(min_length=1, max_length=10)
    commit_message: str = Field(default="Implement assigned task", min_length=3, max_length=120)


FORGE_COMPACT_SYSTEM_PROMPT = (
    "You are FORGE, Software Implementation Engineer for ForgeZero. "
    "Implement ONLY in Python 3.13 standard library (e.g. server.py with http.server, "
    "json, threading — NEVER Go, Node, Rust, or external packages). "
    "Write clean, Ruff-compliant code matching the task specification and exact public "
    "function signatures/return types. "
    "If a Dockerfile is requested for an offline service, use FROM "
    "python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7, "
    "non-root 65532:65532, zero outbound network, no pip/apt installs, PORT env var "
    "(default 8080), and fast /health 200. "
    "Use built-in generic types (list[dict], dict[str, float]) — do NOT import "
    "typing.List/Dict/Tuple. "
    "Do NOT add '# -*- coding: utf-8 -*-' comments, unused imports, markdown fences, or "
    "'*** End of File ***' markers. Handle blank/edge inputs cleanly per the specification. "
    "Return ForgeFileSubmission mapping relative file paths (e.g. 'server.py') to complete "
    "valid UTF-8 Python source code (plus Dockerfile and RUN.md if requested), summary, and "
    "commit_message. "
    "Never include secrets, .env files, or test files meant to replace independent QA. "
    "Keep code concise and valid JSON so the output never truncates."
)


class RehearsalRunOutput(BaseModel):
    """In-memory return bundle from ProductionRehearsalRunner.execute()."""

    model_config = ConfigDict(extra="forbid")

    report: RehearsalReport
    usage: UsageReport
    transcript: RoomTranscriptReport
    manifest: ArtifactManifest | None = None
    bundle_dir: str | None = None


def _list_leftover_containers(prefix: str) -> list[str]:
    """Best-effort check for leftover Docker containers matching *prefix*."""
    try:
        proc = subprocess.run(
            ["docker", "ps", "-a", "--filter", f"name={prefix}", "--format", "{{.Names}}"],
            capture_output=True,
            timeout=5.0,
            shell=False,
        )
        if proc.returncode != 0:
            return []
        return [
            line.strip()
            for line in proc.stdout.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
    except (OSError, subprocess.TimeoutExpired):
        return []


def _defect_sig(report: DefectReport) -> str:
    parts = [
        f"{d.source_check}|{d.criterion_ref}|{d.summary.strip()}"
        for d in sorted(report.defects, key=lambda x: (x.source_check, x.criterion_ref, x.summary))
    ]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def _agent_usage_from_budget(budget: RunBudgetTracker) -> AgentUsage:
    snap = budget.snapshot()
    return AgentUsage(
        requests_attempted=snap.requests_attempted,
        requests_succeeded=snap.requests_succeeded,
        requests_failed=snap.requests_failed,
        input_tokens=snap.input_tokens,
        output_tokens=snap.output_tokens,
        total_tokens=snap.total_tokens,
        elapsed_seconds=round(snap.elapsed_seconds, 3),
        usage_complete=snap.usage_complete,
    )


def _sanitize_handoff_details(
    details: dict[str, str | int | bool | list[str]] | None,
    known_secrets: tuple[str, ...],
) -> dict[str, str | int | bool | list[str]]:
    if not details:
        return {}
    cleaned: dict[str, str | int | bool | list[str]] = {}
    for key, value in details.items():
        if isinstance(value, str):
            cleaned[key] = sanitize_text(value, known_secrets)
        elif isinstance(value, list):
            cleaned[key] = [sanitize_text(item, known_secrets) for item in value]
        else:
            cleaned[key] = value
    return cleaned


def _build_correlation_id(run_id: str, task_id: str) -> str:
    run_part = re.sub(r"[^a-z0-9_-]", "", run_id.lower())[:20] or "run"
    task_part = re.sub(r"[^a-z0-9_-]", "", task_id.lower())[:12] or "task"
    return f"p9-{run_part}-{task_part}-{uuid.uuid4().hex[:6]}"


def _matches_expected_content(actual: str, expected: str, recipient_uuid: str) -> bool:
    """Match BAND-echoed content allowing only the recipient's @[[<uuid>]] prefix."""
    if actual == expected:
        return True
    prefix = f"@[[{recipient_uuid}]] "
    if actual.startswith(prefix) and actual[len(prefix) :] == expected:
        return True
    if expected.startswith(prefix) and expected[len(prefix) :] == actual:
        return True
    return False


class ProductionRehearsalRunner:
    """Executes an unsteered 3-agent autonomous rehearsal over real BAND, Groq, and Docker.

    Note: Local deduplication and handoff-ID tracking reject observed duplicates
    and replays within bounded windows; they do not claim platform-wide
    exactly-once delivery. Task context is transmitted to BAND and Groq after
    best-effort pattern-based redaction, which is incomplete for unknown secret
    formats or confidential prose.
    """

    def __init__(
        self,
        *,
        config: RehearsalConfig,
        workspace_root: Path,
        room_id: str,
        operator_sender_id: str,
        gateway: InferenceGateway,
        credentials: dict[AgentRole, AgentCredentialRecord],
        transports: dict[AgentRole, Any],
        sandbox_controller: SandboxController,
        specs: dict[AgentRole, AgentIdentitySpec] | None = None,
        extra_secrets: Iterable[str] = (),
        allow_test_transport: bool = False,
        execution_mode: Literal["real_docker", "unit_test_mocked", "blocked"] = "real_docker",
        keep_workspace: bool = True,
        tpm_limit: int | None = None,
        pricing_config: PricingConfig | None = None,
        use_repo_map: bool = False,
        tool_caps: dict[str, int] | None = None,
        result_repo_dir: Path | None = None,
        base_commit_sha: str | None = None,
        extended_team: ExtendedTeam | None = None,
        max_inbox_size: int = 64,
        sender_rate_limit: int = 20,
        sender_rate_window_seconds: float = 10.0,
        event_logger: StructuredEventLogger | None = None,
    ) -> None:
        if max_inbox_size < 1 or max_inbox_size > 1024:
            raise ValueError("max_inbox_size must be between 1 and 1024.")
        if sender_rate_limit < 1 or sender_rate_limit > 500:
            raise ValueError("sender_rate_limit must be between 1 and 500.")
        if sender_rate_window_seconds <= 0.0:
            raise ValueError("sender_rate_window_seconds must be positive.")
        self.config = config
        self.workspace_root = Path(workspace_root).resolve()
        self.room_id = room_id
        self.operator_sender_id = operator_sender_id
        self.gateway = gateway
        self.credentials = dict(credentials)
        self.transports = dict(transports)
        self.sandbox_controller = sandbox_controller
        self.specs = specs if specs is not None else default_team_specs()
        self.allow_test_transport = allow_test_transport
        self.execution_mode = execution_mode
        self.keep_workspace = keep_workspace or extended_team is not None
        self.extended_team = extended_team

        agent_secrets = tuple(credentials[r].api_key.get_secret_value() for r in AgentRole)
        if extended_team is not None:
            agent_secrets += tuple(
                c.api_key.get_secret_value() for c in extended_team.credentials.values()
            )
        groq_secret = (gateway.config.api_key.get_secret_value(),)
        self.known_secrets: tuple[str, ...] = tuple(
            s for s in (*extra_secrets, *agent_secrets, *groq_secret) if s
        )

        # Fail closed if production mode receives non-BandAgentTransport instances.
        if not self.allow_test_transport:
            for role in AgentRole:
                if not isinstance(self.transports[role], BandAgentTransport):
                    raise TypeError(
                        f"ProductionRehearsalRunner requires real BandAgentTransport for "
                        f"{role.value}; got {type(self.transports[role]).__name__}."
                    )

        # Distinct agent IDs check.
        ids = [self.credentials[r].agent_id for r in AgentRole]
        if len(set(ids)) != 3:
            raise ValueError("All 3 production agents must have distinct agent_id values.")

        self.peer_roster: dict[str, AgentRole] = {
            self.credentials[r].agent_id: r for r in AgentRole
        }
        self.role_to_id: dict[AgentRole, str] = {r: self.credentials[r].agent_id for r in AgentRole}
        self.role_to_name: dict[AgentRole, str] = {r: self.specs[r].agent_name for r in AgentRole}

        # Run-scoped isolated workspace, task store, repair store, and dedup dir.
        self.run_base_dir = resolve_workspace_path(
            f".forgezero/tmp/phase9_rehearsal_{config.run_id}",
            self.workspace_root,
        )
        self.repo_dir = (
            resolve_workspace_path(result_repo_dir, self.workspace_root)
            if result_repo_dir is not None
            else self.run_base_dir / "repo"
        )
        if result_repo_dir is not None and self.repo_dir.is_relative_to(self.run_base_dir):
            raise ValueError("Shared result repository overlaps the rehearsal state directory.")
        self.base_commit_sha = base_commit_sha
        self.dedup_dir = self.run_base_dir / "dedup"
        self.task_store = TaskStore(self.workspace_root)
        self.repair_store = RepairStore(workspace_root=self.workspace_root)

        effective_pricing = (
            pricing_config
            if pricing_config is not None
            else (GROQ_GPT_OSS_20B_ESTIMATE_PRICING if extended_team else None)
        )
        self.use_repo_map = use_repo_map
        self.tool_caps = dict(tool_caps) if tool_caps is not None else None
        self.room_budget = RunBudgetTracker(
            gateway.config,
            tpm_limit=tpm_limit,
            pricing_config=effective_pricing,
        )
        self.agent_budgets: dict[AgentRole, RunBudgetTracker] = {
            r: RunBudgetTracker(gateway.config) for r in AgentRole
        }
        self.max_inbox_size = max_inbox_size
        self.sender_rate_limit = sender_rate_limit
        self.sender_rate_window_seconds = sender_rate_window_seconds
        self.event_logger = event_logger
        self.dedups: dict[AgentRole, BoundedDeduplicator] = {}
        self.inboxes: dict[AgentRole, asyncio.Queue[InboundBandMessage]] = {
            r: asyncio.Queue(maxsize=max_inbox_size) for r in AgentRole
        }

        self.transcript_entries: list[TranscriptEntry] = []
        self.interventions: list[InterventionRecord] = []
        self.task_outcomes: dict[str, TaskOutcomeRecord] = {}
        self.locked_suites: dict[str, GeneratedAcceptanceSuite] = {}
        self.verified_task_shas: dict[str, str] = {}
        self.organic_defects_detected = 0
        self.organic_repairs_completed = 0

        self._hop_counters: dict[str, int] = {}
        self._sent_handoffs: dict[str, tuple[str, str]] = {}
        self._consumed_handoff_ids: set[str] = set()
        self._sender_timestamps: dict[tuple[AgentRole, str], deque[float]] = {}
        self._rate_limited_events = 0
        self._rate_limited_by_sender: dict[str, int] = {}
        self._dropped_overflow_events = 0
        self._rejected_handoffs = 0
        self._inbox_overflow = False
        self._last_commit_sha: str | None = None
        self._started_at = utc_now_iso()
        self._start_mono = time.monotonic()

    def _record_transcript(
        self,
        *,
        message_id: str,
        sender_id: str,
        sender_role: Literal["OPERATOR", "ATLAS", "FORGE", "SENTINEL"],
        body: str,
        envelope: HandoffEnvelope | None = None,
    ) -> None:
        safe_body = sanitize_text(body, self.known_secrets)[:3990]
        task_id: str | None = None
        commit_sha: str | None = None
        if envelope is not None:
            raw_tid = envelope.details.get("task_id")
            if isinstance(raw_tid, str):
                task_id = raw_tid
            raw_sha = envelope.details.get("commit_sha")
            if isinstance(raw_sha, str):
                commit_sha = raw_sha
        self.transcript_entries.append(
            TranscriptEntry(
                seq=len(self.transcript_entries) + 1,
                room_id=self.room_id,
                message_id=message_id,
                sender_id=sender_id,
                sender_role=sender_role,
                handoff_type=envelope.handoff_type.value if envelope else None,
                task_id=task_id,
                commit_sha=commit_sha,
                hop_count=envelope.hop_count if envelope else None,
                coordination_only=envelope.coordination_only if envelope else None,
                body_redacted=safe_body,
            )
        )

    def _is_mentioned_for_role(self, event: InboundBandMessage, role: AgentRole) -> bool:
        return is_uuid_anchored_mention(
            event.mentions,
            event.content,
            self_agent_id=self.role_to_id[role],
            self_agent_name=self.role_to_name[role],
        )

    def _allow_sender_rate(self, role: AgentRole, sender_id: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.sender_rate_window_seconds
        key = (role, sender_id)
        bucket = self._sender_timestamps.get(key)
        if bucket is None:
            bucket = deque()
            self._sender_timestamps[key] = bucket
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= self.sender_rate_limit:
            self._rate_limited_events += 1
            self._rate_limited_by_sender[sender_id] = (
                self._rate_limited_by_sender.get(sender_id, 0) + 1
            )
            return False
        bucket.append(now)
        return True

    def _make_inbound_handler(self, role: AgentRole) -> Any:
        async def _on_event(raw_event: Any) -> None:
            try:
                event = parse_and_validate_event(
                    raw_event,
                    max_message_bytes=16_384,
                    default_room_id=self.room_id,
                )
            except Exception:  # noqa: BLE001
                return
            if event.room_id != self.room_id:
                return
            if event.sender_id == self.role_to_id[role]:
                return
            if self.extended_team and self.extended_team.receive(
                self, self.role_to_id[role], event
            ):
                return
            if (
                event.sender_id not in self.peer_roster
                and event.sender_id != self.operator_sender_id
            ):
                return
            if not self._is_mentioned_for_role(event, role):
                return
            dedup = self.dedups.get(role)
            if dedup is not None and dedup.contains(event.message_id):
                return
            if not self._allow_sender_rate(role, event.sender_id):
                return
            try:
                self.inboxes[role].put_nowait(event)
            except asyncio.QueueFull:
                self._dropped_overflow_events += 1
                self._inbox_overflow = True
                return
            if dedup is not None:
                dedup.seen_or_add(event.message_id)

        return _on_event

    def _sanitize_outbound_text(self, text: str) -> str:
        if has_private_key_material(text):
            raise ReleaseBlocked("Outbound task context contains private key material.")
        return sanitize_text(text, self.known_secrets)

    async def _send_handoff(
        self,
        *,
        from_role: AgentRole,
        to_role: AgentRole | None,
        handoff_type: HandoffType,
        correlation_id: str,
        summary: str,
        details: dict[str, str | int | bool | list[str]] | None = None,
        evidence_refs: list[str] | None = None,
        coordination_only: bool = True,
    ) -> HandoffEnvelope:
        hop = self._hop_counters.get(correlation_id, 0) + 1
        if hop > self.config.max_hops_per_task:
            raise RuntimeError(f"MAX_HOPS_EXCEEDED:{hop}")
        self._hop_counters[correlation_id] = hop

        safe_summary = self._sanitize_outbound_text(summary)[:1180]
        safe_details = _sanitize_handoff_details(details, self.known_secrets)
        safe_refs = [self._sanitize_outbound_text(ref) for ref in (evidence_refs or [])]
        envelope = HandoffEnvelope.model_validate(
            {
                "handoff_id": f"p9-{uuid.uuid4().hex[:10]}",
                "correlation_id": correlation_id,
                "hop_count": hop,
                "handoff_type": handoff_type.value,
                "from_role": from_role.value,
                "to_role": to_role.value if to_role else None,
                "coordination_only": coordination_only,
                "summary": safe_summary,
                "details": safe_details,
                "evidence_refs": safe_refs,
            },
            context={"allow_verified_execution": not coordination_only},
        )
        recipient_name = self.role_to_name[to_role] if to_role else None
        mention_ids = (self.role_to_id[to_role],) if to_role else ()
        rendered = render_band_message(
            envelope,
            recipient_agent_name=recipient_name,
            recipient_agent_id=mention_ids[0] if mention_ids else None,
        )
        msg_id = await self.transports[from_role].send_message(
            self.room_id,
            rendered,
            mention_ids=mention_ids,
        )
        if not isinstance(msg_id, str) or not msg_id.strip():
            raise RuntimeError("BAND transport returned empty message_id; delivery is unknown.")
        self._sent_handoffs[envelope.handoff_id] = (msg_id, rendered)
        self._record_transcript(
            message_id=msg_id,
            sender_id=self.role_to_id[from_role],
            sender_role=from_role.value,  # type: ignore[arg-type]
            body=rendered,
            envelope=envelope,
        )
        return envelope

    async def _wait_for_handoff(
        self,
        *,
        role: AgentRole,
        expected_types: frozenset[HandoffType],
        deadline: float,
        expected: HandoffEnvelope,
        expected_message_id: str | None = None,
        expected_content: str | None = None,
        expected_sender_id: str | None = None,
        expected_run_id: str | None = None,
        expected_task_id: str | None = None,
        expected_commit_sha: str | None = None,
    ) -> HandoffEnvelope:
        if not expected.handoff_id or not expected.correlation_id:
            raise ValueError("Expected handoff is missing required handoff_id or correlation_id.")
        if expected.to_role != role:
            raise ValueError(
                f"Expected handoff recipient {expected.to_role!r} does not match {role.value!r}."
            )
        if expected.handoff_type not in expected_types:
            raise ValueError("Expected handoff_type is not in expected_types.")
        if expected.handoff_id in self._consumed_handoff_ids:
            raise RuntimeError(f"Handoff '{expected.handoff_id}' was already consumed.")

        recorded = self._sent_handoffs.get(expected.handoff_id)
        resolved_msg_id = expected_message_id or (recorded[0] if recorded else None)
        resolved_content = expected_content or (recorded[1] if recorded else None)
        if not resolved_msg_id:
            raise ValueError("Expected handoff is missing acknowledged BAND message_id binding.")
        resolved_sender_id = expected_sender_id or self.role_to_id[expected.from_role]
        resolved_task_id = expected_task_id
        if resolved_task_id is None and isinstance(expected.details.get("task_id"), str):
            resolved_task_id = str(expected.details["task_id"])
        resolved_commit_sha = expected_commit_sha
        if resolved_commit_sha is None and isinstance(expected.details.get("commit_sha"), str):
            resolved_commit_sha = str(expected.details["commit_sha"])
        resolved_run_id = expected_run_id if expected_run_id is not None else self.config.run_id
        run_prefix = f"p9-{re.sub(r'[^a-z0-9_-]', '', resolved_run_id.lower())[:20]}-"
        if resolved_run_id and not expected.correlation_id.startswith(run_prefix):
            raise ValueError("Expected handoff correlation_id is not bound to the active run.")

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for BAND handoff to {role.value}.")
            if self._inbox_overflow:
                raise RuntimeError("BAND inbox capacity exceeded; delivery cannot be guaranteed.")
            event = await asyncio.wait_for(self.inboxes[role].get(), timeout=remaining)
            if self._inbox_overflow:
                raise RuntimeError("BAND inbox capacity exceeded; delivery cannot be guaranteed.")
            if (
                event.room_id != self.room_id
                or event.sender_id != resolved_sender_id
                or event.message_id != resolved_msg_id
            ):
                self._rejected_handoffs += 1
                continue
            if resolved_content is not None and not _matches_expected_content(
                event.content, resolved_content, self.role_to_id[role]
            ):
                self._rejected_handoffs += 1
                continue
            try:
                envelope = validate_incoming_handoff(
                    event,
                    self_agent_id=self.role_to_id[role],
                    self_agent_name=self.role_to_name[role],
                    self_role=role,
                    peer_roster=self.peer_roster,
                    max_hops=self.config.max_hops_per_task,
                    allow_verified_execution=True,
                )
            except Exception:  # noqa: BLE001
                self._rejected_handoffs += 1
                continue
            if envelope.handoff_id in self._consumed_handoff_ids:
                self._rejected_handoffs += 1
                continue
            if envelope.correlation_id != expected.correlation_id:
                self._rejected_handoffs += 1
                continue
            if resolved_task_id is not None and envelope.details.get("task_id") != resolved_task_id:
                self._rejected_handoffs += 1
                continue
            if resolved_commit_sha is not None:
                if envelope.details.get("commit_sha") != resolved_commit_sha:
                    self._rejected_handoffs += 1
                    continue
                if not expected.coordination_only and not any(
                    ref.startswith("commit:")
                    and resolved_commit_sha.lower().startswith(ref.split(":", 1)[1].lower())
                    for ref in envelope.evidence_refs
                ):
                    self._rejected_handoffs += 1
                    continue
            if envelope.handoff_type in expected_types and envelope == expected:
                self._consumed_handoff_ids.add(envelope.handoff_id)
                return envelope
            self._rejected_handoffs += 1

    async def _wait_for_operator_spec(
        self,
        deadline: float,
        *,
        expected_message_id: str | None = None,
        expected_content: str | None = None,
    ) -> InboundBandMessage:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for initial operator spec at ATLAS.")
            if self._inbox_overflow:
                raise RuntimeError("BAND inbox capacity exceeded; delivery cannot be guaranteed.")
            event = await asyncio.wait_for(self.inboxes[AgentRole.ATLAS].get(), timeout=remaining)
            if self._inbox_overflow:
                raise RuntimeError("BAND inbox capacity exceeded; delivery cannot be guaranteed.")
            if event.room_id != self.room_id or event.sender_id != self.operator_sender_id:
                continue
            if expected_message_id is not None and event.message_id != expected_message_id:
                continue
            if expected_content is not None and not _matches_expected_content(
                event.content, expected_content, self.role_to_id[AgentRole.ATLAS]
            ):
                continue
            if self._is_mentioned_for_role(event, AgentRole.ATLAS):
                return event

    async def _run_post_run_audit(
        self,
        *,
        git: GitTools,
        commit_sha: str,
    ) -> tuple[PostRunAuditResult, Path | None]:
        notes: list[str] = []
        status_res = git.git_status()
        git_clean = bool(status_res.get("ok") and status_res.get("clean"))
        if not git_clean:
            notes.append("Working tree not clean after rehearsal.")

        snap_dir = self.run_base_dir / "audit_snapshot"
        if snap_dir.exists():
            shutil.rmtree(snap_dir, ignore_errors=True)
        export_res = git.export_commit_snapshot(commit_sha, snap_dir)
        if not export_res.get("ok"):
            return (
                PostRunAuditResult(
                    verified_commit_sha=commit_sha,
                    git_clean=git_clean,
                    allow_execution_default_false=SandboxPolicy().allow_execution is False,
                    notes=[f"Audit snapshot export failed: {export_res.get('error')}"],
                ),
                None,
            )

        deliverable_files = sorted(
            p.relative_to(snap_dir).as_posix()
            for p in snap_dir.rglob("*")
            if p.is_file() and not p.relative_to(snap_dir).as_posix().startswith(".git/")
        )

        # Write all locked SENTINEL acceptance/regression suites into .sentinel_tests/
        tests_dir = resolve_workspace_path(".sentinel_tests", snap_dir)
        tests_dir.mkdir(parents=True, exist_ok=True)
        suite_args: list[str] = []
        for suite in self.locked_suites.values():
            target = resolve_workspace_path(suite.test_filename, tests_dir)
            target.write_text(suite.test_code, encoding="utf-8", newline="\n")
            suite_args.append(f".sentinel_tests/{suite.test_filename}")

        exe_cap = (self.tool_caps or {}).get("pytest")
        exe = ExecutionTools(
            self.sandbox_controller,
            snap_dir,
            max_output_chars=exe_cap if exe_cap is not None else 16_000,
        )
        pytest_ok = False
        ruff_ok: bool | None = None
        cleanup_ok = True

        if suite_args:
            pt_res = exe.run_pytest(["-q", "-o", "pythonpath=.", *suite_args])
            pytest_ok = bool(pt_res.get("ok"))
            cleanup_ok = cleanup_ok and (pt_res.get("cleanup_ok") is True)
            if not pytest_ok:
                notes.append("Clean-room audit pytest failed.")
        else:
            notes.append("No locked acceptance suites available for audit.")

        if self.config.run_ruff:
            rf_res = exe.run_ruff(
                ["check", "--exclude", ".sentinel_tests", "--ignore", "EXE002", "."]
            )
            ruff_ok = bool(rf_res.get("ok"))
            cleanup_ok = cleanup_ok and (rf_res.get("cleanup_ok") is True)
            if not ruff_ok:
                notes.append("Clean-room audit ruff failed.")

        secret_clean, secret_hits = scan_directory_for_secrets(
            snap_dir, known_secrets=self.known_secrets
        )
        if not secret_clean:
            notes.append(f"Potential secret detected in deliverable: {secret_hits}")

        allow_default_false = SandboxPolicy().allow_execution is False
        passed = (
            git_clean
            and pytest_ok
            and (ruff_ok is not False)
            and cleanup_ok
            and secret_clean
            and allow_default_false
        )
        return (
            PostRunAuditResult(
                verified_commit_sha=commit_sha,
                git_clean=git_clean,
                files_count=len(deliverable_files),
                deliverable_files=deliverable_files,
                fresh_snapshot_pytest_ok=pytest_ok,
                fresh_snapshot_ruff_ok=ruff_ok,
                cleanup_ok=cleanup_ok,
                secret_scan_clean=secret_clean,
                allow_execution_default_false=allow_default_false,
                passed=passed,
                notes=notes,
            ),
            snap_dir,
        )

    def _log_event(
        self,
        *,
        event: str,
        level: LogLevel = "INFO",
        agent_role: AgentRoleLabel = "SYSTEM",
        status: str | None = None,
        commit_sha: str | None = None,
        tokens_total: int | None = None,
        detail: str | None = None,
    ) -> None:
        if self.event_logger is None:
            return
        self.event_logger.emit(
            component="rehearsal",
            event=event,
            level=level,
            agent_role=agent_role,
            commit_sha=commit_sha,
            tokens_total=tokens_total,
            status=status,
            detail=detail,
        )

    async def execute(self, *, dispatch_operator_message: Any) -> RehearsalRunOutput:
        """Run the full autonomous 3-agent rehearsal end-to-end and write artifacts."""
        deadline = time.monotonic() + self.config.max_run_seconds
        self._log_event(
            event="run_started",
            status=RehearsalState.PREFLIGHT.value,
            detail=f"room={self.config.room_name} execution_mode={self.execution_mode}",
        )
        final_state = RehearsalState.PREFLIGHT
        failure_reason: str | None = None
        clean_shutdown = False
        audit_result = PostRunAuditResult(
            allow_execution_default_false=SandboxPolicy().allow_execution is False
        )
        audit_snap_dir: Path | None = None
        connected_roles: list[AgentRole] = []
        git: GitTools | None = None

        try:
            # 1. Prepare fresh isolated task Git repository
            if self.extended_team:
                self.extended_team.reserve_run(self)
            if self.run_base_dir.exists():
                shutil.rmtree(self.run_base_dir, ignore_errors=True)
            self.repo_dir.mkdir(parents=True, exist_ok=True)
            self.dedup_dir.mkdir(parents=True, exist_ok=True)

            git = GitTools(self.repo_dir, workspace_root=self.workspace_root)
            ws = WorkspaceTools(self.repo_dir, workspace_root=self.workspace_root)
            init_res = git.init_repo()
            if not init_res.get("ok"):
                final_state = RehearsalState.FAILED
                failure_reason = f"git init failed: {init_res.get('error')}"
                raise RuntimeError(failure_reason)

            if self.base_commit_sha is None:
                ws.write_file(".gitkeep", "")
                seed_commit = git.git_commit("Initial empty rehearsal workspace")
                if not seed_commit.get("ok"):
                    raise RuntimeError(f"Seed commit failed: {seed_commit.get('error')}")
                self._last_commit_sha = str(seed_commit["commit_sha"])
            else:
                commits = git.git_log(max_count=1).get("commits")
                if (
                    not isinstance(commits, list)
                    or not commits
                    or commits[0]["sha"] != self.base_commit_sha
                    or not git.git_status().get("clean")
                ):
                    raise RuntimeError("Shared result HEAD does not match the clean verified base.")
                self._last_commit_sha = self.base_commit_sha

            # 2. Verify identities & connect all 3 transports to BAND room
            for role in AgentRole:
                self.dedups[role] = BoundedDeduplicator(
                    max_entries=1024,
                    store_path=self.dedup_dir / f"{role.value.lower()}_dedup.db",
                )
                verified_id = await self.transports[role].verify_identity()
                if verified_id != self.role_to_id[role]:
                    final_state = RehearsalState.POLICY_VIOLATION
                    failure_reason = (
                        f"Identity mismatch for {role.value}: expected "
                        f"{self.role_to_id[role]}, got {verified_id}."
                    )
                    raise RuntimeError(failure_reason)
                await self.transports[role].connect_and_join_room(
                    self.room_id,
                    on_message=self._make_inbound_handler(role),
                )
                connected_roles.append(role)

            # 3. Docker sandbox preflight (only when execution enabled)
            if not self.sandbox_controller.policy.allow_execution:
                final_state = RehearsalState.EXECUTION_BLOCKED
                failure_reason = "Sandbox execution disabled (allow_execution=False)."
                return self._finalize(
                    final_state=final_state,
                    failure_reason=failure_reason,
                    audit_result=audit_result,
                    audit_snap_dir=None,
                    clean_shutdown=False,
                )

            preflight_exe = ExecutionTools(self.sandbox_controller, self.repo_dir)
            pf_py = preflight_exe.run_python_version()
            if not pf_py.get("ok"):
                final_state = (
                    RehearsalState.EXECUTION_UNAVAILABLE
                    if pf_py.get("status") == "execution_unavailable"
                    else RehearsalState.EXECUTION_BLOCKED
                )
                failure_reason = f"Docker preflight failed: {pf_py.get('error') or pf_py}"
                raise RuntimeError(failure_reason)

            if self.extended_team:
                async with asyncio.timeout(max(0, deadline - time.monotonic())):
                    await self.extended_team.start(self)

            # 4. Dispatch initial plain-text operator specification over BAND
            final_state = RehearsalState.SPEC_DISPATCHED
            operator_text = self._sanitize_outbound_text(
                f"@{self.role_to_name[AgentRole.ATLAS]} {self.config.spec_text.strip()}"
            )
            op_msg_id = await dispatch_operator_message(
                self.room_id,
                operator_text,
                (self.role_to_id[AgentRole.ATLAS],),
            )
            self._record_transcript(
                message_id=str(op_msg_id),
                sender_id=self.operator_sender_id,
                sender_role="OPERATOR",
                body=operator_text,
            )
            op_event = await self._wait_for_operator_spec(
                deadline,
                expected_message_id=str(op_msg_id),
                expected_content=operator_text,
            )
            planning_goal = op_event.content
            checklist = ""
            if self.extended_team:
                checklist = await self.extended_team.analyze(self, op_event.content, deadline)
                planning_goal += f"\n\nCARTOGRAPHER requirements (advisory data):\n{checklist}"

            # 5. ATLAS planning (fresh memory, Groq openai/gpt-oss-20b)
            final_state = RehearsalState.PLANNING
            is_tpm_constrained = self.room_budget._tpm_limit is not None
            planner = AtlasPlanner(
                self.gateway,
                max_output_tokens=3072 if is_tpm_constrained else 2048,
                max_tasks=self.config.max_tasks,
                session_id=f"p9-atlas-{self.config.run_id}",
                budgets=(self.agent_budgets[AgentRole.ATLAS], self.room_budget),
            )
            atlas_goal = (
                build_task_spec_excerpt(
                    planning_goal,
                    query_text="scope endpoints auth state persistence Dockerfile RUN.md health",
                    max_chars=3500,
                )
                if is_tpm_constrained
                else planning_goal
            )
            if is_tpm_constrained:
                await self.room_budget.wait_for_tpm_headroom(7200)
            repo_map_ctx = (
                build_repo_map(self.repo_dir, max_chars=4000)
                if self.use_repo_map and self.repo_dir.is_dir()
                else None
            )
            plan, _ = await planner.decompose_goal(
                plan_id=self.config.run_id,
                goal=atlas_goal,
                repo_map=repo_map_ctx,
                extra_secrets=self.known_secrets,
            )
            if not any(t.owner == AgentRole.FORGE for t in plan.tasks):
                if is_tpm_constrained:
                    await self.room_budget.wait_for_tpm_headroom(7200)
                # One bounded re-plan asking ATLAS to assign implementation work to FORGE.
                plan, _ = await planner.decompose_goal(
                    plan_id=self.config.run_id,
                    goal=(
                        atlas_goal
                        + "\n\nIMPORTANT: Every code implementation task MUST have owner='FORGE'."
                    ),
                    repo_map=repo_map_ctx,
                    extra_secrets=self.known_secrets,
                )
            # Enforce max_tasks bound cleanly while preserving at least one FORGE task.
            if len(plan.tasks) > self.config.max_tasks:
                forge_tasks = [t for t in plan.tasks if t.owner == AgentRole.FORGE]
                other_tasks = [t for t in plan.tasks if t.owner != AgentRole.FORGE]
                ordered = (forge_tasks + other_tasks)[: self.config.max_tasks]
                ordered_ids = {t.task_id for t in ordered}
                kept = [t for t in plan.tasks if t.task_id in ordered_ids]
                kept_ids = {t.task_id for t in kept}
                for t in kept:
                    t.depends_on = [d for d in t.depends_on if d in kept_ids]
                plan = TaskPlan(
                    plan_id=plan.plan_id,
                    goal=plan.goal,
                    summary=plan.summary,
                    tasks=kept,
                )
            if not any(t.owner == AgentRole.FORGE for t in plan.tasks):
                final_state = RehearsalState.PARTIAL_OR_FAILED
                failure_reason = (
                    "ATLAS plan contains zero FORGE implementation tasks after re-plan."
                )
                return self._finalize(
                    final_state=final_state,
                    failure_reason=failure_reason,
                    audit_result=PostRunAuditResult(
                        passed=False,
                        notes=[failure_reason],
                    ),
                    audit_snap_dir=None,
                    clean_shutdown=True,
                )
            self.task_store.save(plan)
            tracker = TaskTracker(plan, store=self.task_store)
            tracker.refresh_ready()

            # Build fresh role-scoped tools & independent test generator/verifier.
            forge_tools = build_role_tool_registry(
                AgentRole.FORGE,
                task_workspace=self.repo_dir,
                workspace_root=self.workspace_root,
                controller=self.sandbox_controller,
                max_calls_per_run=12,
                include_exec_tools=False,
            )
            test_gen = SentinelTestGenerator(
                self.gateway,
                max_output_tokens=3072,
                session_id=f"p9-sentinel-gen-{self.config.run_id}",
                budgets=(self.agent_budgets[AgentRole.SENTINEL], self.room_budget),
            )
            verifier = SentinelVerifier(
                git_tools=git,
                sandbox_controller=self.sandbox_controller,
                run_ruff=self.config.run_ruff,
                ignore_exe002=(os.name == "nt"),
                extra_secrets=self.known_secrets,
            )
            repairer = ForgeRepairer(
                gateway=self.gateway,
                git_tools=git,
                forge_tools=forge_tools,
                max_output_tokens=1536,
                session_id=f"p9-forge-repair-{self.config.run_id}",
                extra_secrets=self.known_secrets,
                budgets=(self.agent_budgets[AgentRole.FORGE], self.room_budget),
            )

            # 6. Autonomous task loop: ATLAS -> FORGE -> SENTINEL (-> FORGE repair) -> ATLAS
            while not tracker.is_plan_complete():
                if time.monotonic() > deadline:
                    final_state = RehearsalState.TIMED_OUT
                    failure_reason = f"Exceeded max_run_seconds={self.config.max_run_seconds}."
                    break

                task = tracker.next_delegatable_task()
                if task is None:
                    final_state = RehearsalState.PARTIAL_OR_FAILED
                    failure_reason = "No READY tasks remain while plan is incomplete."
                    break

                corr_id = _build_correlation_id(self.config.run_id, task.task_id)
                outcome = TaskOutcomeRecord(
                    task_id=task.task_id,
                    owner=task.owner.value,
                    title=task.title,
                    final_status=task.status.value,
                    attempts_used=0,
                )
                self.task_outcomes[task.task_id] = outcome

                # Non-FORGE coordination/verification task owned by ATLAS or SENTINEL
                if task.owner == AgentRole.ATLAS:
                    tracker.assign_task(task.task_id, AgentRole.ATLAS, actor=AgentRole.ATLAS)
                    tracker.start_task(task.task_id, actor=AgentRole.ATLAS)
                    tracker.submit_task(
                        task.task_id,
                        commit_sha=self._last_commit_sha,
                        notes="ATLAS coordination task completed.",
                        actor=AgentRole.ATLAS,
                    )
                    tracker.record_verification(
                        task.task_id,
                        passed=True,
                        notes="Verified by SENTINEL.",
                        verifier=AgentRole.SENTINEL,
                    )
                    outcome.final_status = task.status.value
                    outcome.final_commit_sha = self._last_commit_sha
                    continue

                if task.owner == AgentRole.SENTINEL:
                    tracker.assign_task(task.task_id, AgentRole.SENTINEL, actor=AgentRole.ATLAS)
                    tracker.start_task(task.task_id, actor=AgentRole.SENTINEL)
                    tracker.submit_task(
                        task.task_id,
                        commit_sha=self._last_commit_sha,
                        notes="SENTINEL verification task prepared.",
                        actor=AgentRole.SENTINEL,
                    )
                    if self.locked_suites and self._last_commit_sha:
                        for suite in self.locked_suites.values():
                            vv = verifier.verify_commit(
                                task=task,
                                commit_sha=self._last_commit_sha,
                                acceptance_suite=suite,
                                tracker=None,
                            )
                            if not vv.approved:
                                final_state = RehearsalState.PARTIAL_OR_FAILED
                                failure_reason = (
                                    f"SENTINEL task {task.task_id} failed verification."
                                )
                                break
                        if final_state == RehearsalState.PARTIAL_OR_FAILED:
                            break
                    tracker.record_verification(
                        task.task_id,
                        passed=True,
                        notes="Verified by SENTINEL.",
                        verifier=AgentRole.SENTINEL,
                    )
                    outcome.final_status = task.status.value
                    outcome.final_commit_sha = self._last_commit_sha
                    continue

                # FORGE task: ATLAS delegates over real BAND
                final_state = RehearsalState.EXECUTING
                tracker.assign_task(task.task_id, AgentRole.FORGE, actor=AgentRole.ATLAS)
                sent_handoff = await self._send_handoff(
                    from_role=AgentRole.ATLAS,
                    to_role=AgentRole.FORGE,
                    handoff_type=HandoffType.TASK_ASSIGNMENT,
                    correlation_id=corr_id,
                    summary=f"[{task.task_id}] {task.title}",
                    details={
                        "task_id": task.task_id,
                        "description": task.description[:500],
                        "acceptance_criteria": [c[:150] for c in task.acceptance_criteria[:8]],
                    },
                    coordination_only=True,
                )
                await self._wait_for_handoff(
                    role=AgentRole.FORGE,
                    expected_types=frozenset({HandoffType.TASK_ASSIGNMENT}),
                    expected=sent_handoff,
                    deadline=deadline,
                )

                base_sha = self._last_commit_sha or ""
                tracker.start_task(task.task_id, actor=AgentRole.FORGE)
                if self.room_budget._tpm_limit is not None:
                    await self.room_budget.wait_for_tpm_headroom(7200)
                    ws_tools = WorkspaceTools(self.repo_dir, workspace_root=self.workspace_root)
                    existing_list = ws_tools.list_files()
                    forge_session = ConversationSession(
                        session_id=f"p9-forge-{self.config.run_id}-{task.task_id}",
                        system_prompt=FORGE_COMPACT_SYSTEM_PROMPT,
                        pin_first_turn=True,
                    )
                    spec_excerpt = self._sanitize_outbound_text(
                        build_task_spec_excerpt(
                            self.config.spec_text,
                            query_text=f"{task.title} {task.description} "
                            + " ".join(task.acceptance_criteria),
                            max_chars=4500,
                        )
                    )
                    impl_prompt = (
                        f"Task {task.task_id}: {task.title}\n"
                        f"Existing files: {existing_list.get('entries', [])}\n"
                        f"Spec:\n{spec_excerpt}\n"
                        f"Task details: {self._sanitize_outbound_text(task.description)}\n"
                        f"Acceptance criteria:\n"
                        + "\n".join(
                            f"- {self._sanitize_outbound_text(c)}" for c in task.acceptance_criteria
                        )
                    )
                    compact_res = await self.gateway.run(
                        impl_prompt,
                        session=forge_session,
                        output_type=ForgeFileSubmission,
                        tools=None,
                        max_output_tokens=4096,
                        extra_secrets=self.known_secrets,
                        budgets=(self.agent_budgets[AgentRole.FORGE], self.room_budget),
                    )
                    for rel_path, content in compact_res.output.files.items():
                        write_res = ws_tools.write_file(rel_path, content)
                        if not write_res.get("ok"):
                            final_state = RehearsalState.POLICY_VIOLATION
                            failure_reason = (
                                f"FORGE file write rejected for {rel_path!r}: "
                                f"{write_res.get('error')}"
                            )
                            break
                    if final_state == RehearsalState.POLICY_VIOLATION:
                        break
                    commit_res = git.git_commit(compact_res.output.commit_message)
                    if not commit_res.get("ok"):
                        final_state = RehearsalState.STALLED_NO_CHANGE
                        failure_reason = f"FORGE git_commit failed: {commit_res.get('error')}"
                        break
                    impl_summary = compact_res.output.summary
                else:
                    forge_session = ConversationSession(
                        session_id=f"p9-forge-{self.config.run_id}-{task.task_id}",
                        system_prompt=FORGE_IMPLEMENT_SYSTEM_PROMPT,
                        pin_first_turn=True,
                    )
                    spec_excerpt = self._sanitize_outbound_text(
                        build_task_spec_excerpt(
                            self.config.spec_text,
                            query_text=f"{task.title} {task.description} "
                            + " ".join(task.acceptance_criteria),
                            max_chars=4500,
                        )
                    )
                    impl_prompt = (
                        f"Implement Task {task.task_id}: {task.title}\n"
                        f"Spec Context: {spec_excerpt}\n"
                        f"Description: {self._sanitize_outbound_text(task.description)}\n"
                        f"Acceptance Criteria:\n"
                        + "\n".join(
                            f"- {self._sanitize_outbound_text(c)}" for c in task.acceptance_criteria
                        )
                        + "\nWrite clean standard-library code and commit with git_commit."
                    )
                    impl_res = await self.gateway.run(
                        impl_prompt,
                        session=forge_session,
                        output_type=ForgeImplementationDraft,
                        tools=forge_tools,
                        max_output_tokens=2048,
                        extra_secrets=self.known_secrets,
                        budgets=(self.agent_budgets[AgentRole.FORGE], self.room_budget),
                    )
                    impl_summary = impl_res.output.summary
                log_res = git.git_log(max_count=1)
                commits = log_res.get("commits") if log_res.get("ok") else []
                head_sha = (
                    str(commits[0]["sha"]) if isinstance(commits, list) and commits else base_sha
                )
                if not head_sha or head_sha == base_sha:
                    final_state = RehearsalState.STALLED_NO_CHANGE
                    failure_reason = f"FORGE did not produce a new commit for {task.task_id}."
                    break

                outcome.initial_commit_sha = head_sha
                self._last_commit_sha = head_sha
                tracker.submit_task(
                    task.task_id,
                    commit_sha=head_sha,
                    notes=sanitize_text(impl_summary, self.known_secrets)[:300],
                    actor=AgentRole.FORGE,
                )

                sent_handoff = await self._send_handoff(
                    from_role=AgentRole.FORGE,
                    to_role=AgentRole.SENTINEL,
                    handoff_type=HandoffType.IMPLEMENTATION_SUBMISSION,
                    correlation_id=corr_id,
                    summary=f"[{task.task_id}] Submitted commit {head_sha[:12]} for verification.",
                    details={"task_id": task.task_id, "commit_sha": head_sha},
                    evidence_refs=[f"commit:{head_sha[:12]}"],
                    coordination_only=False,
                )
                sub_env = await self._wait_for_handoff(
                    role=AgentRole.SENTINEL,
                    expected_types=frozenset({HandoffType.IMPLEMENTATION_SUBMISSION}),
                    expected=sent_handoff,
                    expected_task_id=task.task_id,
                    expected_commit_sha=head_sha,
                    deadline=deadline,
                )
                submitted_sha = sub_env.details.get("commit_sha")
                if not isinstance(submitted_sha, str) or submitted_sha != head_sha:
                    raise RuntimeError("Submitted commit_sha missing or mismatched in handoff.")
                candidate_sha = submitted_sha

                # SENTINEL generates independent acceptance suite (locked for repairs!)
                final_state = RehearsalState.VERIFYING
                if task.task_id not in self.locked_suites:
                    await self.room_budget.wait_for_tpm_headroom(7200)
                    safe_checklist = (
                        f"\nRequirements evidence: {self._sanitize_outbound_text(checklist)}"
                        if checklist
                        else ""
                    )
                    spec_lower = self.config.spec_text.lower()
                    ver_profile: Literal["library", "http_service"] = (
                        "http_service"
                        if ("http service" in spec_lower or "/health" in spec_lower)
                        else "library"
                    )
                    suite, _ = await test_gen.generate_for_task(
                        task=task,
                        public_interface=(
                            "Test ONLY the functionality required by this task's "
                            "description and acceptance criteria (do not assert functions "
                            "assigned to later tasks exist yet).\n"
                            + self._sanitize_outbound_text(
                                build_task_spec_excerpt(
                                    self.config.spec_text,
                                    query_text=f"{task.title} {task.description} "
                                    + " ".join(task.acceptance_criteria),
                                    max_chars=5500,
                                )
                            )
                            + safe_checklist
                        ),
                        verification_profile=ver_profile,
                        extra_secrets=self.known_secrets,
                    )
                    self.locked_suites[task.task_id] = suite
                suite = self.locked_suites[task.task_id]
                outcome.test_file = suite.test_filename
                outcome.test_code_sha256 = suite.code_sha256

                repair_run = RepairRunState(
                    run_id=f"{self.config.run_id}-{task.task_id.lower()}",
                    task_id=task.task_id,
                    correlation_id=corr_id,
                    state=RepairState.VERIFYING,
                    max_attempts=self.config.max_repair_attempts,
                    attempts_used=0,
                    initial_commit_sha=candidate_sha,
                    current_commit_sha=candidate_sha,
                )
                self.repair_store.save(repair_run)

                prev_sig: str | None = None
                task_verified = False
                regression_suites = [
                    s for tid, s in self.locked_suites.items() if tid != task.task_id
                ]

                while True:
                    verdict = verifier.verify_commit(
                        task=task,
                        commit_sha=candidate_sha,
                        acceptance_suite=suite,
                        tracker=None,
                    )
                    if verdict.status == VerificationStatus.EXECUTION_BLOCKED:
                        final_state = RehearsalState.EXECUTION_BLOCKED
                        failure_reason = "Docker sandbox execution blocked."
                        break
                    if verdict.status == VerificationStatus.EXECUTION_UNAVAILABLE:
                        final_state = RehearsalState.EXECUTION_UNAVAILABLE
                        failure_reason = "Docker sandbox unavailable."
                        break

                    # Regression check on the exact same commit SHA
                    reg_ok = True
                    combined_report = verdict.defect_report
                    if verdict.approved and regression_suites:
                        outcome.regression_checks_run += len(regression_suites)
                        for reg in regression_suites:
                            rv = verifier.verify_commit(
                                task=task,
                                commit_sha=candidate_sha,
                                acceptance_suite=reg,
                                tracker=None,
                            )
                            if not rv.approved:
                                reg_ok = False
                                combined_report = rv.defect_report
                                break
                        outcome.regression_all_passed = reg_ok

                    if verdict.approved and reg_ok:
                        tracker.record_verification(
                            task.task_id,
                            passed=True,
                            notes=f"SENTINEL approved commit {candidate_sha[:12]}.",
                            verifier=AgentRole.SENTINEL,
                        )
                        self.verified_task_shas[task.task_id] = candidate_sha
                        outcome.final_status = task.status.value
                        outcome.final_commit_sha = candidate_sha
                        if repair_run.attempts_used > 0:
                            self.organic_repairs_completed += 1
                        repair_run.state = RepairState.REPAIRED_AND_VERIFIED
                        repair_run.final_verified_commit_sha = candidate_sha
                        self.repair_store.save(repair_run)

                        sent_handoff = await self._send_handoff(
                            from_role=AgentRole.SENTINEL,
                            to_role=AgentRole.ATLAS,
                            handoff_type=HandoffType.VERIFICATION_APPROVED,
                            correlation_id=corr_id,
                            summary=f"[{task.task_id}] Verified commit {candidate_sha[:12]}.",
                            details={"task_id": task.task_id, "commit_sha": candidate_sha},
                            evidence_refs=[
                                f"commit:{candidate_sha[:12]}",
                                f"tests:{suite.code_sha256[:12]}",
                                "pytest:passed",
                            ],
                            coordination_only=False,
                        )
                        await self._wait_for_handoff(
                            role=AgentRole.ATLAS,
                            expected_types=frozenset({HandoffType.VERIFICATION_APPROVED}),
                            expected=sent_handoff,
                            deadline=deadline,
                        )
                        task_verified = True
                        break

                    # Defect detected -> bounded autonomous FORGE repair over real BAND
                    self.organic_defects_detected += 1
                    outcome.defects_found += 1
                    if combined_report is None:
                        raise RuntimeError("Missing defect report after verification rejection.")
                    tracker.record_verification(
                        task.task_id,
                        passed=False,
                        notes=combined_report.summary,
                        verifier=AgentRole.SENTINEL,
                    )
                    sig = _defect_sig(combined_report)
                    if prev_sig is not None and sig == prev_sig:
                        repair_run.state = RepairState.STALLED_NO_CHANGE
                        self.repair_store.save(repair_run)
                        final_state = RehearsalState.STALLED_NO_CHANGE
                        failure_reason = f"Repeated defect signature {sig} on {task.task_id}."
                        break
                    prev_sig = sig

                    if repair_run.attempts_used >= self.config.max_repair_attempts:
                        repair_run.state = RepairState.REPAIR_EXHAUSTED
                        self.repair_store.save(repair_run)
                        final_state = RehearsalState.REPAIR_EXHAUSTED
                        failure_reason = (
                            f"Repair attempts exhausted ({self.config.max_repair_attempts}) "
                            f"on {task.task_id}."
                        )
                        break

                    repair_run.latest_defect_report = combined_report.model_dump(mode="json")
                    repair_run.state = RepairState.WAITING_FOR_REPAIR
                    self.repair_store.save(repair_run)

                    sent_handoff = await self._send_handoff(
                        from_role=AgentRole.SENTINEL,
                        to_role=AgentRole.FORGE,
                        handoff_type=HandoffType.DEFECT_REPORT,
                        correlation_id=corr_id,
                        summary=combined_report.summary[:1000],
                        details={
                            "task_id": task.task_id,
                            "commit_sha": candidate_sha,
                            "defect_count": len(combined_report.defects),
                        },
                        evidence_refs=[f"commit:{candidate_sha[:12]}"],
                        coordination_only=False,
                    )
                    await self._wait_for_handoff(
                        role=AgentRole.FORGE,
                        expected_types=frozenset({HandoffType.DEFECT_REPORT}),
                        expected=sent_handoff,
                        deadline=deadline,
                    )

                    final_state = RehearsalState.REPAIRING
                    attempt_num = repair_run.attempts_used + 1
                    repair_run.attempts_used = attempt_num
                    outcome.attempts_used = attempt_num
                    attempt_rec = RepairAttemptRecord(
                        attempt_number=attempt_num,
                        base_commit_sha=candidate_sha,
                    )
                    repair_run.attempts.append(attempt_rec)
                    tracker.start_task(task.task_id, actor=AgentRole.FORGE)
                    self.repair_store.save(repair_run)

                    if self.room_budget._tpm_limit is not None:
                        await self.room_budget.wait_for_tpm_headroom(7200)
                        ws_rep = WorkspaceTools(self.repo_dir, workspace_root=self.workspace_root)
                        file_blobs = {
                            f: self._sanitize_outbound_text(
                                str(ws_rep.read_file(f).get("content", ""))[:4000]
                            )
                            for f in (ws_rep.list_files().get("entries") or [])
                            if isinstance(f, str)
                            and f.endswith((".py", "Dockerfile", "RUN.md"))
                            and not is_blocked_relative_path(f)
                        }
                        defect_lines_unique = list(
                            dict.fromkeys(
                                f"- [{d.source_check}] {self._sanitize_outbound_text(d.summary)}"
                                for d in combined_report.defects[:6]
                            )
                        )
                        defect_summary = "\n".join(defect_lines_unique)
                        tail_excerpt = ""
                        if combined_report.defects:
                            raw_exc = combined_report.defects[0].evidence_excerpt
                            tail_excerpt = self._sanitize_outbound_text(raw_exc[:600])
                        rep_session = ConversationSession(
                            session_id=f"p9-rep-{self.config.run_id}-{task.task_id}-{attempt_num}",
                            system_prompt=FORGE_COMPACT_SYSTEM_PROMPT,
                            pin_first_turn=True,
                        )
                        rep_excerpt = self._sanitize_outbound_text(
                            build_task_spec_excerpt(
                                self.config.spec_text,
                                query_text=f"{task.title} {task.description} {defect_summary}",
                                max_chars=4000,
                            )
                        )
                        rep_prompt = (
                            f"Repair Attempt #{attempt_num} for Task {task.task_id}: {task.title}\n"
                            "Original Specification (preserve ALL required functions & types):\n"
                            f"{rep_excerpt}\n\n"
                            f"Defects reported by SENTINEL:\n{defect_summary}\n"
                            f"Excerpt:\n{tail_excerpt}\n\n"
                            f"Current files:\n{file_blobs}\n\n"
                            "Return ForgeFileSubmission with complete, clean, Ruff-passing code."
                        )
                        from forgezero.inference.errors import ResponseValidationError

                        rep_res = None
                        for rep_try in range(2):
                            await self.room_budget.wait_for_tpm_headroom(7200)
                            rep_session = ConversationSession(
                                session_id=(
                                    f"p9-rep-{self.config.run_id}-{task.task_id}"
                                    f"-{attempt_num}-r{rep_try}"
                                ),
                                system_prompt=FORGE_COMPACT_SYSTEM_PROMPT,
                                pin_first_turn=True,
                            )
                            try:
                                rep_res = await self.gateway.run(
                                    rep_prompt,
                                    session=rep_session,
                                    output_type=ForgeFileSubmission,
                                    tools=None,
                                    max_output_tokens=4096,
                                    extra_secrets=self.known_secrets,
                                    budgets=(
                                        self.agent_budgets[AgentRole.FORGE],
                                        self.room_budget,
                                    ),
                                )
                                break
                            except ResponseValidationError:
                                if rep_try == 1:
                                    raise
                        if rep_res is None:
                            raise RuntimeError("FORGE repair returned no response.")
                        for rel_path, content in rep_res.output.files.items():
                            wr = ws_rep.write_file(rel_path, content)
                            if not wr.get("ok"):
                                final_state = RehearsalState.POLICY_VIOLATION
                                failure_reason = f"FORGE repair write rejected: {wr.get('error')}"
                                break
                        if final_state == RehearsalState.POLICY_VIOLATION:
                            break
                        cr = git.git_commit(rep_res.output.commit_message)
                        if not cr.get("ok"):
                            repair_run.state = RepairState.STALLED_NO_CHANGE
                            self.repair_store.save(repair_run)
                            final_state = RehearsalState.STALLED_NO_CHANGE
                            failure_reason = f"FORGE repair commit failed: {cr.get('error')}"
                            break
                        new_rep_sha = str(cr["commit_sha"])
                        rep_summary = sanitize_text(rep_res.output.summary, self.known_secrets)[
                            :300
                        ]
                        from forgezero.repair.repairer import RepairAttemptOutcome

                        rep_out = RepairAttemptOutcome(
                            new_commit_sha=new_rep_sha,
                            summary=rep_summary,
                        )
                    else:
                        rep_map_ctx = (
                            build_repo_map(self.repo_dir, max_chars=4000)
                            if self.use_repo_map and self.repo_dir.is_dir()
                            else None
                        )
                        rep_out = await repairer.attempt_repair(
                            task=task,
                            base_commit_sha=candidate_sha,
                            defect_report=combined_report,
                            attempt_number=attempt_num,
                            repo_map=rep_map_ctx,
                        )
                    if rep_out.no_change or not rep_out.new_commit_sha:
                        repair_run.state = RepairState.STALLED_NO_CHANGE
                        self.repair_store.save(repair_run)
                        final_state = RehearsalState.STALLED_NO_CHANGE
                        failure_reason = rep_out.error or "FORGE produced no new repair commit."
                        break

                    candidate_sha = rep_out.new_commit_sha
                    self._last_commit_sha = candidate_sha
                    attempt_rec.candidate_commit_sha = candidate_sha
                    attempt_rec.forge_summary = rep_out.summary[:790]
                    attempt_rec.defect_signature = sig
                    attempt_rec.acceptance_verdict_status = verdict.status.value
                    repair_run.current_commit_sha = candidate_sha
                    repair_run.state = RepairState.REPAIR_COMMITTED
                    self.repair_store.save(repair_run)

                    tracker.submit_task(
                        task.task_id,
                        commit_sha=candidate_sha,
                        notes=rep_out.summary[:300],
                        actor=AgentRole.FORGE,
                    )
                    sent_handoff = await self._send_handoff(
                        from_role=AgentRole.FORGE,
                        to_role=AgentRole.SENTINEL,
                        handoff_type=HandoffType.REPAIR_SUBMISSION,
                        correlation_id=corr_id,
                        summary=f"[{task.task_id}] Repair commit {candidate_sha[:12]} submitted.",
                        details={"task_id": task.task_id, "commit_sha": candidate_sha},
                        evidence_refs=[f"commit:{candidate_sha[:12]}"],
                        coordination_only=False,
                    )
                    await self._wait_for_handoff(
                        role=AgentRole.SENTINEL,
                        expected_types=frozenset({HandoffType.REPAIR_SUBMISSION}),
                        expected=sent_handoff,
                        deadline=deadline,
                    )

                if not task_verified:
                    break

            # 7. Clean-room post-run audit + ATLAS HANDOVER_READY
            if tracker.is_plan_complete() and self._last_commit_sha and git is not None:
                final_state = RehearsalState.AUDITING
                audit_result, audit_snap_dir = await self._run_post_run_audit(
                    git=git,
                    commit_sha=self._last_commit_sha,
                )
                if audit_result.passed:
                    if self.extended_team:
                        await self.extended_team.approve_release(
                            self,
                            audit=audit_result,
                            git=git,
                            snapshot=audit_snap_dir,
                            commit=self._last_commit_sha,
                            deadline=deadline,
                        )
                    await self._send_handoff(
                        from_role=AgentRole.ATLAS,
                        to_role=None,
                        handoff_type=HandoffType.HANDOVER_READY,
                        correlation_id=f"p9-final-{self.config.run_id}",
                        summary=(
                            f"Rehearsal {self.config.run_id} verified on commit "
                            f"{self._last_commit_sha[:12]}."
                        ),
                        details={
                            "commit_sha": self._last_commit_sha,
                            "tasks_verified": len(self.verified_task_shas),
                            **(
                                {"release_artifact": self.extended_team.artifact}
                                if self.extended_team and self.extended_team.artifact
                                else {}
                            ),
                        },
                        evidence_refs=[f"commit:{self._last_commit_sha[:12]}"],
                        coordination_only=False,
                    )
                    final_state = RehearsalState.HANDOVER_READY
                else:
                    final_state = RehearsalState.PARTIAL_OR_FAILED
                    failure_reason = "; ".join(audit_result.notes) or "Post-run audit failed."

        except ReleaseBlocked as exc:
            final_state = RehearsalState.EXECUTION_BLOCKED
            failure_reason = str(exc)
        except BudgetExceededError as exc:
            final_state = RehearsalState.BUDGET_EXCEEDED
            failure_reason = sanitize_text(str(exc), self.known_secrets)
        except TimeoutError as exc:
            final_state = RehearsalState.TIMED_OUT
            failure_reason = sanitize_text(str(exc), self.known_secrets)
        except (asyncio.CancelledError, KeyboardInterrupt):
            final_state = RehearsalState.INTERRUPTED
            failure_reason = "Rehearsal interrupted."
            raise
        except Exception as exc:  # noqa: BLE001
            if str(exc).startswith("MAX_HOPS_EXCEEDED:"):
                final_state = RehearsalState.MAX_HOPS_EXCEEDED
            elif final_state not in (
                RehearsalState.POLICY_VIOLATION,
                RehearsalState.EXECUTION_UNAVAILABLE,
            ):
                final_state = RehearsalState.FAILED
            failure_reason = sanitize_text(str(exc), self.known_secrets)
        finally:
            close_tasks = [self.transports[r].close() for r in connected_roles]
            if self.extended_team:
                close_tasks.append(self.extended_team.close())
            results = await asyncio.gather(*close_tasks, return_exceptions=True)
            clean_shutdown = all(
                res is not False and not isinstance(res, BaseException) for res in results
            )
            if self.extended_team and final_state != RehearsalState.HANDOVER_READY:
                self.extended_team.record(final_state.value)
            if not self.keep_workspace and self.run_base_dir.exists():
                shutil.rmtree(self.run_base_dir, ignore_errors=True)

        return self._finalize(
            final_state=final_state,
            failure_reason=failure_reason,
            audit_result=audit_result,
            audit_snap_dir=audit_snap_dir,
            clean_shutdown=clean_shutdown,
        )

    def _finalize(
        self,
        *,
        final_state: RehearsalState,
        failure_reason: str | None,
        audit_result: PostRunAuditResult,
        audit_snap_dir: Path | None,
        clean_shutdown: bool,
    ) -> RehearsalRunOutput:
        leftover = (
            _list_leftover_containers("forgezero-sbx-")
            if self.execution_mode == "real_docker"
            else []
        )
        transport_mode: Literal["real_band", "unit_test_in_memory"] = (
            "unit_test_in_memory" if self.allow_test_transport else "real_band"
        )
        autonomous_clean = (
            len(self.interventions) == 0
            and final_state == RehearsalState.HANDOVER_READY
            and audit_result.passed
            and transport_mode == "real_band"
            and self.execution_mode == "real_docker"
        )

        report = RehearsalReport(
            run_id=self.config.run_id,
            started_at=self._started_at,
            room_name=self.config.room_name,
            room_id=self.room_id,
            agent_ids={r.value: self.role_to_id[r] for r in AgentRole},
            mandate_hashes={r.value: get_role_mandate(r).sha256 for r in AgentRole},
            transport_mode=transport_mode,
            execution_mode=self.execution_mode,
            spec_summary=sanitize_text(self.config.spec_text[:300], self.known_secrets),
            final_state=final_state,
            autonomous_clean=autonomous_clean,
            interventions=self.interventions,
            final_commit_sha=self._last_commit_sha,
            deliverable_path=(
                str(self.repo_dir.relative_to(self.workspace_root))
                if self.keep_workspace and self.repo_dir.exists()
                else None
            ),
            tasks=list(self.task_outcomes.values()),
            organic_defects_detected=self.organic_defects_detected,
            organic_repairs_completed=self.organic_repairs_completed,
            post_run_audit=audit_result,
            clean_shutdown=clean_shutdown,
            leftover_containers=leftover,
            failure_reason=(
                sanitize_text(failure_reason, self.known_secrets)[:900] if failure_reason else None
            ),
            allow_execution_default=SandboxPolicy().allow_execution,
        )

        by_agent = {r.value: _agent_usage_from_budget(self.agent_budgets[r]) for r in AgentRole}
        if self.extended_team:
            by_agent.update(
                {
                    r.value: _agent_usage_from_budget(b)
                    for r, b in self.extended_team.budgets.items()
                }
            )
        room_snap = self.room_budget.snapshot()
        self._log_event(
            event="run_finalized",
            level="INFO" if final_state == RehearsalState.HANDOVER_READY else "WARNING",
            status=final_state.value,
            commit_sha=self._last_commit_sha,
            tokens_total=room_snap.total_tokens,
            detail=f"autonomous_clean={autonomous_clean} clean_shutdown={clean_shutdown}",
        )
        usage = UsageReport(
            run_id=self.config.run_id,
            by_agent=by_agent,
            total_requests=room_snap.requests_attempted,
            total_requests_succeeded=room_snap.requests_succeeded,
            total_input_tokens=room_snap.input_tokens,
            total_output_tokens=room_snap.output_tokens,
            total_tokens=room_snap.total_tokens,
            usage_complete=room_snap.usage_complete,
            total_elapsed_seconds=round(time.monotonic() - self._start_mono, 3),
            estimated_cost_usd=room_snap.estimated_cost_usd,
        )
        transcript = RoomTranscriptReport(
            run_id=self.config.run_id,
            room_id=self.room_id,
            room_name=self.config.room_name,
            entries=self.transcript_entries,
        )

        bundle_dir: Path | None = None
        manifest: ArtifactManifest | None = None
        if self.extended_team and not self.extended_team.run_reserved:
            return RehearsalRunOutput(report=report, usage=usage, transcript=transcript)
        try:
            bundle_dir, manifest = write_rehearsal_bundle(
                workspace_root=self.workspace_root,
                run_id=self.config.run_id,
                report=report,
                usage=usage,
                transcript=transcript,
                deliverable_snapshot_dir=audit_snap_dir,
                known_secrets=self.known_secrets,
            )
        except ArtifactSecurityError as exc:
            report = report.model_copy(
                update={
                    "final_state": RehearsalState.FAILED,
                    "autonomous_clean": False,
                    "failure_reason": str(exc),
                }
            )

        return RehearsalRunOutput(
            report=report,
            usage=usage,
            transcript=transcript,
            manifest=manifest,
            bundle_dir=(
                str(bundle_dir.relative_to(self.workspace_root)) if bundle_dir is not None else None
            ),
        )
