"""Phase 12 workflow-preservation regression lock for ForgeZero Phases 0-11 contracts."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from forgezero.agents.handoffs import HandoffEnvelope
from forgezero.agents.permissions import (
    ROLE_PERMISSIONS,
    HandoffType,
    PermissionDeniedError,
    validate_handoff_permission,
)
from forgezero.agents.roles import AgentRole
from forgezero.inference.config import (
    ALLOWED_API_ORIGIN,
    ALLOWED_MODEL,
    ALLOWED_PROVIDER,
    GroqInferenceConfig,
    validate_inference_config,
)
from forgezero.inference.errors import InferenceConfigError
from forgezero.planning.models import TaskItem, TaskPlan, TaskStatus
from forgezero.planning.tracker import TaskTracker, TaskTransitionError
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.registry import build_role_tool_registry


def test_phase12_locks_sandbox_inference_and_handoff_defaults() -> None:
    assert SandboxPolicy().allow_execution is False
    assert ALLOWED_PROVIDER == "groq"
    assert ALLOWED_MODEL == "openai/gpt-oss-20b"
    assert ALLOWED_API_ORIGIN == "https://api.groq.com"

    with pytest.raises(InferenceConfigError):
        validate_inference_config(
            GroqInferenceConfig(api_key=SecretStr("dummy-key-00000000"), provider="openai")
        )
    with pytest.raises(InferenceConfigError):
        validate_inference_config(
            GroqInferenceConfig(api_key=SecretStr("dummy-key-00000000"), model="other-model")
        )

    for role in AgentRole:
        assert ROLE_PERMISSIONS[role].allowed_tool_names == frozenset()

    with pytest.raises(PermissionDeniedError):
        validate_handoff_permission(
            AgentRole.FORGE, HandoffType.VERIFICATION_APPROVED, AgentRole.ATLAS
        )
    with pytest.raises(PermissionDeniedError):
        validate_handoff_permission(AgentRole.SENTINEL, HandoffType.HANDOVER_READY, None)

    with pytest.raises(ValidationError, match="coordination_only=True"):
        HandoffEnvelope(
            handoff_id="h-p12-1",
            correlation_id="corr-p12",
            hop_count=1,
            handoff_type=HandoffType.IMPLEMENTATION_SUBMISSION,
            from_role=AgentRole.FORGE,
            to_role=AgentRole.SENTINEL,
            coordination_only=False,
            summary="Must fail without explicit opt-in",
            evidence_refs=["commit:abcdef1"],
        )


def test_phase12_preserves_sentinel_only_verification_tools_and_cli(tmp_path: Path) -> None:
    task = TaskItem(
        task_id="T-001",
        title="Verify Phase 12 preservation",
        description="Only SENTINEL may record verification.",
        owner=AgentRole.FORGE,
        acceptance_criteria=["Pass"],
        status=TaskStatus.SUBMITTED,
    )
    tracker = TaskTracker(TaskPlan(plan_id="p12-plan", goal="Lock check", tasks=[task]))
    with pytest.raises(TaskTransitionError, match="expected SENTINEL"):
        tracker.record_verification("T-001", passed=True, verifier=AgentRole.FORGE)
    with pytest.raises(TaskTransitionError, match="expected SENTINEL"):
        tracker.record_verification("T-001", passed=True, verifier=AgentRole.ATLAS)

    ws = tmp_path / "task_ws"
    ws.mkdir()
    atlas = build_role_tool_registry(AgentRole.ATLAS, task_workspace=ws, workspace_root=tmp_path)
    forge = build_role_tool_registry(AgentRole.FORGE, task_workspace=ws, workspace_root=tmp_path)
    sentinel = build_role_tool_registry(
        AgentRole.SENTINEL,
        task_workspace=ws,
        workspace_root=tmp_path,
        git_repo_workspace=ws,
    )
    assert "write_file" not in atlas.tool_names and "run_pytest" not in atlas.tool_names
    assert {"write_file", "git_commit", "run_pytest", "run_ruff"} <= forge.tool_names
    assert "write_file" not in sentinel.tool_names and "git_commit" not in sentinel.tool_names
    assert {"read_file", "git_show_commit", "run_pytest", "run_ruff"} <= sentinel.tool_names

    proc = subprocess.run(
        [sys.executable, "scripts/rehearsal/run_rehearsal.py", "--help"],
        capture_output=True,
        timeout=10.0,
        shell=False,
    )
    assert proc.returncode == 0
    help_text = proc.stdout.decode("utf-8", errors="replace")
    for flag in (
        "--dry-run",
        "--confirm-live-rehearsal",
        "--spec",
        "--spec-file",
        "--room-name",
        "--keep-workspace",
        "--dotenv",
        "--log-jsonl",
    ):
        assert flag in help_text
